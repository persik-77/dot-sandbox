"""Offline A090/A092 regression for the reviewed, checkout-bound launcher.

Installs only into a temporary prefix, as an unprivileged user. Never executes
the generated launcher, changes the host or installs packages.
"""
from hashlib import sha256
from pathlib import Path
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest

CHECKOUT = Path(__file__).resolve().parents[1]
SCRIPT = CHECKOUT / "install-autopilot.sh"


class LauncherLifecycle(unittest.TestCase):
    def setUp(self):
        if not (sys.platform == "linux" and os.getuid() == os.geteuid() != 0
                and os.getgid() == os.getegid() and sys.version_info >= (3, 11)):
            self.skipTest("requires non-root Linux and Python 3.11+")
        self.assertFalse(SCRIPT.is_symlink())
        tmp = tempfile.TemporaryDirectory(prefix="clean install ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.prefix = self.home / "private bin"
        self.prefix.mkdir(mode=0o700)
        self.target = self.prefix / "dot-sandbox"
        self.env = {"HOME": str(self.home), "PATH": str(Path(sys.executable).parent)
                    + os.pathsep + os.defpath, "LC_ALL": "C"}
        self.assertEqual(list(self.prefix.iterdir()), [])

    def invoke(self, action, *options, expected=0):
        result = subprocess.run(
            ["/bin/sh", str(SCRIPT), action, "--prefix", str(self.prefix), *options],
            cwd=self.home, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        return result.stdout

    def inspect_launcher(self):
        self.assertEqual(list(self.prefix.iterdir()), [self.target])
        info = self.target.lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual((info.st_uid, info.st_nlink, stat.S_IMODE(info.st_mode)),
                         (os.geteuid(), 1, 0o700))
        self.assertTrue(os.access(self.target, os.X_OK))
        body = self.target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(body[0], "#!/bin/sh")
        self.assertEqual(shlex.split(body[-1]),
                         ["exec", "/bin/sh", str(CHECKOUT / "dot-sandbox"), "$@"])
        self.assertTrue(body[-1].endswith('"$@"'))
        # Parse only: the checkout's dot-sandbox uses inline Python for probing.
        subprocess.run(["/bin/sh", "-n", str(self.target)], cwd=self.home,
                       env=self.env, stdin=subprocess.DEVNULL, check=True, timeout=10)
        return info.st_ino, sha256(self.target.read_bytes()).digest()

    def test_install_preview_repeat_remove_and_reinstall(self):
        self.assertIn("Dry-run:", self.invoke("install"))
        self.assertFalse(self.target.exists())
        self.assertIn("Done: install", self.invoke("install", "--apply"))
        original = self.inspect_launcher()
        self.invoke("install", "--apply", expected=1)
        self.assertEqual(self.inspect_launcher(), original)
        self.assertIn("Dry-run:", self.invoke("uninstall", "--dry-run"))
        self.assertEqual(self.inspect_launcher(), original)
        self.assertIn("Done: uninstall", self.invoke("uninstall", "--apply"))
        self.assertEqual(list(self.prefix.iterdir()), [])
        self.assertIn("Nothing to remove", self.invoke("uninstall", "--apply"))
        self.invoke("install", "--apply")
        self.assertEqual(self.inspect_launcher()[1], original[1])
        self.invoke("uninstall", "--apply")
        self.assertEqual(list(self.prefix.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [self.prefix])

    def test_unrelated_data_is_unchanged(self):
        keep = self.prefix / "keep.txt"
        state = self.home / "existing-state.txt"
        for path in (keep, state):
            path.write_bytes(b"fixture only\n")
        before = [(p.stat().st_ino, p.read_bytes()) for p in (keep, state)]
        self.invoke("install", "--apply")
        self.assertTrue(self.target.is_file())
        self.invoke("uninstall", "--apply")
        self.assertEqual([(p.stat().st_ino, p.read_bytes()) for p in (keep, state)], before)
        self.assertEqual(list(self.prefix.iterdir()), [keep])

    def test_foreign_launcher_is_not_replaced_or_removed(self):
        self.target.write_bytes(b"unrelated user file\n")
        self.target.chmod(0o700)
        before = self.target.stat().st_ino, self.target.read_bytes()
        for operation in ("install", "uninstall"):
            self.invoke(operation, "--apply", expected=1)
            self.assertEqual((self.target.stat().st_ino, self.target.read_bytes()), before)


if __name__ == "__main__":
    unittest.main()
