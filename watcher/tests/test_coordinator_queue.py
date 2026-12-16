"""v2 queue regressions. Temporary databases and in-memory peers only."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from watcher import coordinator as c
from watcher.controller import Task


KEY, DIGEST, OTHER = "a" * 64, "b" * 64, "c" * 64


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "coordinator.sqlite3"
        self.path.touch(mode=0o600)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(c.COORDINATOR_DDL)
        self.expires = int(time.time()) + 600
        self.task = Task("4", 3, "author-4", ("pkg/a.py",), self.expires, 60, "job-01")
        self.seen = []
        self.queue = c.SQLiteCoordinator(self.home, receiver=self.accept)

    def sql(self, text, *args):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            return db.execute(text, args).fetchall()

    def authorize(self, task=None, *, grant=True):
        task = task or self.task
        token = c.approval_id(task)
        self.sql("INSERT INTO routes VALUES (?,?)", token, task.author)
        if grant:
            self.sql("INSERT INTO approvals VALUES (?,?,?,?)", token, c.PROFILE,
                     task.next_id, self.expires)
        return token

    def accept(self, request):
        self.seen.append(request)
        return c.Ack(request, "ACCEPTED")

    def test_outbox_commit_precedes_offer_and_exact_receipt(self):
        token = self.authorize()
        at_offer = []

        def accept(request):
            at_offer.append(self.sql("SELECT request_key FROM outbox"))
            at_offer.append(self.sql("SELECT * FROM receipts"))
            return self.accept(replace(request))

        queue = c.SQLiteCoordinator(self.home, receiver=accept)
        self.assertIs(queue.issue(self.task, KEY, DIGEST), True)
        self.assertEqual(at_offer, [[(KEY,)], []])
        self.assertEqual(self.seen, [c.Request(KEY, "ISSUE", token, "author-4",
                                              None, "job-01", DIGEST)])
        self.assertEqual(self.sql("SELECT request_key,status FROM receipts"), [(KEY, "ACCEPTED")])
        self.assertIs(queue.admitted(self.task), False)

    def test_disconnected_reserves_but_never_acknowledges_or_replays(self):
        self.authorize()
        offline = c.SQLiteCoordinator(self.home)
        self.assertIs(offline.admitted(self.task), True)
        self.assertIs(offline.issue(self.task, KEY, DIGEST), False)
        self.assertIs(offline.signal(self.task, "DISPATCH_UNCERTAIN", OTHER), False)
        self.assertEqual(self.sql("SELECT kind FROM outbox ORDER BY rowid"),
                         [("ISSUE",), ("SIGNAL",)])
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.assertIs(self.queue.signal(self.task, "BLOCKED", DIGEST), False)
        self.assertEqual(self.seen, [])

    def test_route_only_permits_single_fixed_signal_and_blocks_later_issue(self):
        token = self.authorize(grant=False)
        self.assertIs(self.queue.admitted(self.task), False)
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.assertIs(self.queue.signal(self.task, "not-in-allowlist", KEY), False)
        self.assertIs(self.queue.signal(self.task, "NO_ADMISSION", KEY), True)
        self.assertIs(self.queue.signal(self.task, "BLOCKED", OTHER), False)
        self.sql("INSERT INTO approvals VALUES (?,?,?,?)", token, c.PROFILE,
                 self.task.next_id, self.expires)
        self.assertIs(self.queue.issue(self.task, OTHER, DIGEST), False)
        self.assertEqual(self.seen, [c.Request(KEY, "SIGNAL", token, "author-4",
                                              "NO_ADMISSION", None, None)])

    def test_missing_revoked_wrong_route_profile_expiry_or_next_id(self):
        self.assertIs(self.queue.admitted(self.task), False)
        self.assertIs(self.queue.signal(self.task, "BLOCKED", OTHER), False)
        self.authorize()
        self.assertIs(self.queue.admitted(self.task), True)
        self.sql("UPDATE routes SET author='other'")
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.assertIs(self.queue.signal(self.task, "BLOCKED", OTHER), False)
        self.sql("UPDATE routes SET author=?", self.task.author)
        for profile, next_id, expires in (
                ("unknown", "job-01", self.expires), (c.PROFILE, "other", self.expires),
                (c.PROFILE, None, self.expires), (c.PROFILE, "job-01", 1)):
            self.sql("UPDATE approvals SET profile=?,next_id=?,expires=?",
                     profile, next_id, expires)
            self.assertIs(self.queue.admitted(self.task), False)
            self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.sql("DELETE FROM approvals")
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.assertEqual(self.sql("SELECT * FROM outbox"), [])
        self.assertEqual(self.seen, [])

    def test_scope_and_strict_inputs(self):
        self.authorize()
        for change in (dict(root="1"), dict(root="3"), dict(slot=True), dict(slot=6),
                       dict(timeout=10), dict(deadline=self.expires + 1), dict(author="else"),
                       dict(expected=("other.md",)), dict(cards=("report.md",)),
                       dict(next_id="other"), dict(next_id="bad; value"), dict(next_id=None)):
            with self.subTest(change=change):
                forged = replace(self.task, **change)
                self.assertIs(self.queue.admitted(forged), False)
                self.assertIs(self.queue.issue(forged, KEY, DIGEST), False)
                self.assertIs(self.queue.signal(forged, "BLOCKED", KEY), False)
        for bad in (None, True, "A" * 64, "1" * 63, "0" * 64 + "\n"):
            self.assertIs(self.queue.issue(self.task, bad, DIGEST), False)
            self.assertIs(self.queue.issue(self.task, KEY, bad), False)
            self.assertIs(self.queue.signal(self.task, "BLOCKED", bad), False)
        self.assertEqual(self.sql("SELECT * FROM outbox"), [])
        self.assertEqual(self.seen, [])

    def test_expired_task_or_no_successor(self):
        expired = replace(self.task, deadline=1)
        self.authorize(expired)
        self.assertIs(self.queue.admitted(expired), False)
        self.assertIs(self.queue.issue(expired, KEY, DIGEST), False)
        terminal = replace(self.task, next_id=None)
        self.authorize(terminal)
        self.assertIs(self.queue.admitted(terminal), True)
        self.assertIs(self.queue.issue(terminal, KEY, DIGEST), False)
        self.assertEqual(self.sql("SELECT * FROM outbox"), [])

    def test_boolean_partial_wrong_status_and_mismatched_fields_never_ack(self):
        replies = [lambda r: True, lambda r: 1, lambda r: {"key": r.key},
                   lambda r: c.Ack(r, "QUEUED"), lambda r: c.Ack(None, "ACCEPTED")]
        for change in (dict(key=OTHER), dict(kind="SIGNAL"), dict(task_hash=OTHER),
                       dict(author="other"), dict(code="BLOCKED"), dict(next_id="other"),
                       dict(digest=OTHER)):
            replies.append(lambda r, change=change: c.Ack(replace(r, **change), "ACCEPTED"))
        for index, reply in enumerate(replies, 1):
            with self.subTest(index=index):
                task = replace(self.task, next_id=f"job-{index}")
                self.authorize(task)
                queue = c.SQLiteCoordinator(self.home, receiver=reply)
                self.assertIs(queue.issue(task, f"{index:064x}", DIGEST), False)
                self.assertIs(self.queue.issue(task, OTHER, DIGEST), False)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM outbox"), [(len(replies),)])
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])
        self.assertEqual(self.seen, [])

    def test_wrong_signal_code_in_ack(self):
        self.authorize(grant=False)
        queue = c.SQLiteCoordinator(
            self.home, receiver=lambda r: c.Ack(replace(r, code="DEADLINE"), "ACCEPTED"))
        self.assertIs(queue.signal(self.task, "BLOCKED", KEY), False)
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])

    def test_crash_after_reservation_is_not_replayed(self):
        class PowerLost(BaseException):
            pass

        def interrupt(request):
            self.seen.append(request)
            raise PowerLost

        self.authorize()
        queue = c.SQLiteCoordinator(self.home, receiver=interrupt)
        with self.assertRaises(PowerLost):
            queue.issue(self.task, KEY, DIGEST)
        self.assertIs(self.queue.issue(self.task, OTHER, DIGEST), False)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])

    def test_error_or_late_ack_is_not_retried(self):
        def failed(_request):
            raise OSError("no receipt")

        self.authorize()
        queue = c.SQLiteCoordinator(self.home, receiver=failed)
        self.assertIs(queue.issue(self.task, KEY, DIGEST), False)
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        ready = threading.Event()
        stopped = threading.Event()

        def late(request):
            ready.wait(2)
            stopped.set()
            return self.accept(request)

        queue = c.SQLiteCoordinator(self.home, receiver=late)
        try:
            with patch.object(c, "_ACK_SECONDS", 0.1):
                self.assertIs(queue.signal(self.task, "DISPATCH_UNCERTAIN", OTHER), False)
        finally:
            ready.set()
        self.assertTrue(stopped.wait(1))
        self.assertIs(self.queue.signal(self.task, "BLOCKED", DIGEST), False)
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])

    def test_dedup_across_instances_key_assignment_and_successor(self):
        self.authorize()

        # Force the collision after reserve and before ACK, without relying
        # on timing or a pool of workers. Use a fresh connection for it.
        overlap = []

        def accept(request):
            peer = c.SQLiteCoordinator(self.home, receiver=self.accept)
            overlap.append(peer.issue(self.task, KEY, DIGEST))
            return self.accept(request)

        first = c.SQLiteCoordinator(self.home, receiver=accept)
        self.assertIs(first.issue(self.task, KEY, DIGEST), True)
        self.assertEqual(overlap, [False])
        self.assertIs(self.queue.issue(self.task, OTHER, OTHER), False)
        other = replace(self.task, slot=2)
        self.authorize(other)
        self.assertIs(self.queue.issue(other, OTHER, DIGEST), False)
        new = replace(other, next_id="job-02")
        self.authorize(new)
        self.assertIs(self.queue.issue(new, KEY, DIGEST), False)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.sql("SELECT request_key FROM receipts"), [(KEY,)])

    def test_unprovisioned_private_path_and_schema_drift(self):
        missing = self.home / "missing"
        queue = c.SQLiteCoordinator(missing, receiver=self.accept)
        self.assertIs(queue.admitted(self.task), False)
        self.assertIs(queue.issue(self.task, KEY, DIGEST), False)
        self.assertFalse(missing.exists())
        self.authorize()
        self.sql("PRAGMA user_version=1")
        self.assertIs(self.queue.admitted(self.task), False)
        self.sql("PRAGMA user_version=2")
        self.sql("DROP INDEX one_issue")
        self.assertIs(self.queue.issue(self.task, KEY, DIGEST), False)
        self.assertEqual(self.seen, [])

    def test_receipt_write_failure_never_confirms_or_replays(self):
        self.authorize()

        def receipt_lost(request):
            self.sql("PRAGMA user_version=1")
            return self.accept(request)

        queue = c.SQLiteCoordinator(self.home, receiver=receipt_lost)
        self.assertIs(queue.issue(self.task, KEY, DIGEST), False)
        self.sql("PRAGMA user_version=2")
        self.assertIs(self.queue.issue(self.task, OTHER, DIGEST), False)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.sql("SELECT * FROM receipts"), [])
