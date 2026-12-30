"""A090/A092: only previews in private disposable, non-runnable checkouts."""
import ast
import fcntl
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "install-autopilot.sh").read_text(encoding="utf-8")
SOURCE = ast.parse(SCRIPT.split("<<'PY'\n", 1)[1].removesuffix("PY\n"))
# The independent expected inventory is checked in test_install.py.
REQUIRED = next(
    ast.literal_eval(node.value) for node in SOURCE.body
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == "REQUIRED" for target in node.targets
    )
)


class InstallBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="launcher preview ")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.prefix = self.work / "private bin"
        self.prefix.mkdir(mode=0o700)
        self.checkout = self.work / "operator's checkout"
        self.checkout.mkdir(mode=0o700)
        self.script = self.checkout / "install-autopilot.sh"
        self.script.write_text(SCRIPT, encoding="utf-8")
        self.script.chmod(0o600)
        for relative in REQUIRED:
            path = self.checkout / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.parent.chmod(0o700)
            data = "exit 93\n" if relative == "dot-sandbox" else "raise AssertionError\n"
            path.write_text(data, encoding="utf-8")
            path.chmod(0o600)

    def preview(self, action="install"):
        result = subprocess.run(
            ["/bin/sh", str(self.script), action, "--prefix", str(self.prefix), "--dry-run"],
            cwd=self.work, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            env={"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.work)}, text=True,
        )
        self.assertNotIn(str(self.work), result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def reject(self, reason):
        result = self.preview()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("install-autopilot:", result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.prefix.iterdir()), [])

    def test_empty_dependency(self):
        (self.checkout / "core.py").write_bytes(b"")
        self.reject("dependency")

    def test_unreadable_dependency(self):
        (self.checkout / "dot.py").chmod(0)
        self.reject("dependency")

    def test_hardlinked_dependency(self):
        source = self.checkout / "cli.py"
        alias = self.checkout / "other"
        alias.hardlink_to(source)
        self.reject("dependency")
        self.assertEqual(alias.stat().st_nlink, 2)

    def test_writable_dependency(self):
        (self.checkout / "autopilot" / "release.py").chmod(0o666)
        self.reject("dependency")

    def test_replaceable_dependency_directory(self):
        (self.checkout / "autopilot" / "runtime").chmod(0o777)
        self.reject("dependency")

    def test_aliased_installer(self):
        alias = self.work / "alias.sh"
        alias.symlink_to(self.script)
        self.script = alias
        self.reject("checkout")
        self.assertTrue(alias.is_symlink())

    def test_writable_prefix_parent(self):
        parent = self.work / "shared"
        parent.mkdir()
        self.prefix = parent / "bin"
        self.prefix.mkdir(mode=0o700)
        parent.chmod(0o777)
        self.reject("directory")

    def test_control_character_in_prefix(self):
        self.prefix = self.work / "bin\n"
        self.prefix.mkdir(mode=0o700)
        self.reject("directory")

    def test_trailing_newline_in_checkout_breaks_shell_path_resolution(self):
        # The Core launcher uses command substitution, which strips trailing LFs.
        self.checkout = self.checkout.rename(self.work / "checkout\n")
        self.script = self.checkout / "install-autopilot.sh"
        self.reject("checkout")

    def test_busy_prefix_is_not_a_valid_preview(self):
        fd = os.open(self.prefix, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.reject("busy")
        finally:
            os.close(fd)

    def test_overlapping_preview_warns_and_changes_nothing(self):
        self.prefix = self.checkout / "bin"
        self.prefix.mkdir(mode=0o700)
        result = self.preview()
        self.assertIn("separate from the checkout", result.stderr)
        self.assertIn("Dry-run: install", result.stdout)
        self.assertEqual(list(self.prefix.iterdir()), [])

    def test_quoted_path_and_exact_or_altered_removal_preview(self):
        result = self.preview()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry-run: install", result.stdout)
        self.assertEqual(list(self.prefix.iterdir()), [])
        # Inert fixture bytes only. Neither the launcher nor the application runs.
        quoted = shlex.quote(str(self.checkout / "dot-sandbox"))
        expected = os.fsencode(
            '#!/bin/sh\n# Dot Sandbox checkout launcher 46\nexec /bin/sh ' + quoted + ' "$@"\n'
        )
        target = self.prefix / "dot-sandbox"
        for payload, code in ((expected, 0), (expected[:-1] + b" ", 1)):
            with self.subTest(altered=bool(code)):
                target.write_bytes(payload)
                target.chmod(0o700)
                original = target.stat()
                result = self.preview("uninstall")
                self.assertEqual(result.returncode, code, result.stderr)
                if code:
                    self.assertIn("nothing removed", result.stderr)
                else:
                    self.assertIn("Dry-run: uninstall", result.stdout)
                self.assertTrue(os.path.samestat(original, target.stat()))
                self.assertEqual(target.read_bytes(), payload)
