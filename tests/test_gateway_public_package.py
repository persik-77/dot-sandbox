"""Public Bridge packaging contracts only. Do not build, install or run Markdown."""

import ast
from pathlib import Path
import re
import shlex
import sys
import tomllib
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / "bridge"
MANIFEST = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
PROJECT = MANIFEST["project"]
README = (PACKAGE / PROJECT["readme"]).read_text(encoding="utf-8")
INSTALL = README.split("## Separate installation and removal", 1)[1].split("\n## ", 1)[0]
MODULES = {"__init__", "_protocol", "_service"}


class StandaloneBridge(unittest.TestCase):
    def test_build_and_wheel_are_local_and_match_project(self):
        build = MANIFEST["build-system"]
        self.assertEqual(build["requires"], ["setuptools>=65", "wheel"])
        self.assertNotIn("backend-path", build)
        self.assertFalse({"dynamic", "optional-dependencies", "entry-points",
                          "scripts", "gui-scripts"} & PROJECT.keys())
        commands = [shlex.split(line) for line in INSTALL.splitlines()
                    if line.startswith("python -I -m pip ")]
        wheel, install = commands
        for command in commands:
            self.assertTrue({"--isolated", "--no-index", "--no-deps"} <= set(command))
        self.assertIn("wheel", wheel)
        self.assertIn("--no-build-isolation", wheel)
        self.assertEqual(wheel[-1], "./bridge")
        name, version = PROJECT["name"].replace("-", "_"), PROJECT["version"]
        self.assertIn("install", install)
        self.assertEqual(install[-1], f"./dist/{name}-{version}-py3-none-any.whl")

    def test_relative_imports_are_contained_in_public_modules(self):
        # A relative import can otherwise silently depend on a checkout-only file.
        for module in MODULES:
            source = (PACKAGE / (module + ".py")).read_bytes()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.ImportFrom) and node.level:
                    self.assertEqual(node.level, 1)
                    imports = [node.module] if node.module else [a.name for a in node.names]
                    self.assertTrue(set(imports) <= MODULES)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    imports = [node.module] if isinstance(node, ast.ImportFrom) else [
                        a.name for a in node.names]
                    for name in imports:
                        self.assertIn(name.split(".")[0], sys.stdlib_module_names)

    def test_standalone_smoke_requires_installed_distribution_even_under_O(self):
        sample, = re.findall(r"```python\n(.*?)```", INSTALL, re.S)
        tree = ast.parse(sample)
        # Inspect the published instructions without executing arbitrary Markdown.
        self.assertFalse(any(isinstance(n, ast.Assert) for n in ast.walk(tree)),
                         "python -O would remove the documented acceptance checks")
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        names = [ast.literal_eval(n.args[0]) for n in calls
                 if isinstance(n.func, ast.Name) and n.func.id == "distribution"]
        self.assertEqual(names, [PROJECT["name"]])
        literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                    and isinstance(n.value, str)}
        self.assertIn(PROJECT["version"], literals)
        self.assertIn("bridge/__init__.py", literals)
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertTrue({"version", "locate_file", "__file__", "files"} <= attrs)
        self.assertIn("python -I", INSTALL.split("```python", 1)[0].split("```")[-1])
