"""No-follow writes stay refused on reparse points and still allow ordinary creates."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


@unittest.skipUnless(sys.platform == 'win32', 'requires Win32 reparse points')
class NoFollowWrite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from windows.posix_compat import install
        install()

    def test_tempfile_create_after_nofollow_marker(self):
        path = tempfile.mkdtemp(prefix="fix9-")
        self.addCleanup(lambda: Path(path).rmdir())
        self.assertTrue(Path(path).is_dir())

    def test_nofollow_create_and_reparse_refusal(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            target = root / "plain.txt"
            fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.write(fd, b"ok")
            os.close(fd)
            self.assertEqual(target.read_bytes(), b"ok")
            outside = root / "outside"
            outside.mkdir()
            link = root / "junction"
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
            self.assertEqual(made.returncode, 0)
            with self.assertRaises(OSError):
                os.open(link / "child.txt", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            self.assertFalse((outside / "child.txt").exists())

    def test_private_root_from_an_elevated_shell(self):
        # A new process has the default token owner. An elevated one would use the Administrators group.
        cli = Path(__file__).resolve().parents[1] / "cli.py"
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve() / "private"
            for _ in range(2):
                done = subprocess.run([sys.executable, "-I", "-B", str(cli), "init-root", "--consent"],
                                      env=dict(os.environ, DOT_WIN_ROOT=str(root)), capture_output=True, timeout=120)
                self.assertEqual(done.returncode, 0, done.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
