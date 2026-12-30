"""Static release checks only: parse source and examples, never execute them."""
import ast
from pathlib import Path
import re
import shlex
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


def blocks(document, language):
    content = (ROOT / "docs" / document).read_text(encoding="utf-8")
    return re.findall(r"```" + language + r"\n(.*?)\n```", content, re.S)


class ReleaseGuides(unittest.TestCase):
    def test_preview_before_separate_opt_in_and_no_fallthrough(self):
        commands = blocks("autopilot/install.md", "sh")
        for action in ("install", "uninstall"):
            with self.subTest(action=action):
                prefix = f'sh install-autopilot.sh {action} --prefix "$prefix" '
                preview, = [i for i, block in enumerate(commands) if prefix + "--dry-run" in block]
                apply, = [i for i, block in enumerate(commands) if prefix + "--apply" in block]
                self.assertLess(preview, apply)
                self.assertNotIn("--apply", commands[preview])
                if action == "install":
                    # Never run an existing foreign destination after a failed install.
                    self.assertRegex(commands[apply], r'--apply &&\s+"\$prefix/dot-sandbox" autopilot --help')

    def test_bridge_wheel_and_removal_match_reviewed_distribution(self):
        document = "public-bridge/README.md"
        metadata = tomllib.loads((ROOT / "bridge/pyproject.toml").read_text(encoding="utf-8"))
        name, version = metadata["project"]["name"], metadata["project"]["version"]
        wheel = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
        install, remove = map(shlex.split, blocks(document, "sh"))
        self.assertEqual(Path(install[-1]).name, wheel)
        self.assertTrue({"--no-index", "--no-deps", "--isolated"} <= set(install))
        self.assertEqual(remove[-2:], ["uninstall", name])
        sample, = blocks(document, "python")
        tree = ast.parse(sample)
        distributions = [
            ast.literal_eval(node.args[0]) for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "distribution"
        ]
        self.assertEqual(distributions, [name])
        self.assertIn("bridge.__file__", sample)
        self.assertIn("bridge/__init__.py", sample)
        self.assertNotIn("assert ", sample)  # Verification must survive optimized Python.

    def test_manifest_covers_local_autopilot_imports_without_loading_them(self):
        script = (ROOT / "install-autopilot.sh").read_text(encoding="utf-8")
        payload = script.split("<<'PY'\n", 1)[1].removesuffix("PY\n")
        tree = ast.parse(payload)
        compile(tree, "install-autopilot.sh", "exec")  # Syntax and scope only.
        manifest, = [
            ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "REQUIRED" for t in node.targets)
        ]
        paths = [Path(p) for p in manifest if p.endswith(".py")]
        modules = {".".join(p.with_suffix("").parts).removesuffix(".__init__") for p in paths}
        for path in paths:
            unit = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            for node in ast.walk(unit):
                if isinstance(node, ast.Import):
                    names = [entry.name for entry in node.names]
                elif isinstance(node, ast.ImportFrom):
                    name = node.module or ""
                    if node.level:
                        base = path.parents[node.level - 1]
                        name = ".".join((*base.parts, name)).rstrip(".")
                    names = (["autopilot." + item.name for item in node.names]
                             if name == "autopilot" else [name])
                else:
                    continue
                for module in names:
                    if module.startswith("autopilot."):
                        self.assertIn(module, modules, f"missing dependency for {path}")
