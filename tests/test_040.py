import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Offline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "state"
        self.env = patch.dict(os.environ, DOT_HOME=str(self.home))
        self.env.start()
        self.addCleanup(self.env.stop)

    def cli(self, *args, expected=0):
        p = sp.run([sys.executable, "-IB", str(ROOT / "dot.py"), *args],
                   capture_output=True, text=True, stdin=sp.DEVNULL)
        self.assertEqual(p.returncode, expected, p.stderr)
        return p.stdout

    def test_scope(self):
        repo = self.root / "repo"
        repo.mkdir()
        def git(*args):
            sp.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                    "-c", "user.email=test@example.invalid", *args], cwd=repo, check=True)
        git("init", "-q", "--template=")
        for n in ("bot.py", "test_bot.py", ".env", "data.db", "config.py"):
            (repo / n).write_text("pass")
        git("add", ".")
        git("commit", "-qm", "fixture")
        self.cli("init", "bot", "--repo", repo, "--yes")
        p = json.loads((self.home / "projects/bot.json").read_text())
        self.assertEqual(p["protected"], ["test_bot.py"])
        self.assertEqual(p["editable"], ["bot.py"])
        self.assertIn("excluded", self.cli("preview", "bot"))
        (repo / "extra.py").write_text("pass")
        git("add", ".")
        git("commit", "-qm", "drift")
        self.cli("preview", "bot", expected=1)

    def test_profiles(self):
        import environments
        self.assertEqual(len(environments.PROFILES), 10)
        self.assertNotEqual(environments.key("python", {}), environments.key("python", {"x": "abc"}))

    def test_delta(self):
        import verify
        self.assertEqual(verify.delta(["a","b"], ["b","c"]), {"fixed": ["a"], "new": ["c"]})

    def test_help(self):
        for command in ("init", "env", "verify", "project", "checkpoint"):
            self.assertIn(command, self.cli("--help"))
