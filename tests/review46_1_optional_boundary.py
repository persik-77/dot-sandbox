"""A091 / finish46r2: legacy dispatch with and without the new optional CLI.

Run in a disposable copy only. No shell launcher runs: its version probe
uses an inline Python command. This tests the real Python CLI and file I/O.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MINIMUM = (
    "dot.py", "cli040.py", "core.py", "projects.py", "environments.py",
    "policy.py", "profiles/manifest.json",
)


class OptionalBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="A091 round two ", dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.legacy = self.work / "core only"
        for name in MINIMUM:
            dst = self.legacy / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dst)
        self.home = self.work / "home"
        self.home.mkdir(mode=0o700)

    def cli(self, release, *args, state="state", rc=0):
        result = subprocess.run(
            [sys.executable, "-IB", "-S", str(release / "dot.py"), *args],
            cwd=self.work, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", timeout=15, check=False,
            env={"DOT_HOME": str(self.work / state), "HOME": str(self.home),
                 "XDG_CONFIG_HOME": str(self.work / "config"),
                 "LC_ALL": "C", "TMPDIR": str(self.work), "PATH": os.defpath},
        )
        self.assertEqual(result.returncode, rc, (args, result.stderr))
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_existing_version_is_available_without_optional_modules(self):
        direct = self.cli(self.legacy, "--version").stdout.strip()
        self.assertRegex(direct, r"^Dot Sandbox \d+\.\d+\.\d+(?:[-+][\w.-]+)?$")
        self.assertEqual(self.cli(ROOT, "--version").stdout.strip(), direct)
        self.assertFalse((self.work / "state").exists())

    def test_project_list_is_sorted_and_scoped_in_both_layouts(self):
        for tree in (self.legacy, ROOT):
            with self.subTest(layout=tree.name):
                a, b = tree.name + " one", tree.name + " two"
                self.assertEqual(self.cli(tree, "project", "list", state=a).stdout.strip(), "")
                projects = self.work / a / "projects"
                for name in ("zeta.json", "alpha.json", "notes.txt"):
                    (projects / name).write_text("{}\n", encoding="utf-8")
                self.assertEqual(self.cli(tree, "project", "list", state=a).stdout.splitlines(),
                                 ["alpha", "zeta"])
                self.assertEqual(self.cli(tree, "project", "list", state=b).stdout.strip(), "")

    def test_missing_optional_group_fails_without_affecting_legacy_cli(self):
        self.assertFalse((self.legacy / "autopilot").exists())
        absent = self.cli(self.legacy, "autopilot", "status", "--json", rc=5)
        body = json.loads(absent.stdout)
        self.assertIs(body["ok"], False)
        self.assertEqual(body["code"], "unavailable")
        self.assertFalse(absent.stderr)
        self.assertIn("--local", self.cli(self.legacy, "start", "--help").stdout)
        self.assertFalse((self.work / "state").exists())

    def test_new_and_legacy_start_help_are_distinct(self):
        old = self.cli(self.legacy, "start", "--help").stdout
        self.assertIn("--local", old)
        self.assertEqual(self.cli(ROOT, "start", "--help").stdout, old)
        new = self.cli(ROOT, "autopilot", "start", "--help").stdout
        self.assertIn("--goal-file", new)
        self.assertNotIn("--goal-file", old)
        self.assertNotIn("--local", new)
        self.assertFalse((self.work / "state").exists())

    def test_launchers_parse_without_running_them(self):
        for name in ("dot", "dot-sandbox"):
            with self.subTest(name=name):
                result = subprocess.run(
                    ["sh", "-n", str(ROOT / name)], cwd=self.work,
                    stdin=subprocess.DEVNULL, capture_output=True,
                    env={"HOME": str(self.home), "PATH": os.defpath},
                    timeout=10, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
