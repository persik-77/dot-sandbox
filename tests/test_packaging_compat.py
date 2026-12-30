"""Independent checkout and Core update regressions. All operations in memory."""
import ast
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
from io import StringIO
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import updater


class CheckoutIdentity(unittest.TestCase):
    def preview(self, *, files=(), dirs=()):
        """Only the script's metadata check. Never run either launcher."""
        tree = ast.parse((ROOT / "install-autopilot.sh").read_text(encoding="utf-8")
                         .split("<<'PY'\n", 1)[1].removesuffix("PY\n"))
        tree.body = [node for node in tree.body
                     if isinstance(node, ast.Assign) or
                     isinstance(node, ast.FunctionDef) and node.name in ("refuse", "check_namespace")]
        root = Path("/fixture")
        namespace = root / "autopilot"
        directories = {namespace, *(namespace / name for name in dirs)}
        regular = {namespace / name for name in files}

        def lookup(name, *, dir_fd, follow_symlinks):
            self.assertFalse(follow_symlinks)
            path = dir_fd / name
            if path in regular:
                return SimpleNamespace(st_mode=stat.S_IFREG | 0o600)
            if path in directories:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700)
            raise FileNotFoundError

        def open_dir(name, flags, *, dir_fd):
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertTrue(flags & os.O_DIRECTORY)
            self.assertIn(dir_fd / name, directories)
            return dir_fd / name

        fake = SimpleNamespace(O_NOFOLLOW=os.O_NOFOLLOW, O_DIRECTORY=os.O_DIRECTORY,
                               O_PATH=os.O_PATH, open=open_dir, close=lambda fd: None,
                               stat=lookup)
        scope = dict(os=fake, stat=stat, sys=SimpleNamespace(stderr=StringIO()))
        exec(compile(tree, "install-autopilot.sh", "exec"), scope)
        scope["check_namespace"](root)

    def test_release_facade_and_cli_dependencies_cannot_resolve_to_packages(self):
        for module in ("release", "contracts", "direct_config", "goal_parser"):
            for suffix in (".py", ".pyc"):
                with self.subTest(module=module, suffix=suffix):
                    with self.assertRaises(SystemExit) as exc:
                        self.preview(files=(module + "/__init__" + suffix,), dirs=(module,))
                    self.assertEqual(exc.exception.code, 1)

    def test_native_extension_cannot_shadow_the_release_facade(self):
        self.assertTrue(EXTENSION_SUFFIXES)
        for suffix in EXTENSION_SUFFIXES:
            with self.subTest(suffix=suffix), self.assertRaises(SystemExit):
                self.preview(files=("release" + suffix,))

    def test_empty_peer_and_stale_bytecode_do_not_shadow_source(self):
        self.preview(files=("release.pyc", "contracts.pyc"), dirs=("release", "contracts"))


class UpdateConsent(unittest.TestCase):
    def test_truncated_flags_never_reach_state_or_the_package_reader(self):
        source = ["--key", "unused", "--from-dir", "unused"]
        cases = (("rollback", ["--a"]), ("update", [*source, "--appl"]),
                 ("update", ["--key", "unused", "--on"]))
        for operation, argv in cases:
            with (self.subTest(operation=operation, argv=argv),
                  patch.object(updater, "state_root", side_effect=AssertionError("parsed")) as state,
                  redirect_stderr(StringIO())):
                with self.assertRaises(SystemExit) as exc:
                    updater.main(operation, argv)
                self.assertEqual(exc.exception.code, 2)
                state.assert_not_called()

    def test_explicit_legacy_flags_still_parse(self):
        for op, args in (("rollback", ["--apply"]),
                         ("update", ["--key", "unused", "--from-dir", "unused", "--apply"]),
                         ("update", ["--key", "unused", "--online"])):
            with (self.subTest(op=op, args=args),
                  patch.object(updater, "state_root", side_effect=RuntimeError("parsed")),
                  self.assertRaisesRegex(RuntimeError, "parsed")):
                updater.main(op, args)


class UpdateBinding(unittest.TestCase):
    def update(self, *, drift=False, bootstrap=False, apply=True):
        """Mutate a mock digest between the first observation and publication."""
        scratch = Path("/fixture/scratch")
        source = Path("/fixture/source")
        current = Path("/fixture/current")
        candidate = Path("/fixture/candidate")
        image = b"synthetic release"
        manifest = {"version": "0.4.0", "settings_schema": 1,
                    "sha256": {"amd64": sha256(image).hexdigest()}}
        data = {source / "manifest.json": json.dumps(manifest).encode(),
                source / "manifest.sig": b"", None: b"",
                source / "dot-sandbox-linux-amd64.zip": image}
        old = dict(current=str(current), previous=None)
        if not bootstrap:
            old["hashes"] = dict(current="a" * 64)
        observations = []

        def observe(path):
            if path == candidate:
                return "b" * 64
            self.assertEqual(path, current)
            observations.append(path)
            return ("c" if drift and len(observations) > 1 else "a") * 64

        def write(path, contents):
            data[path] = contents
            return len(contents)

        args = SimpleNamespace(from_dir=source, key=None, apply=apply)
        with (patch.object(updater, "tempfile") as temp,
              patch.object(updater.platform, "machine", return_value="x86_64"),
              patch.object(updater, "get", side_effect=AssertionError("network")),
              patch.object(updater, "bounded_read", side_effect=lambda path, limit: data[path]),
              patch.object(Path, "write_bytes", autospec=True, side_effect=write),
              patch.object(Path, "read_bytes", autospec=True, side_effect=data.__getitem__),
              patch.object(Path, "rglob", return_value=()),
              patch.object(updater, "sp"), patch.object(updater, "shutil"),
              patch.object(updater, "selected", return_value=old),
              patch.object(updater, "validate_tree", side_effect=observe),
              patch.object(updater, "extract"), patch.object(updater, "atomic_json") as publish,
              redirect_stdout(StringIO())):
            temp.TemporaryDirectory.return_value = nullcontext(scratch)
            temp.mkdtemp.return_value = str(candidate)
            if drift:
                with self.assertRaisesRegex(ValueError, "changed"):
                    updater.package(args, scratch)
                publish.assert_not_called()
            else:
                updater.package(args, scratch)
                if apply:
                    publish.assert_called_once_with(scratch / "active.json", dict(
                        current=str(candidate), previous=str(current),
                        hashes=dict(current="b" * 64, previous="a" * 64)))
                else:
                    publish.assert_not_called()

    def test_never_repin_a_changed_rollback_target(self):
        self.update(drift=True)

    def test_bootstrap_drift_must_not_create_an_unusable_rollback(self):
        self.update(drift=True, bootstrap=True)

    def test_unchanged_target_keeps_legacy_hashes_and_preview_is_inert(self):
        for bootstrap in (False, True):
            with self.subTest(bootstrap=bootstrap):
                self.update(bootstrap=bootstrap, apply=False)
                self.update(bootstrap=bootstrap)


if __name__ == "__main__":
    unittest.main()
