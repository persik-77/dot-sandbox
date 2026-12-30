"""In-memory checks for install-autopilot.sh. No shell, real installation or deletion."""
import ast
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from importlib.machinery import EXTENSION_SUFFIXES
from io import BytesIO, StringIO
import os
from pathlib import Path
import shlex
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "install-autopilot.sh"
ROOT = Path("/fixture/operator's checkout")
BIN = Path("/fixture/private bin")
TARGET = BIN / "dot-sandbox"


def definitions(fake_os, fake_sys):
    # Load only definitions and constants. In particular, do not run the entry
    # point, import the application's os, or use a real directory descriptor.
    source = SCRIPT.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].removesuffix("PY\n")
    tree = ast.parse(source)
    tree.body = [n for n in tree.body if isinstance(n, (ast.Assign, ast.FunctionDef))]
    scope = dict(os=fake_os, sys=fake_sys, Path=Path, shlex=shlex, stat=stat,
                 contextmanager=contextmanager)
    exec(compile(tree, "install-autopilot.sh", "exec"), scope)
    return scope


class PrivateLauncher(unittest.TestCase):
    def setUp(self):
        # Paths are dictionary keys, not filesystem objects. All installer I/O
        # terminates here. An unmodelled operation raises instead of falling back.
        self.files = {}
        self.dirs = {ROOT, BIN, *ROOT.parents}
        self.mutations = []
        self.os = SimpleNamespace(
            **{name: getattr(os, name) for name in (
                "O_DIRECTORY", "O_PATH", "O_NOFOLLOW", "O_RDONLY", "O_NONBLOCK",
                "O_CREAT", "O_EXCL", "O_WRONLY", "R_OK", "fsencode")},
            geteuid=lambda: 1234, getuid=lambda: 1234, getegid=lambda: 1234, getgid=lambda: 1234,
            urandom=lambda n: b"x" * n, dup=lambda fd: fd, close=lambda fd: None,
            open=self.open, fdopen=self.stream, fstat=self.info, stat=self.lookup,
            fchmod=Mock(), fsync=Mock(), access=lambda *a, **kw: True,
            unlink=self.unlink, link=self.link)
        runtime = SimpleNamespace(platform="linux", version_info=(3, 11),
                                  argv=["-", str(ROOT / SCRIPT.name)], stderr=StringIO())
        self.installer = definitions(self.os, runtime)
        self.installer["directory"] = lambda path, **kw: nullcontext(Path(path))
        self.enterContext(patch.dict(sys.modules, {"fcntl": SimpleNamespace(
            flock=Mock(), LOCK_EX=2, LOCK_NB=4)}))
        for name in (*self.installer["REQUIRED"], SCRIPT.name):
            path = ROOT / name
            self.files[path] = b"inert\n"
            self.dirs.update(path.parents)

    def info(self, path):
        directory = path in self.dirs
        if not directory and path not in self.files:
            raise FileNotFoundError
        return SimpleNamespace(
            st_mode=(stat.S_IFDIR if directory else stat.S_IFREG) | 0o700,
            st_uid=1234, st_gid=1234, st_nlink=1, st_size=len(self.files.get(path, b"")),
            st_dev=1, st_ino=42, st_mtime_ns=1, st_ctime_ns=1)

    def lookup(self, name, *, dir_fd, follow_symlinks):
        self.assertFalse(follow_symlinks)
        return self.info(dir_fd / name)

    def open(self, name, flags, mode=None, *, dir_fd):
        path = dir_fd / name
        self.assertTrue(flags & os.O_NOFOLLOW)
        if flags & os.O_CREAT:
            self.assertTrue(flags & os.O_EXCL)
            self.assertEqual(mode, 0o600)
            self.assertNotIn(path, self.files)
            self.files[path] = b""
            self.mutations.append(("create", path))
        elif flags & os.O_DIRECTORY:
            if path not in self.dirs:
                raise FileNotFoundError
        else:
            self.assertIn(path, self.files)
        return path

    @contextmanager
    def stream(self, path, mode):
        with BytesIO(self.files[path]) as stream:
            stream.fileno = lambda: path
            yield stream
            if mode == "wb":
                self.files[path] = stream.getvalue()

    def link(self, name, dest, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        self.assertFalse(follow_symlinks)
        dst = dst_dir_fd / dest
        self.assertNotIn(dst, self.files)
        self.files[dst] = self.files[src_dir_fd / name]
        self.mutations.append(("link", dst))

    def unlink(self, name, *, dir_fd):
        path = dir_fd / name
        del self.files[path]
        self.mutations.append(("unlink", path))

    def run_plan(self, action="install", prefix=BIN, option="--dry-run", code=0):
        out, err = StringIO(), StringIO()
        self.installer["sys"].stderr = err
        with redirect_stdout(out), redirect_stderr(err):
            args = [action, "--prefix", str(prefix)]
            if option is not None:
                args.append(option)
            try:
                status = self.installer["main"](args)
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, (out.getvalue(), err.getvalue()))
        self.assertNotIn(str(ROOT), out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_clean_cycle_is_exclusive_and_removes_only_launcher(self):
        empty = self.files.copy()
        self.assertIn("Dry-run:", self.run_plan(option=None)[0])
        self.assertEqual(self.files, empty)
        self.files[BIN / "keep"] = b"unrelated"
        before = self.files.copy()
        self.assertIn("Dry-run:", self.run_plan()[0])
        self.assertEqual(self.mutations, [])
        self.run_plan(option="--apply")
        payload = os.fsencode('#!/bin/sh\n# Dot Sandbox checkout launcher 46\nexec /bin/sh '
                              + shlex.quote(str(ROOT / "dot-sandbox")) + ' "$@"\n')
        self.assertEqual(self.files, {**before, TARGET: payload})
        self.os.fchmod.assert_called_once_with(self.mutations[0][1], 0o700)
        self.assertEqual([x[0] for x in self.mutations], ["create", "link", "unlink"])
        self.run_plan(option="--apply", code=1)
        self.run_plan("uninstall")
        self.assertEqual(len(self.mutations), 3)
        self.run_plan("uninstall", option="--apply")
        self.assertEqual(self.files, before)
        self.assertIn("Nothing to remove", self.run_plan("uninstall", option="--apply")[0])
        self.assertEqual(self.mutations[3:], [("unlink", TARGET)])

    def test_foreign_launcher_with_identical_size_is_preserved(self):
        payload = self.installer["launcher"](ROOT)
        self.files[TARGET] = payload[:-1] + b"!"
        for action in ("install", "uninstall"):
            self.run_plan(action, option="--apply", code=1)
        self.assertEqual(self.files[TARGET], payload[:-1] + b"!")
        self.assertEqual(self.mutations, [])

    def test_uninstall_cannot_reach_an_overlapping_prefix(self):
        for prefix in (ROOT / "bin", ROOT.parent):
            with self.subTest(prefix=prefix):
                self.dirs.add(prefix)
                self.files[prefix / "dot-sandbox"] = self.installer["launcher"](ROOT)
                _, warning = self.run_plan("uninstall", prefix)
                self.run_plan("uninstall", prefix, "--apply", code=1)
                self.assertIn("separate from the checkout", warning)
                self.assertEqual(self.mutations, [])

    def test_cli_package_shadow_blocks_clean_start(self):
        package = ROOT / "autopilot/commands"
        self.dirs.add(package)
        for suffix in (".py", ".pyc"):
            with self.subTest(suffix=suffix):
                entry = package / ("__init__" + suffix)
                with patch.dict(self.files, {entry: b"inert"}):
                    self.run_plan(code=1)
        self.assertEqual(self.mutations, [])

    def test_native_cli_shadow_blocks_clean_start(self):
        for suffix in EXTENSION_SUFFIXES:
            with self.subTest(suffix=suffix):
                entry = ROOT / "autopilot" / ("commands" + suffix)
                with patch.dict(self.files, {entry: b"inert"}):
                    self.run_plan(code=1)
        self.assertEqual(self.mutations, [])

    def test_namespace_and_bare_directory_are_distinct(self):
        self.dirs.add(ROOT / "autopilot/commands")
        self.files[ROOT / "autopilot/commands.pyc"] = b"inert"
        self.run_plan()
        for name in ("autopilot.py", "autopilot/__init__.py"):
            with self.subTest(name=name), patch.dict(self.files, {ROOT / name: b"inert"}):
                self.run_plan(code=1)
        self.assertEqual(self.mutations, [])

    def test_removal_is_independent_of_missing_app_dependency(self):
        del self.files[ROOT / "autopilot/commands.py"]
        self.run_plan(code=1)
        self.files[TARGET] = self.installer["launcher"](ROOT)
        self.run_plan("uninstall", option="--apply")
        self.assertEqual(self.mutations, [("unlink", TARGET)])

    def test_final_metadata_change_cancels_removal(self):
        self.files[TARGET] = self.installer["launcher"](ROOT)
        original = self.info(TARGET)
        changed = self.info(TARGET)
        changed.st_ctime_ns += 1
        self.os.stat = Mock(side_effect=[self.info(ROOT / SCRIPT.name), original, changed])
        self.run_plan("uninstall", option="--apply", code=1)
        self.assertIn(TARGET, self.files)
        self.assertEqual(self.mutations, [])
