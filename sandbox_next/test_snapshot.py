"""Offline contract tests. Fake authority is injected, never a production default."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sandbox_next import snapshot as s


def h(data):
    return sha256(data).hexdigest()


def rev(m):
    return h(json.dumps(m, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                        allow_nan=False).encode("utf-8"))


class Host:
    def __init__(self, view, scope):
        self.view = view
        self.scope = scope
        self.blocks = set()
        self.revoked = False
        self.proof = None
        self.reject = None
        self.leases = []

    @contextmanager
    def lease(self, scope, operation):
        if self.revoked or scope != self.scope:
            raise RuntimeError("no lease")
        self.leases.append(operation)
        yield self.view

    def permits(self, scope, access, path):
        return not self.revoked and scope == self.scope and (access, path) not in self.blocks

    def safe_bytes(self, data):
        return self.reject is None or self.reject not in data

    def tests_passed(self, scope, source, candidate):
        return self.proof == (scope, source, candidate)


@unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "POSIX required")
class SnapshotTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.source, self.slot, self.candidate, self.original = [root / n for n in
                ("copy", "slot", "candidate", "original")]
        for d in (self.source, self.slot, self.candidate, self.original):
            d.mkdir(mode=0o700)
        self.old = {"lib/a.py": "x = 'café'\r\n".encode(), "README": b"without final newline"}
        self.new = {"lib/a.py": "x = 'té'\n".encode(), "notes": b""}
        for path, values in ((self.original, self.old), (self.source, self.old),
                             (self.candidate, self.new)):
            for name, data in values.items():
                target = path / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(data)
        def fd(path):
            result = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, result)
            return result
        self.fd = fd
        self.m = {p: h(b) for p, b in self.old.items()}
        self.cm = {p: h(b) for p, b in self.new.items()}
        self.scope = s.Scope("owner", "actor", "code", "task", rev(self.m))
        self.host = Host(s.View(fd(self.source), self.m, fd(self.slot),
                                fd(self.candidate), self.cm), self.scope)
        self.host.proof = (self.scope, self.scope.revision, rev(self.cm))

    def capture(self):
        return s.capture(self.host, self.scope)

    def test_roundtrip_isolated_normalized_no_overwrite(self):
        source_file = self.source / "lib/a.py"
        source_file.chmod(0o755)
        snap = self.capture()
        self.assertEqual(dict(snap.rows), self.old)
        self.assertEqual(s.restore(self.host, self.scope, snap), self.scope.revision)
        self.assertEqual(s.read_restored(self.host, self.scope), snap)
        restored = self.slot / "workspace/lib/a.py"
        self.assertEqual(restored.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(restored.stat().st_ino, source_file.stat().st_ino)
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.assertEqual(source_file.stat().st_mode & 0o777, 0o755)
        for k, body in self.old.items():
            self.assertEqual((self.original / k).read_bytes(), body)

    def test_diff_exact_bytes_unicode_add_remove_and_independent_digest(self):
        diff = s.sanitized_diff(self.host, self.scope, self.capture())
        self.assertEqual(diff.sha256, h(diff.data))
        expected = {"version": 1, "source": rev(self.m), "candidate": rev(self.cm),
                    "changes": [
            {"path": p, "before_sha256": self.m.get(p), "after_sha256": self.cm.get(p),
             "before": self.old[p].decode() if p in self.old else None,
             "after": self.new[p].decode() if p in self.new else None}
            for p in ["README", "lib/a.py", "notes"]]}
        self.assertEqual(diff.data, json.dumps(expected, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8"))
        self.assertFalse(any(self.slot.iterdir()))

    def test_base_revision_and_content_drift(self):
        snap = self.capture()
        (self.source / "lib/a.py").write_bytes(b"edit")
        for f in (self.capture, lambda: s.restore(self.host, self.scope, snap)):
            with self.assertRaises(s.Denied):
                f()
        self.assertFalse(any(self.slot.iterdir()))
        self.m["lib/a.py"] = h(b"edit")
        with self.assertRaises(s.Denied):
            self.capture()

    def test_foreign_or_tampered_snapshot_denied(self):
        snap = self.capture()
        for bad in (replace(snap, scope=replace(self.scope, task="different")),
                    replace(snap, rows=snap.rows[:-1]),
                    replace(snap, rows=(("README", b"unapproved"),) + snap.rows[1:])):
            with self.subTest(bad=bad.scope.task), self.assertRaises(s.Denied):
                s.restore(self.host, self.scope, bad)
        self.assertFalse(any(self.slot.iterdir()))

    def test_manifest_traversal_collision_invalid_hash(self):
        for m in ({"../outside": h(b"")}, {"/absolute": h(b"")},
                  {"dir": h(b""), "dir/file": h(b"")}, {"secrets/data.py": h(b"")},
                  {"A/x": h(b""), "a/y": h(b"")}, {"README": "ABC"}, {}):
            self.host.view = replace(self.host.view, baseline=m)
            self.scope = replace(self.scope, revision=rev(m))
            self.host.scope = self.scope
            with self.subTest(m=m), self.assertRaises(s.Denied):
                self.capture()

    def test_extra_or_missing_entry_denied(self):
        extra = self.source / "extra"
        extra.mkdir()
        with self.assertRaises(s.Denied):
            self.capture()
        extra.rmdir()
        (self.source / "README").unlink()
        with self.assertRaises(s.Denied):
            self.capture()

    def test_leaf_symlink_and_hardlink_refused(self):
        f = self.source / "README"
        f.unlink()
        f.symlink_to(self.original / "README")
        with self.assertRaises(s.Denied):
            self.capture()
        f.unlink()
        os.link(self.original / "README", f)
        with self.assertRaises(s.Denied):
            self.capture()

    def test_directory_link_and_fifo_refused_without_blocking(self):
        d = self.source / "lib"
        (d / "a.py").unlink()
        d.rmdir()
        d.symlink_to(self.original / "lib", target_is_directory=True)
        with self.assertRaises(s.Denied):
            self.capture()
        d.unlink()
        d.mkdir()
        os.mkfifo(d / "a.py")
        with self.assertRaises(s.Denied):
            self.capture()

    def test_bounds_on_count_individual_and_aggregate(self):
        for limit, value in (("MAX_FILES", 1), ("MAX_FILE", 4), ("MAX_TOTAL", 20)):
            with self.subTest(limit=limit), patch.object(s, limit, value), self.assertRaises(s.Denied):
                self.capture()

    def test_missing_lease_or_false_permission_not_implicit_authority(self):
        with self.assertRaises(s.Denied):
            s.capture(None, self.scope)
        self.host.blocks.add(("read", "README"))
        with self.assertRaises(s.Denied):
            self.capture()
        self.host.blocks.clear()
        snap = self.capture()
        self.host.revoked = True
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.host.revoked = False
        self.host.blocks.add(("write", "README"))
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.assertFalse(any(self.slot.iterdir()))

    def test_overlap_private_slot_and_untrusted_preexisting_content(self):
        snap = self.capture()
        original_view = self.host.view
        self.host.view = replace(original_view, destination_fd=self.fd(self.source / "lib"))
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.host.view = original_view
        self.slot.chmod(0o755)
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.slot.chmod(0o700)
        (self.slot / "workspace").symlink_to(self.original, target_is_directory=True)
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        with self.assertRaises(s.Denied):
            s.read_restored(self.host, self.scope)
        self.assertTrue((self.slot / "workspace").is_symlink())

    def test_interruption_before_publish_quarantines_partial_slot(self):
        snap = self.capture()
        with patch.object(s, "_put", side_effect=OSError("test stop")), self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.assertFalse((self.slot / "workspace").exists())
        self.assertTrue((self.slot / ".restoring").is_dir())
        with self.assertRaises(s.Denied):
            s.read_restored(self.host, self.scope)
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)

    def test_interruption_after_rename_blocks_read_even_when_tree_exists(self):
        snap = self.capture()
        with patch.object(s.os, "rmdir", side_effect=OSError("test stop")), self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)
        self.assertTrue((self.slot / "workspace").is_dir())
        with self.assertRaises(s.Denied):
            s.read_restored(self.host, self.scope)
        with self.assertRaises(s.Denied):
            s.restore(self.host, self.scope, snap)

    def test_readback_rejects_later_drift(self):
        s.restore(self.host, self.scope, self.capture())
        (self.slot / "workspace/README").write_bytes(b"different")
        with self.assertRaises(s.Denied):
            s.read_restored(self.host, self.scope)

    def test_diff_requires_exact_passing_evidence(self):
        snap = self.capture()
        for p in (None, (self.scope, rev(self.cm), rev(self.m)),
                  (replace(self.scope, actor="another"), rev(self.m), rev(self.cm))):
            self.host.proof = p
            with self.assertRaises(s.Denied):
                s.sanitized_diff(self.host, self.scope, snap)

    def test_write_guard_covers_deleted_and_added_files(self):
        snap = self.capture()
        for p in ("README", "notes", "lib/a.py"):
            self.host.blocks = {("write", p)}
            with self.assertRaises(s.Denied):
                s.sanitized_diff(self.host, self.scope, snap)

    def test_declared_candidate_does_not_override_observed_bytes(self):
        snap = self.capture()
        (self.candidate / "notes").write_bytes(b"different")
        with self.assertRaises(s.Denied):
            s.sanitized_diff(self.host, self.scope, snap)

    def test_secret_filter_on_source_candidate_and_final_payload(self):
        self.host.reject = b"final newline"
        with self.assertRaises(s.Denied):
            self.capture()
        self.host.reject = None
        snap = self.capture()
        for pattern in ("té".encode(), b'"changes":'):
            self.host.reject = pattern
            with self.assertRaises(s.Denied):
                s.sanitized_diff(self.host, self.scope, snap)

    def test_invalid_text_and_diff_size_bound(self):
        snap = self.capture()
        with patch.object(s, "MAX_DIFF", 10), self.assertRaises(s.Denied):
            s.sanitized_diff(self.host, self.scope, snap)
        for body in (b"\xff", b"\x00bad"):
            (self.candidate / "notes").write_bytes(body)
            self.cm["notes"] = h(body)
            self.host.proof = (self.scope, rev(self.m), rev(self.cm))
            with self.assertRaises(s.Denied):
                s.sanitized_diff(self.host, self.scope, snap)


if __name__ == "__main__":
    unittest.main()
