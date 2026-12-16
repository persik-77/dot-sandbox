"""Offline Core 0.4.0 updater compatibility. No real key, process or install."""
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
import updater

ROOT = Path(core.__file__).resolve().parent
# Independent v0.4.0 selector contract. This is not the package allowlist.
CORE_040 = """
.dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
dot dot-sandbox run.sh remote/connect.py
build_env.py checkpoints.py cli040.py compare.py connect_guide.py core.py dashboard.py
dot.py environments.py handoff.py init_wizard.py integrations.py intelligence.py
lifecycle.py policy.py projects.py results.py review.py sessions.py setup_cli.py
smoke.py storage.py updater.py verify.py wire_meter.py
profiles/manifest.json profiles/package.json examples/profile-smoke.py
examples/demo/sums.py examples/demo/test_sums.py examples/demo/README.md
examples/fullstack/api.py examples/fullstack/test_api.py examples/fullstack/package.json
examples/fullstack/index.html examples/fullstack/src/main.jsx
examples/react/package.json examples/react/index.html examples/react/src/main.jsx
""".split()


class ArchiveRequested(Exception):
    pass


def package(schema=1, version="0.4.1", *, root=None, apply=False, archive=None):
    """Run the actual decision flow with in-memory I/O and an inert verifier."""
    source = Path("/fixture/source")
    args = SimpleNamespace(from_dir=source, key=None, apply=apply)
    manifest = dict(version=version, settings_schema=schema,
                    sha256={"amd64": sha256(b"fixture").hexdigest()})
    files = {source / "manifest.json": json.dumps(manifest).encode(),
             source / "manifest.sig": b"", None: b""}
    state_read = updater.bounded_read

    def read(path, limit, **kwargs):
        if path == source / "dot-sandbox-linux-amd64.zip":
            if archive is None:
                raise ArchiveRequested
            return archive
        if root is not None and path == root / "active.json":
            return state_read(path, limit, **kwargs)
        return files[path]

    def write(path, data):
        files[path] = data
        return len(data)

    with (patch.object(updater, "tempfile") as scratch,
          patch.object(updater.platform, "machine", return_value="x86_64"),
          patch.object(updater, "bounded_read", side_effect=read),
          patch.object(Path, "write_bytes", autospec=True, side_effect=write),
          patch.object(Path, "read_bytes", autospec=True, side_effect=files.__getitem__),
          patch.object(Path, "rglob", return_value=()),
          patch.object(updater, "extract"), patch.object(updater, "shutil"),
          patch.object(updater, "sp"), patch("builtins.print")):
        scratch.TemporaryDirectory.return_value = nullcontext(Path("/fixture/scratch"))
        scratch.mkdtemp.return_value = "/fixture/candidate"
        updater.package(args, root)


class Compatibility(unittest.TestCase):
    def test_incompatible_schema_never_reaches_archive(self):
        for value in (True, 1.0, False, 2, "1", None):
            with self.subTest(schema=repr(value)), self.assertRaisesRegex(ValueError, "Incompatible"):
                package(value)

    def test_legacy_and_later_metadata_reach_archive(self):
        for version in ("0.4.0", "0.4.1"):
            with self.subTest(version=version), self.assertRaises(ArchiveRequested):
                package(1, version)

    def test_v040_tree_digest_is_still_accepted(self):
        hashes = {n: sha256((ROOT / n).read_bytes()).hexdigest() for n in CORE_040}
        self.assertEqual(len(hashes), 49)
        digest = sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        choice = dict(previous=str(ROOT), hashes=dict(previous=digest))
        self.assertEqual(updater.checked(choice, "previous"), ROOT)


class Selector(unittest.TestCase):
    def setUp(self):
        self.root = Path("/fixture/versions")
        self.before, self.after = "/fixture/v0.4.0", "/fixture/candidate"
        self.trees = {self.before: "a" * 64, self.after: "b" * 64}
        self.hashes = dict(current=self.trees[self.after], previous=self.trees[self.before])
        self.pointer = None

        def publish(path, value):
            self.assertEqual(path, self.root / "active.json")
            # core.atomic_json's exact v0.4.0 serialization, in memory.
            self.pointer = (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()

        def read(path, limit, **kwargs):
            self.assertEqual((path, limit), (self.root / "active.json", 4096))
            self.assertTrue(kwargs["private_file"])
            if self.pointer is None:
                raise FileNotFoundError
            if len(self.pointer) > limit:
                raise ValueError("unreadable selector")
            return self.pointer

        self.publish = self.enterContext(patch.object(updater, "atomic_json", side_effect=publish))
        self.enterContext(patch.object(updater, "bounded_read", side_effect=read))
        self.enterContext(patch.object(updater, "state_root", return_value=self.root.parent))
        self.enterContext(patch.object(updater, "private", return_value=self.root))
        self.enterContext(patch.object(updater, "locked", side_effect=lambda _: nullcontext()))
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.enterContext(patch.object(updater, "validate_tree", side_effect=lambda p: self.trees[str(p)]))
        self.enterContext(patch("builtins.print"))
        updater.activate(self.root, self.after, self.before, hashes=self.hashes)

    def test_first_update_checks_digest_previews_and_can_return_to_bootstrap(self):
        self.pointer = None  # v0.4.0 launcher, no active.json yet
        self.publish.reset_mock()
        origin = str(Path(updater.__file__).resolve().parent)
        self.trees[origin] = self.trees[self.before]
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            package(root=self.root, apply=True, archive=b"damaged")
        package(root=self.root, archive=b"fixture")
        self.publish.assert_not_called()
        self.assertIsNone(self.pointer)
        package(root=self.root, apply=True, archive=b"fixture")
        self.publish.assert_called_once_with(
            self.root / "active.json",
            dict(current=self.after, previous=origin, hashes=self.hashes))
        updater.main("rollback", ["--apply"])
        self.assertEqual(updater.checked(updater.selected(self.root), "current"), Path(origin))

    def test_existing_selector_with_changed_current_is_not_rebased(self):
        before = self.pointer
        self.trees[self.after] = "c" * 64
        self.publish.reset_mock()
        with self.assertRaisesRegex(ValueError, "changed"):
            package(root=self.root, apply=True, archive=b"fixture")
        self.publish.assert_not_called()
        self.assertEqual(self.pointer, before)

    def test_preview_rollback_and_reverse_preserve_both_bindings(self):
        before = self.pointer
        updater.main("rollback", [])
        self.assertEqual(self.pointer, before)
        updater.main("rollback", ["--apply"])
        other = updater.selected(self.root)
        self.assertEqual((other["current"], other["previous"]), (self.before, self.after))
        self.assertEqual(other["hashes"], dict(current="a" * 64, previous="b" * 64))
        updater.main("rollback", ["--apply"])
        self.assertEqual(self.pointer, before)

    def test_changed_previous_tree_does_not_replace_selector(self):
        before = self.pointer
        self.trees[self.before] = "c" * 64
        with self.assertRaisesRegex(ValueError, "changed"):
            updater.main("rollback", ["--apply"])
        self.assertEqual(self.pointer, before)

    def test_legacy_byte_limit_is_inclusive_and_failure_is_atomic(self):
        # A long but valid path: each UTF-8 component is under 255 bytes.
        # Non-ASCII names expand further under the legacy ASCII JSON encoding.
        path = self.after + ("/" + "я" * 100) * 6
        extra = 4096 - len(self.pointer) - 6 * 601
        self.assertTrue(1 < extra < 255)
        path += "/" + "x" * (extra - 1)
        updater.activate(self.root, path, self.before, hashes=self.hashes)
        self.assertEqual(len(self.pointer), 4096)
        self.assertEqual(updater.selected(self.root)["current"], path)
        before = self.pointer
        self.publish.reset_mock()
        with self.assertRaises(ValueError):
            updater.activate(self.root, path + "x", self.before, hashes=self.hashes)
        self.publish.assert_not_called()
        self.assertEqual(self.pointer, before)
        self.assertEqual(updater.selected(self.root)["current"], path)


if __name__ == "__main__":
    unittest.main()
