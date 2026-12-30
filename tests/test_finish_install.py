"""Offline installer, update and recovery gates. No process or real activation."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
from io import BytesIO, StringIO
import json
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import setup_cli
import test_distribution_install as launcher
import updater


class Installation(unittest.TestCase):
    def preview(self):
        # The existing private-prefix fixture directs every syscall to a dict.
        fixture = launcher.PrivateLauncher()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_root_package_cannot_replace_a_required_module(self):
        fixture = self.preview()
        for module in ("cli", "core", "policy"):
            folder = launcher.ROOT / module
            fixture.dirs.add(folder)
            with self.subTest(module=module), patch.dict(
                    fixture.files, {folder / "__init__.py": b"inert"}):
                fixture.run_plan(code=1)
        self.assertFalse(fixture.mutations)

    def test_nested_imports_cannot_be_substituted(self):
        fixture = self.preview()
        for module in ("runtime/ledger", "verification/_flow"):
            parent = launcher.ROOT / "autopilot" / module
            fixture.dirs.add(parent)
            with self.subTest(module=module), patch.dict(
                    fixture.files, {parent / "__init__.pyc": b"inert"}):
                fixture.run_plan(code=1)
        self.assertFalse(fixture.mutations)

    def test_native_extensions_cannot_replace_nested_sources(self):
        fixture = self.preview()
        for module in ("core", "autopilot/runtime/__init__", "autopilot/verification/_patch"):
            for suffix in EXTENSION_SUFFIXES:
                path = launcher.ROOT / (module + suffix)
                with self.subTest(module=module, suffix=suffix), patch.dict(
                        fixture.files, {path: b"inert"}):
                    fixture.run_plan(code=1)
        self.assertFalse(fixture.mutations)

    def test_setup_action_requires_the_whole_option(self):
        with (patch.object(setup_cli, "install_cli") as install,
              patch.object(setup_cli, "sp") as processes, redirect_stderr(StringIO())):
            with self.assertRaises(SystemExit) as exc:
                setup_cli.main(["--install-cl"])
            self.assertEqual(exc.exception.code, 2)
            install.assert_not_called()
            processes.run.assert_not_called()

    def test_setup_rejects_indirect_directory_before_creating_it(self):
        with (patch.object(setup_cli.os, "getuid", return_value=1234),
              patch.object(setup_cli.os, "geteuid", return_value=1234),
              patch.object(Path, "resolve", return_value=Path("/fixture/other")),
              patch.object(Path, "mkdir", side_effect=AssertionError("creation reached"))):
            with self.assertRaises(ValueError):
                setup_cli.install_cli(Path("/fixture/indirect/new-bin"))

    def test_setup_does_not_publish_a_failed_write(self):
        directory = Path("/fixture/bin")
        info = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=1234)
        fake = Mock()
        fake.getuid.return_value = fake.geteuid.return_value = 1234
        fake.getgid.return_value = fake.getegid.return_value = 1234
        fake.urandom.return_value = b"x" * 16
        for flag in ("O_CREAT", "O_EXCL", "O_WRONLY", "O_NOFOLLOW"):
            setattr(fake, flag, getattr(setup_cli.os, flag))
        fake.fdopen.return_value = nullcontext(Mock(write=Mock(side_effect=OSError("disk"))))
        with (patch.object(setup_cli, "os", fake), patch.object(Path, "mkdir"),
              patch.object(Path, "resolve", return_value=directory),
              patch.object(Path, "lstat", return_value=info),
              patch.object(Path, "unlink") as unlink):
            with self.assertRaises(OSError):
                setup_cli.install_cli(directory)
            self.assertNotEqual(fake.open.call_args.args[0], directory / "dot-sandbox")
            fake.link.assert_not_called()
            unlink.assert_called_once()


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The trusted recipe catalog reads its profile once at import. Do that
        # before replacing Path.open, including when this class runs by itself.
        import environments
        cls.recipes = set(environments.FILES)

    def test_packed_and_source_core_payloads_still_extract_in_memory(self):
        import release_pack
        self.assertLessEqual(self.recipes, release_pack.FILES)
        for extra in ("install.sh", "release_pack.py"):
            names = (release_pack.FILES - {"install.sh"}) | {extra}
            stream = BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                for name in sorted(names):
                    archive.writestr(name, name.encode())
            writes = {}

            def open_output(path, mode):
                self.assertEqual(mode, "xb")
                key = str(path.relative_to("/fixture"))
                self.assertNotIn(key, writes)
                return nullcontext(Mock(write=lambda data: writes.__setitem__(key, data)))

            with (self.subTest(extra=extra), patch.object(Path, "mkdir"),
                  patch.object(Path, "open", autospec=True, side_effect=open_output),
                  patch.object(Path, "chmod")):
                updater.extract(stream.getvalue(), Path("/fixture"))
                self.assertEqual(writes, {name: name.encode() for name in names})

    def check(self, name, mode=stat.S_IFREG | 0o600):
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("dot.py", b"# fixture\n")
            entry = zipfile.ZipInfo(name)
            entry.external_attr = mode << 16
            archive.writestr(entry, b"")
        with (patch.object(Path, "mkdir") as mkdir, patch.object(Path, "open") as write,
              patch.object(Path, "chmod")):
            with self.assertRaises(ValueError):
                updater.extract(stream.getvalue(), Path("/fixture"))
            mkdir.assert_not_called()
            write.assert_not_called()

    def test_directory_link_disguised_by_a_trailing_slash(self):
        self.check("profiles/", stat.S_IFLNK | 0o777)

    def test_invalid_last_entry_is_rejected_before_first_write(self):
        self.check("../outside")

    def test_non_core_imports_are_never_staged(self):
        self.check("policy/__init__.py")

    def test_directory_file_alias_is_rejected(self):
        self.check("dot.py/", stat.S_IFDIR | 0o700)

    def test_nonprinting_names_are_rejected(self):
        for name in ("bad\nname", "a\x00b", "a/\tb"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                updater.member(name)


class Selector(unittest.TestCase):
    def setUp(self):
        self.root = Path("/fixture/versions")
        self.before = dict(current="/fixture/v2", previous="/fixture/v1",
                           hashes=dict(current="b" * 64, previous="a" * 64))

    def invalid(self, raw):
        with (patch.object(updater, "bounded_read", return_value=raw),
              self.assertRaises(ValueError)):
            updater.selected(self.root)

    def test_missing_hashes_is_not_a_new_bootstrap(self):
        self.invalid(b'{"current":"/fixture/current","previous":null}')

    def test_duplicate_nested_fields_are_rejected(self):
        raw = json.dumps(self.before).replace('"hashes": {', '"hashes": {"current": "x", ')
        self.invalid(raw.encode())

    def test_malformed_selector_cannot_point_at_arbitrary_or_identical_paths(self):
        for path in (".", "../unsafe", "/fixture/../other", "/fixture/v2",
                     "/fixture//v1", "/fixture/v1\n", None, 2):
            with self.subTest(path=path):
                self.invalid(json.dumps(dict(self.before, previous=path)).encode())
        for digest in ("", "b" * 63, "Z" * 64, 1, None):
            with self.subTest(digest=digest):
                hashes = dict(self.before["hashes"], current=digest)
                self.invalid(json.dumps(dict(self.before, hashes=hashes)).encode())

    def test_no_selector_is_the_only_hashless_bootstrap(self):
        with patch.object(updater, "bounded_read", side_effect=FileNotFoundError):
            self.assertEqual(updater.selected(self.root), dict(
                current=str(Path(updater.__file__).resolve().parent), previous=None))

    def rollback(self, digests, *, changed_selection=False, valid=False):
        later = dict(self.before, current="/fixture/other") if changed_selection else self.before
        with (patch.object(updater, "state_root", return_value=self.root.parent),
              patch.object(updater, "private", return_value=self.root),
              patch.object(updater, "locked", return_value=nullcontext()),
              patch.object(Path, "is_file", return_value=True),
              patch.object(updater, "selected", side_effect=[self.before, later]),
              patch.object(updater, "validate_tree", side_effect=digests),
              patch.object(updater, "atomic_json") as publish, redirect_stdout(StringIO())):
            if valid:
                updater.main("rollback", ["--apply"])
                publish.assert_called_once_with(self.root / "active.json", dict(
                    current="/fixture/v1", previous="/fixture/v2",
                    hashes=dict(current="a" * 64, previous="b" * 64)))
            else:
                with self.assertRaises(ValueError):
                    updater.main("rollback", ["--apply"])
                publish.assert_not_called()

    def test_rollback_rechecks_target_before_publication(self):
        self.rollback(["a" * 64, "c" * 64])

    def test_rollback_refuses_a_replaced_selection(self):
        self.rollback(["a" * 64] * 2, changed_selection=True)

    def test_recovery_does_not_repin_damaged_current_bytes(self):
        self.rollback(lambda p: ("c" if p.name == "v2" else "a") * 64, valid=True)


class Update(unittest.TestCase):
    def attempt(self, *, changed_tree=False, changed_selection=False, manifest=None,
                valid=False, apply=True):
        source, scratch = Path("/fixture/source"), Path("/fixture/scratch")
        current, candidate = Path("/fixture/current"), Path("/fixture/candidate")
        image = b"fixture"
        normal = dict(version="0.4.1", settings_schema=1, sha256={"amd64": sha256(image).hexdigest()})
        data = {source / "manifest.json": manifest or json.dumps(normal).encode(),
                source / "manifest.sig": b"", None: b"",
                source / "dot-sandbox-linux-amd64.zip": image}
        old = dict(current=str(current), previous=None)
        later = dict(old, current="/fixture/other") if changed_selection else old
        observations = []

        def observe(path):
            if path == current:
                return "a" * 64
            self.assertEqual(path, candidate)
            observations.append(path)
            return ("c" if changed_tree and len(observations) > 1 else "b") * 64

        def write(path, content):
            data[path] = content
            return len(content)

        # Inert verifier and in-memory inputs; no key, shell, download or filesystem mutation.
        args = SimpleNamespace(from_dir=source, key=None, apply=apply)
        with (patch.object(updater, "tempfile") as temp,
              patch.object(updater.platform, "machine", return_value="x86_64"),
              patch.object(updater, "get", side_effect=AssertionError("network")),
              patch.object(updater, "bounded_read", side_effect=lambda path, size: data[path]),
              patch.object(Path, "write_bytes", autospec=True, side_effect=write),
              patch.object(Path, "read_bytes", autospec=True, side_effect=data.__getitem__),
              patch.object(Path, "rglob", return_value=()),
              patch.object(updater, "sp") as verifier, patch.object(updater, "shutil") as cleanup,
              patch.object(updater, "selected", side_effect=[old, later]),
              patch.object(updater, "validate_tree", side_effect=observe),
              patch.object(updater, "extract") as extract,
              patch.object(updater, "atomic_json") as publish,
              redirect_stdout(StringIO())):
            temp.TemporaryDirectory.return_value = nullcontext(scratch)
            temp.mkdtemp.return_value = str(candidate)
            if valid:
                updater.package(args, scratch)
                verifier.run.assert_called_once()
                if apply:
                    publish.assert_called_once_with(scratch / "active.json", dict(
                        current=str(candidate), previous=str(current),
                        hashes=dict(current="b" * 64, previous="a" * 64)))
                else:
                    publish.assert_not_called()
            else:
                with self.assertRaises(ValueError):
                    updater.package(args, scratch)
                publish.assert_not_called()
                if manifest:
                    extract.assert_not_called()
                    temp.mkdtemp.assert_not_called()
                else:
                    cleanup.rmtree.assert_called_once_with(candidate)

    def test_candidate_changed_after_first_digest_does_not_activate(self):
        self.attempt(changed_tree=True)

    def test_another_selection_is_not_overwritten(self):
        self.attempt(changed_selection=True)

    def test_ambiguous_signed_metadata_fails_before_staging(self):
        for prefix in (b'"settings_schema":9,', b'"version":"0.4.0",', b'"sha256":{},'):
            digest = sha256(b"fixture").hexdigest().encode()
            with self.subTest(prefix=prefix):
                self.attempt(manifest=b'{' + prefix + b'"version":"0.4.1","settings_schema":1,'
                             b'"sha256":{"amd64":"' + digest + b'"}}')

    def test_stable_preview_and_activation_preserve_the_legacy_shape(self):
        self.attempt(valid=True, apply=False)
        self.attempt(valid=True)


if __name__ == "__main__":
    unittest.main()
