"""Offline owner-side unit tests; all sensitive-looking fixtures are synthetic."""
import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from sandbox_next import audit


def counters():
    return dict(cpu_ms=2, wall_ms=12, peak_rss_bytes=4096, read_bytes=32, written_bytes=16)


class ByteTests(unittest.TestCase):
    def test_text_source_and_plain_patch(self):
        for body in (b"return value + 1\n", "a = 'café'\n".encode(),
                     b"@@ -1 +1 @@\n-old = 2\n+new = 3\n"):
            with self.subTest(body=body):
                self.assertIs(audit.safe_bytes(body), True)

    def test_synthetic_credentials(self):
        for body in (b"sk-proj-" + b"X" * 24, b"ghp_" + b"A" * 36,
                     b"AKIA" + b"F" * 16, b"-----BEGIN OPENSSH PRIVATE KEY-----",
                     b'{"client_secret": "fixture"}', b'Authorization: Basic ZmFrZQ==',
                     b'postgresql://example:fixture@invalid.test/db', b"Authorization: Bearer dummy"):
            self.assertIs(audit.safe_bytes(body), False)

    def test_cookie_shapes(self):
        for body in (b"Cookie: sid=fixture", b"Set-Cookie: sid=fixture; HttpOnly",
                     b'{"cookies":{"a":"b"}}', b"# Netscape HTTP Cookie File\n",
                     b".invalid.test\tTRUE\t/\tFALSE\t0\tname\tfixture"):
            self.assertFalse(audit.safe_bytes(body))

    def test_reject_binary_empty_and_overflow(self):
        for body in (None, "text", bytearray(b"abc"), b"", b"\xff",
                     b"head\x00tail", b"%PDF-1.6", b"GIF89a", b"line\x0ctwo",
                     b"ok\n" * (audit.MAX_BYTES // 3 + 1), b"." * (audit.MAX_LINE + 1)):
            self.assertIs(audit.safe_bytes(body), False)

    def test_private_context_and_encoded_text(self):
        for body in (b"/home/example/notes", b"private@example.invalid",
                     b"diff --git a/.env b/.env", b"token%3Ddemo", br'{"\u0074oken":"x"}',
                     "abc\u202eexample".encode(), "ＡＰＩ＿ＫＥＹ: fake".encode()):
            self.assertFalse(audit.safe_bytes(body))

    def test_removed_added_and_context_patch_lines(self):
        phrase = b"one two six ten red sea sky fox hat rat fog sun"
        for prefix in (b"-", b"+", b" "):
            self.assertFalse(audit.safe_bytes(b"@@\n" + prefix + phrase + b"\n"))

    def test_no_truncation_before_tail(self):
        self.assertFalse(audit.safe_bytes(b"ok\n" * 4500 + b"\nCookie: sid=fixture"))


@unittest.skipUnless(os.name == "posix" and audit.fcntl is not None, "requires local POSIX flock")
class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        os.chmod(self.root, 0o700)
        self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)
        self.log = audit.ActivityLog(self.fd, keep=3, age_seconds=100)

    def record(self, t=10, op="read", **kw):
        args = dict(now=t, task_ref=42, operation=op, outcome="complete", usage=counters())
        args.update(kw)
        self.log.record(**args)

    def screen(self, channel, data, t=10):
        return self.log.screen(channel, data, now=t, task_ref=42, usage=counters())

    def test_canonical_jsonl_and_exact_resources(self):
        self.record()
        row, = self.log.events(now=10)
        self.assertEqual(row, dict(v=1, seq=1, utc=10, task_ref=42, operation="read",
                                   outcome="complete", usage=counters()))
        path, = self.root.iterdir()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.read_bytes(), json.dumps(row, sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode() + b"\n")

    def test_all_channels_block_without_persisting_payload(self):
        for channel in ("input", "history", "diagnostic", "error", "patch"):
            self.assertFalse(self.screen(channel, b"+Cookie: sid=SYNTHETIC_PRIVATE_SENTINEL"))
            row = self.log.events(now=10)[-1]
            self.assertEqual((row["operation"], row["outcome"]), ("scan_" + channel, "deny"))
            for path in self.root.iterdir():
                self.assertNotIn(b"SYNTHETIC_PRIVATE_SENTINEL", path.read_bytes())

    def test_command_and_error_text_are_never_logs(self):
        self.assertTrue(self.screen("history", b"printf 'unpublished command marker'"))
        self.assertTrue(self.screen("error", b"ValueError: an unshared detail"))
        payload = b"".join(p.read_bytes() for p in self.root.iterdir())
        for s in (b"printf", b"unpublished", b"ValueError", b"unshared"):
            self.assertNotIn(s, payload)

    def test_unknown_channel_operation_and_schema(self):
        for thunk in (lambda: self.screen("history\nforged", b"ok"),
                      lambda: self.record(op="run a raw command"), lambda: self.record(outcome="ok\n"),
                      lambda: self.record(task_ref="private-alias"), lambda: self.record(usage={}),
                      lambda: self.record(usage={**counters(), "raw_command":"fixture"}),
                      lambda: self.record(usage=dict(counters(), cpu_ms=True)),
                      lambda: self.record(usage=dict(counters(), read_bytes=-1)),
                      lambda: self.record(t=0.1), lambda: self.record(t=True),
                      lambda: self.record(task_ref=1 << 60)):
            with self.assertRaises(audit.AuditDenied):
                thunk()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_bytes_unchanged_and_oldest_drops(self):
        self.record(1)
        self.record(2)
        second = sorted(self.root.iterdir())[1]
        before = second.read_bytes()
        inode = second.stat().st_ino
        self.record(3)
        self.record(4)
        self.assertEqual((second.read_bytes(), second.stat().st_ino), (before, inode))
        rows = self.log.events(now=4)
        self.assertEqual([r["seq"] for r in rows], [2, 3, 4])
        self.assertEqual(len(list(self.root.iterdir())), 3)

    def test_expiry_exact_boundary_on_tick(self):
        self.record(1)
        self.record(2)
        self.assertEqual([r["seq"] for r in self.log.events(now=101)], [2])
        self.assertEqual(self.log.events(now=102), ())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_restart_and_clock_regression(self):
        self.record(10)
        other = audit.ActivityLog(self.fd, keep=3, age_seconds=100)
        self.assertEqual(other.events(now=10), self.log.events(now=10))
        with self.assertRaises(audit.AuditDenied):
            other.events(now=9)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_private_permissions_required(self):
        self.record()
        path, = self.root.iterdir()
        path.chmod(0o644)
        with self.assertRaises(audit.AuditDenied):
            self.log.events(now=10)
        path.chmod(0o600)
        self.root.chmod(0o750)
        with self.assertRaises(audit.AuditDenied):
            self.record()

    def test_symlink_hardlink_and_unexpected_file(self):
        with tempfile.TemporaryDirectory(dir=self.root.parent) as tmp:
            outside = Path(tmp) / "keep"
            outside.write_bytes(b"not to be modified")
            target = self.root / "0000000000000001.jsonl"
            for make in (lambda: target.symlink_to(outside), lambda: os.link(outside, target)):
                make()
                with self.assertRaises(audit.AuditDenied):
                    self.record()
                self.assertEqual(outside.read_bytes(), b"not to be modified")
                target.unlink()
            (self.root / "unknown").touch()
            with self.assertRaises(audit.AuditDenied):
                self.record()

    def test_corrupt_jsonl_fails_closed_even_when_expired(self):
        self.record()
        path, = self.root.iterdir()
        original = path.read_bytes()
        for bad in (b"", original[:-1], b" " + original, original.replace(b'"v":1', b'"v":1,"v":1'),
                    original.replace(b'"read"', b'"PRIVATE_TEXT"')):
            path.write_bytes(bad)
            with self.assertRaises(audit.AuditDenied):
                self.record(200)
            self.assertEqual(path.read_bytes(), bad)

    def test_sequence_gap_rejected_without_pruning(self):
        for t in (1, 2, 3):
            self.record(t)
        sorted(self.root.iterdir())[1].unlink()
        with self.assertRaises(audit.AuditDenied):
            self.log.events(now=200)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_interrupted_short_write_blocks_next_append(self):
        with mock.patch.object(audit.os, "write", return_value=0):
            with self.assertRaises(audit.AuditDenied):
                self.record()
        with self.assertRaises(audit.AuditDenied):
            self.record()
        path, = self.root.iterdir()
        self.assertEqual(path.read_bytes(), b"")

    def test_unknown_durability_never_returns_screen_allow(self):
        with mock.patch.object(audit.os, "fsync", side_effect=OSError("PRIVATE_FIXTURE")):
            with self.assertRaisesRegex(audit.AuditDenied, "^audit unavailable$"):
                self.screen("input", b"ordinary")

    def test_invalid_limits_and_fd(self):
        for opts in (dict(keep=0), dict(keep=True), dict(keep=audit.MAX_SEGMENTS + 1),
                     dict(age_seconds=0)):
            with self.assertRaises(audit.AuditDenied):
                audit.ActivityLog(self.fd, **opts)
        with self.assertRaises(audit.AuditDenied):
            audit.ActivityLog(-1)

    def test_cooperating_threads_preserve_sequence_and_cap(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.record(), range(16)))
        self.assertEqual([r["seq"] for r in self.log.events(now=10)], [14, 15, 16])


if __name__ == "__main__":
    unittest.main()
