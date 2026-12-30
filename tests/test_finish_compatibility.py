"""Y9/1: offline release boundaries; no installation, Git, subprocess or host access.

Run on the source being reviewed. These are not assertions about a published
commit or wheel. The companion verifier reconciles the external input list.
"""
import ast
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import tomllib
import unittest
from unittest.mock import patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    ROOT = Path(sys.argv[2]).resolve(strict=True)
    del sys.argv[1:3]


def data(name):
    path = ROOT / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(name)
    return path.read_bytes()


def installer():
    sh = data("install-autopilot.sh").decode()
    source = sh.split("<<'PY'\n", 1)[1].removesuffix("PY\n")
    return ast.parse(source, filename="install-autopilot.sh")


def required():
    return ast.literal_eval(next(n.value for n in installer().body
                                 if isinstance(n, ast.Assign)
                                 and n.targets[0].id == "REQUIRED"))


def packer():
    spec = importlib.util.spec_from_file_location("y9_release", ROOT / "release_pack.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def memory_zip(pack, blobs):
    """Use actual pack.archive + actual reviewed bytes, but a synthetic tree."""
    rev = "a" * 40
    table = {hashlib.sha256(b).hexdigest(): b for b in blobs.values()}
    def snapshot(*args):
        if args == ("cat-file", "-t", rev):
            return b"commit\n"
        if args == ("ls-tree", "-rz", rev, "--", *sorted(pack.FILES)):
            return b"".join(
                f"100644 blob {hashlib.sha256(b).hexdigest()}\t{n}\0".encode()
                for n, b in blobs.items()
            )
        if len(args) == 3 and args[:2] == ("cat-file", "blob"):
            return table[args[2]]
        raise AssertionError("Unexpected tree request")
    with patch.object(pack, "git", snapshot):
        return pack.archive(rev)


class Distribution(unittest.TestCase):
    def test_core_archive_matches_each_checked_out_blob_both_orders(self):
        pack = packer()
        self.assertEqual(pack.ARCHES, ("amd64", "arm64"))
        self.assertEqual(len(pack.FILES), 50)
        blobs = {name: data(name) for name in sorted(pack.FILES)}
        raw = memory_zip(pack, blobs)
        self.assertEqual(raw, memory_zip(pack, dict(reversed(list(blobs.items())))))
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), sorted('cli040.py' if n == 'cli.py' else n for n in blobs))
            self.assertEqual({name: z.read('cli040.py' if name == 'cli.py' else name) for name in blobs}, blobs)
            self.assertTrue(all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in z.infolist()))

    def test_core_must_not_stand_in_for_full_checkout(self):
        pack = packer()
        missing = {n for n in required() if n not in pack.FILES}
        self.assertTrue({"autopilot/commands.py", "autopilot/release.py"} <= missing)
        self.assertNotIn("install-autopilot.sh", pack.FILES)
        self.assertFalse(any(n.startswith(("bridge/", "autopilot/", "watcher/"))
                             for n in pack.FILES))
        self.assertIn(f"Dot Sandbox {pack.VERSION}".encode(), data("dot.py"))

    def test_missing_release_member_refused_before_zip(self):
        pack = packer()
        fixture = {name: b"# benign\n" for name in pack.FILES if name != "run.sh"}
        with self.assertRaisesRegex(ValueError, "Missing release files: run.sh"):
            memory_zip(pack, fixture)

    def test_checkout_launch_path_and_required_inventory(self):
        names = required()
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertTrue(data(name))
            if name.endswith(".py"):
                compile(data(name), name, "exec")
        self.assertNotIn("autopilot/hermes_tools.py", names)
        self.assertNotIn("autopilot/personal_bridge.py", names)
        self.assertTrue(all(not name.startswith("bridge/") for name in names))
        self.assertIn(b' -I -B "$entry" "$@"', data("dot-sandbox"))
        self.assertIn(b"autopilot.commands", data("dot.py"))

    def test_launcher_payload_bound_to_checkout_no_install(self):
        import os
        import shlex
        tree = installer()
        launcher, = [f for f in tree.body if isinstance(f, ast.FunctionDef)
                     and f.name == "launcher"]
        # Extract only the reviewed pure function, no installer entry point.
        env = dict(os=os, shlex=shlex, NAME="dot-sandbox")
        exec(compile(ast.Module(body=[launcher], type_ignores=[]),
                     "launcher-only", "exec"), env)
        for root in (Path("/fixture/alpha"), Path("/fixture/operator's source")):
            content = env["launcher"](root).decode().splitlines()
            self.assertEqual(content[0], "#!/bin/sh")
            self.assertEqual(shlex.split(content[-1]),
                             ["exec", "/bin/sh", str(root / "dot-sandbox"), "$@"])
            self.assertEqual(len([s for s in content if not s.startswith("#")]), 1)

    def test_bridge_has_only_standalone_inputs_no_tool_runtime(self):
        meta = tomllib.loads(data("bridge/pyproject.toml").decode())
        self.assertEqual(meta["project"]["dependencies"], [])
        self.assertEqual(meta["project"]["requires-python"], ">=3.11")
        self.assertEqual(meta["tool"]["setuptools"]["packages"], ["bridge"])
        self.assertFalse(meta["tool"]["setuptools"]["include-package-data"])
        public = {p.name for p in (ROOT / "bridge").glob("*.py")}
        self.assertEqual(public, {"__init__.py", "_service.py", "_protocol.py"})
        for name in public:
            parsed = ast.parse(data("bridge/" + name))
            for node in ast.walk(parsed):
                if isinstance(node, ast.Import):
                    self.assertTrue(all(alias.name.partition(".")[0] in sys.stdlib_module_names
                                        for alias in node.names))
                if isinstance(node, ast.ImportFrom) and not node.level:
                    self.assertIn(node.module.partition(".")[0], sys.stdlib_module_names)

    def test_operator_guide_distinguishes_removal_from_state_rollback(self):
        guide = data("docs/autopilot/install.md").decode()
        self.assertIn("clean Linux install", guide)
        self.assertIn("NOT_RUN", guide)
        self.assertIn("do not point an older version at a newer database", guide)
        self.assertIn("does not install Bridge", guide)
        self.assertIn("not proof of installation", data("bridge/README.md").decode())


if __name__ == "__main__":
    unittest.main()
