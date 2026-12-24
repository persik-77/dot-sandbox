"""Independent offline gate: a handoff, a correlated reply and success differ.

No network, desktop, live adapter or credentials. Local synthetic records only.
Run from a disposable private work directory with the checkout on sys.path.
"""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from autopilot import db_schema, task_journal, stage_attempts, action_reservations, task_ownership, state_location, reply_correlation, release
from autopilot.contracts import ConflictError, State, canonical_json, digest
from autopilot.personal_bridge import Acceptance
from autopilot.runtime46 import Meter, Supervisor
from bridge import Request, Session
from watcher import coordinator as queue
from watcher.controller import Task


class WorkerLifecycle(unittest.TestCase):
    """Simulated peer, real SQLite and real workers. No timing sleeps."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd())))
        self.file = self.home / "coordinator.sqlite3"
        self.file.touch(mode=0o600)
        self.end = int(time.time()) + 600
        with closing(sqlite3.connect(self.file)) as conn:
            conn.executescript(queue.COORDINATOR_DDL)
        self.task = self.grant(1)
        self.key = digest("local-a")
        self.body = digest("body")
        self.seen = []

    def sql(self, stmt, *args):
        with closing(sqlite3.connect(self.file, isolation_level=None)) as db:
            return db.execute(stmt, args).fetchall()

    def grant(self, slot):
        task = Task("9", slot, "operator", ("result.txt",), self.end, 20, f"next-{slot}")
        token = queue.approval_id(task)
        self.sql("INSERT INTO routes VALUES (?, ?)", token, task.author)
        self.sql("INSERT INTO approvals VALUES (?,?,?,?)", token, queue.PROFILE,
                 task.next_id, self.end)
        return task

    def peer(self, req):
        self.seen.append(req.key)
        return queue.Ack(replace(req), "ACCEPTED")

    def issue(self, task=None, key=None):
        coordinator = queue.SQLiteCoordinator(self.home, receiver=self.peer)
        return coordinator.issue(task or self.task, key or self.key, self.body)

    def verify_fence(self, callbacks):
        self.assertIs(self.issue(key=digest("later")), False)
        self.assertEqual(self.seen, callbacks)
        self.assertEqual(self.sql("SELECT request_key FROM outbox"), [(self.key,)])
        self.assertEqual(self.sql("SELECT status FROM receipts"), [])

    def test_receipt_only_after_worker_exit_and_next_slot_available(self):
        # Record what is durable *after* the worker notifies but before it exits.
        # The release event is driven by join, not a race against a sleep.
        gate = threading.Event()
        records, joins, workers = [], [], []
        read = self.sql

        class Observed(threading.Thread):
            def start(worker):
                if any(w.is_alive() for w in workers):
                    raise RuntimeError("no second worker slot")
                workers.append(worker)
                super().start()

            def run(worker):
                super().run()
                if worker is workers[0]:
                    records.append((gate.wait(4), read("SELECT status FROM receipts")))

            def join(worker, timeout=None):
                joins.append(timeout)
                gate.set()
                super().join(timeout)

        other = self.grant(2)
        second = digest("local-b")
        try:
            with patch.object(queue.threading, "Thread", Observed):
                self.assertIs(self.issue(), True)
                self.assertFalse(workers[0].is_alive())
                self.assertIs(self.issue(other, second), True)
        finally:
            gate.set()
            for worker in workers:
                if worker.ident is not None:
                    threading.Thread.join(worker, 5)
        self.assertEqual(records, [(True, [])])
        self.assertEqual(len(joins), 2)
        self.assertTrue(all(0 < t <= 20 for t in joins))
        self.assertEqual(self.seen, [self.key, second])
        self.assertEqual(self.sql("SELECT request_key,status FROM receipts ORDER BY rowid"),
                         [(self.key, "ACCEPTED"), (second, "ACCEPTED")])

    def test_teardown_consumes_wall_budget_without_advancing_monotonic(self):
        now = [float(self.end - 600)]
        clock = SimpleNamespace(time=lambda: now[0], monotonic=lambda: 100.0)
        joins = []

        class Expired(threading.Thread):
            def join(worker, timeout=None):
                joins.append(timeout)
                super().join(timeout)
                now[0] += 20

        with patch.object(queue, "time", clock), patch.object(queue.threading, "Thread", Expired):
            self.assertIs(self.issue(), False)
        self.assertEqual(joins, [20.0])
        self.verify_fence([self.key])

    def test_still_busy_after_bounded_join_is_not_a_receipt(self):
        observed = []

        class Busy(threading.Thread):
            def join(worker, timeout=None):
                super().join(timeout)
                observed.append(timeout)

            def is_alive(worker):
                return True  # fixture: no authoritative evidence of termination

        with patch.object(queue.threading, "Thread", Busy):
            self.assertIs(self.issue(), False)
        self.assertEqual(len(observed), 1)
        self.assertTrue(0 < observed[0] <= 20)
        self.verify_fence([self.key])

    def test_stop_during_worker_teardown_precedes_receipt_commit(self):
        run = self.sql
        class Stop(threading.Thread):
            def join(worker, timeout=None):
                super().join(timeout)
                run("DELETE FROM approvals")
        with patch.object(queue.threading, "Thread", Stop):
            self.assertIs(self.issue(), False)
        self.assertEqual(self.sql("SELECT revoked FROM issue_windows"), [(1,)])
        self.verify_fence([self.key])

    def test_refused_worker_is_never_inline_and_reservation_survives_reopen(self):
        with patch.object(queue.threading.Thread, "start", side_effect=RuntimeError("busy")) as start:
            self.assertIs(self.issue(), False)
        self.assertEqual(start.call_count, 1)
        self.verify_fence([])


class BoundHandoff(unittest.TestCase):
    """Real local Autopilot booking, synthetic personal-bridge message."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd()))) / "state"
        session = Session("s-local", "profile-a", "chat-a", "window-a", "plugin-a",
                          "https://example.invalid", "https://example.invalid/a", "fixture")
        goal = "Check that the offline fixture reports four."
        item = release.command("start", state_root=self.home, project="demo", goal=goal)
        self.assertEqual((item["state"], item["route"]), ("CREATED", "direct"))
        self.tid = tid = item["task_id"]
        self.path = state_location.state_path(self.home)
        now = self.at = time.time_ns() // 1_000_000
        with closing(db_schema.connect(self.path)) as db:
            with task_journal.transaction(db):
                self.owner = task_ownership.claim(db, tid, "test", session.chat_key, "local", now, 60000)
            version = 0
            for state in (State.ANALYZING, State.PLANNING, State.PREPARING):
                facts = dict(approval_required=False) if state == State.PREPARING else {}
                version = task_journal.transition(db, self.owner, version, state, facts, now)
            stage = dict(stage_id="count", goal=goal, dependencies=[], allowed_paths=["value.txt"],
                         expected_results=["a patch"], required_checks=["count"],
                         completion_criteria=["four"], approval_required=False, max_attempts=1)
            plan = digest(dict(version=1, task_id=tid, stages=[stage]))
            binding = dict(task_id=tid, stage_id="count", chat_key=session.chat_key,
                           workspace_key="local", stage_digest=digest(stage), plan_digest=plan)
            with task_journal.transaction(db):
                db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "count", canonical_json(stage)))
                aid = stage_attempts.begin_attempt(db, tid, "count", binding, now)
                task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": aid}, now)
            self.version, self.ref = Supervisor(db, self.owner, version).reserve_prepared(
                digest({"model": session.model, "messages": [{"role":"user", "content":goal}]}),
                Meter(2, 4096, 4096), binding_digest=digest(dict(binding, attempt_id=aid)),
                now_ms=now, available=True)
        request = Request(session, self.ref["request_id"], self.ref["input_digest"])
        accepted = Acceptance(request, tid, "count", aid, "synthetic-send")
        route = {k: getattr(session, k) for k in (
            "profile_id", "chat_key", "window_id", "plugin_id", "session_id", "address")}
        self.target = dict(route, sent_message_id=accepted.sent_message_id)
        self.data = b"fixture reply"
        self.reply = dict(self.ref, **route, reply_to=accepted.sent_message_id,
                          message_id="synthetic-reply", role="assistant", final=True,
                          status="SUCCEEDED", body_digest=sha256(self.data).hexdigest())
        self.canonical = b"autopilot.a041.response.v1\0" + json.dumps(
            self.reply, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        self.reply["signature"] = b"synthetic"

    def correlate(self, *, previous=None, changes=None, at=1):
        return reply_correlation.correlate_response(
            self.ref, self.reply | (changes or {}), target=self.target, body=self.data,
            verify=lambda data, sig: (data, sig) == (self.canonical, b"synthetic"),
            now_ms=at, deadline_ms=10, max_bytes=4096, authorized=True, draft_clear=True,
            cancelled=False, previous_receipt_digest=previous)

    def check_pending(self, state="RUNNING"):
        with closing(db_schema.connect(self.path)) as db:
            runtime = Supervisor(db, self.owner, self.version)
            info = runtime.inspect(now_ms=self.at + 2)
            self.assertEqual((info["reference"], info["state"]), (self.ref, state))
            self.assertFalse(info["acknowledged"])
            self.assertEqual(action_reservations.lookup(db, self.ref["request_id"])["status"], "INTENT")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
            with self.assertRaises(ConflictError):
                runtime.reserve(self.ref["input_digest"], Meter(1, 1, 1), now_ms=self.at + 2)
        report = release.command("report", state_root=self.home, task_id=self.tid)
        self.assertEqual(report["report"]["status"], "UNAVAILABLE")

    def test_matching_response_allows_collection_once_not_execution_credit(self):
        original = self.correlate()
        replay = self.correlate(previous=original.receipt_digest)
        self.assertEqual((original.status, original.next_action), ("SUCCEEDED", "COLLECT"))
        self.assertEqual((replay.replayed, replay.next_action), (True, None))
        self.check_pending()

    def test_other_chat_or_different_parent_is_not_this_attempt(self):
        for field in ("chat_key", "session_id", "reply_to", "window_id", "plugin_id", "profile_id"):
            with self.subTest(field=field), self.assertRaises(reply_correlation.CorrelationConflict):
                self.correlate(changes={field: "different"})
        self.check_pending()

    def test_exact_deadline_requires_reconciliation_no_repeat_after_reopen(self):
        reply = self.correlate(at=10)
        self.assertEqual((reply.status, reply.next_action), ("UNKNOWN", "NEEDS_INPUT"))
        with closing(db_schema.connect(self.path)) as db:
            self.version = Supervisor(db, self.owner, self.version).reconcile(
                None, Meter(1, 0, 0), now_ms=self.at + 1,
                available=False, writers_stopped=False, frozen=False)
        self.check_pending("NEEDS_INPUT")
        with self.assertRaises(release.ReleaseError) as err:
            release.command("resume", state_root=self.home, task_id=self.tid)
        self.assertEqual(err.exception.code, "conflict")


if __name__ == "__main__":
    unittest.main()
