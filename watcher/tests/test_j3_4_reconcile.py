"""Offline pilot recovery, one bounded worker and two real SQLite files.

Run with unittest from a disposable repository copy. Each step opens a fresh
controller, runner, queue, receiver and fake port; no process restart is claimed.
"""
import hashlib
import json
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from watcher import controller as ctl, coordinator as queue, receiver_host as host, runner


LANE = host.Lane("3", "Synthetic", "Pilot", "Dot Sandbox 3")
MESSAGE = "synthetic-47"
TEXT = "Задание step-2: Step two\nПапка: AP100/pilot15h/2"
RESULT = b"synthetic result\n"
NAME = "watcher/result.txt"


def rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


class PilotRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        root = home / "input"
        self.roots = {"3": root}
        self.journal = home / "journal"
        challenge = b"isolated test challenge\n"
        expires = int(time.time()) + 600
        task = ctl.PilotTask("3", 1, "operator", (NAME,), expires, 60, "step-2",
                             challenge_sha256=hashlib.sha256(challenge).hexdigest())
        self.task = task
        self.token = queue.approval_id(task)
        slot = root / "AP100" / task.project / "1"
        slot.mkdir(parents=True)
        (slot / "challenge").write_bytes(challenge)
        ctl.initialize_journal(self.journal, self.roots, (task,))
        out = slot / "out"
        out.mkdir()
        (out / "START.txt").write_bytes(challenge)
        (out / "files" / "watcher").mkdir(parents=True)
        (out / "files" / NAME).write_bytes(RESULT)
        (out / "REPORT.md").write_bytes(b"synthetic\n")
        (out / "DONE.txt").write_bytes(b"fixture\n")

        self.source = home / "queue" / "coordinator.sqlite3"
        self.sink = home / "receiver" / "receiver.sqlite3"
        for path, ddl in ((self.source, queue.COORDINATOR_DDL), (self.sink, host.RECEIVER_DDL)):
            path.parent.mkdir(mode=0o700)
            path.touch(mode=0o600)
            with closing(sqlite3.connect(path)) as db:
                db.executescript(ddl)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO routes VALUES (?,?)", (self.token, task.author))
            db.execute("INSERT INTO approvals VALUES (?,?,?,?)",
                       (self.token, queue.PROFILE, task.next_id, expires))
        self.config = self.sink.with_name("policy.json")
        self.config.touch(mode=0o600)
        self.config.write_text(json.dumps({
            "version": 2, "ready_timeout_ms": 5000, "send_timeout_ms": 5000,
            "confirm_timeout_ms": 5000, "lanes": [asdict(LANE)],
            "mapping": [{"task_hash": self.token, "author": task.author,
                         "next_id": task.next_id, "dot": "3", "folder": "AP100/pilot15h/2",
                         "title": "Step two", "expires": expires}],
        }), encoding="utf-8")
        self.frames, self.calls = [], []
        self.prove = lambda request: host.Confirmation(request, MESSAGE)

    def state(self):
        return (rows(self.sink, "SELECT state,message_id FROM intents"),
                rows(self.source, "SELECT request_key,status FROM receipts"))

    def step(self):
        def check(payload, seconds):
            self.frames.append(payload)
            exact = payload == struct.pack(">BI", 3, len(RESULT)) + RESULT
            return ctl.Review("PASS") if exact and seconds > 0 else ctl.Review("FAIL")

        def ready(lane):
            self.calls.append(("ready", lane))
            return host.Readiness(**asdict(LANE), input_empty=True, has_draft=False, busy=False)

        def send(lane, text):
            self.calls.append(("send", lane, text))
            return host.Pending(MESSAGE)

        def confirm(request, lane, text, message_id):
            self.calls.append(("confirm", request, lane, text, message_id, self.state()))
            return self.prove(request)

        port = SimpleNamespace(readiness=ready, send=send, confirm=confirm)
        receiver = host.ReceiverHost(self.config, self.sink, port)
        coordinator = queue.SQLiteCoordinator(self.source.parent, receiver=receiver)
        adapter = runner.Runner((self.task,), coordinator)
        control = ctl.Controller(self.roots, (self.task,), self.journal, review=adapter.review,
                                 dispatch=adapter.dispatch, max_workers=1)
        with patch.object(runner, "_check", check):
            event, = control.tick()
        return event

    def pending(self):
        event = self.step()
        self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_PENDING"))
        self.assertEqual(self.state(), ([("PENDING", MESSAGE)], []))
        self.assertEqual(self.calls, [("ready", LANE), ("send", LANE, TEXT)])
        return event.key

    def terminal(self, key, *, state, checked, accepted=False):
        result = self.step()
        if accepted:
            self.assertEqual(result, ctl.Event("3", 1, "DONE", key=key))
        else:
            self.assertEqual((result.status, result.code), ("HOLD", "DISPATCH_UNCERTAIN"))
        self.assertEqual(self.step(), result)
        receipts = [(key, "ACCEPTED")] if accepted else []
        self.assertEqual(self.state(), ([(state, MESSAGE)], receipts))
        self.assertEqual(rows(self.source, "SELECT request_key,kind FROM outbox"), [(key, "ISSUE")])
        self.assertEqual(len(self.frames), 1)
        expected = [("ready", LANE), ("send", LANE, TEXT)]
        if checked:
            request = queue.Request(key, "ISSUE", self.token, self.task.author, None,
                                    self.task.next_id, ctl.snapshot_digest({NAME: RESULT}))
            seen = ([("CHECKING", MESSAGE)], [])
            expected.append(("confirm", request, LANE, TEXT, MESSAGE, seen))
        self.assertEqual(self.calls, expected)

    def test_normal_reopen_uses_only_confirmation_and_one_receipt(self):
        self.terminal(self.pending(), state="CONFIRMED", checked=True, accepted=True)

    def test_single_worker_handoff_between_pilot_ticks(self):
        # The target has notified its caller but OS-thread teardown is not done.
        # Hold that interval open until the caller synchronizes with the sender.
        release = threading.Event()
        workers, refused, expired = [], [], []

        class OneSlot(threading.Thread):
            def start(self):
                if any(worker.is_alive() for worker in workers):
                    refused.append(self)
                    raise RuntimeError("synthetic busy worker slot")
                workers.append(self)
                super().start()

            def run(self):
                super().run()
                if self is workers[0] and not release.wait(5):
                    expired.append(self)

            def join(self, timeout=None):
                release.set()
                super().join(timeout)

        try:
            with patch.object(queue.threading, "Thread", OneSlot):
                self.terminal(self.pending(), state="CONFIRMED", checked=True, accepted=True)
        finally:
            release.set()
            for worker in workers:
                if worker.ident is not None:
                    worker.join(2)
        self.assertEqual((refused, expired, len(workers)), ([], [], 2))
        self.assertFalse(any(worker.is_alive() for worker in workers))

    def test_teardown_at_exact_monotonic_cutoff_cannot_create_receipt(self):
        # Wall time stays valid; only the saved confirmation cutoff expires.
        wall, mono = float(int(time.time())), float(int(time.monotonic()))
        clock = SimpleNamespace(time=lambda: wall, monotonic=lambda: mono)
        waits = []

        class Expiring(threading.Thread):
            def join(self, timeout=None):
                nonlocal mono
                waits.append(timeout)
                super().join(timeout)
                mono += 3

        with patch.object(queue, "time", clock), patch.object(host, "time", clock):
            key = self.pending()
            mono += 2
            with patch.object(queue.threading, "Thread", Expiring):
                self.terminal(key, state="CONFIRMED", checked=True)
        self.assertEqual(len(waits), 1)
        self.assertTrue(0 < waits[0] <= 3)

    def test_no_inline_fallback_or_second_attempt_on_worker_refusal(self):
        key = self.pending()
        with patch.object(queue.threading.Thread, "start",
                          side_effect=RuntimeError("synthetic refusal")) as start:
            self.terminal(key, state="PENDING", checked=False)
        self.assertEqual(start.call_count, 1)

    def test_different_digest_consumes_check_not_another_send(self):
        key = self.pending()
        self.prove = lambda request: host.Confirmation(replace(request, digest="f" * 64), MESSAGE)
        self.terminal(key, state="CHECKING", checked=True)

    def test_interruption_after_checking_is_not_replayed(self):
        def interrupted(request):
            raise OSError("simulated lost proof")

        key = self.pending()
        self.prove = interrupted
        self.terminal(key, state="CHECKING", checked=True)

    def test_reopened_policy_must_match_exact_bytes(self):
        key = self.pending()
        self.config.write_bytes(self.config.read_bytes() + b"\n")
        self.terminal(key, state="PENDING", checked=False)

    def test_wall_deadline_alone_blocks_check_after_reopen(self):
        wall, mono = float(int(time.time())), float(int(time.monotonic()))
        clock = SimpleNamespace(time=lambda: wall, monotonic=lambda: mono)
        with patch.object(queue, "time", clock), patch.object(host, "time", clock):
            key = self.pending()
            wall += 5
            self.terminal(key, state="PENDING", checked=False)

    def test_identical_regrant_does_not_restore_acquired_window(self):
        key = self.pending()
        with closing(sqlite3.connect(self.source)) as db, db:
            grant, = db.execute("SELECT * FROM approvals").fetchall()
            db.execute("DELETE FROM approvals WHERE task_hash=?", (self.token,))
            db.execute("INSERT INTO approvals VALUES (?,?,?,?)", grant)
        self.assertEqual(rows(self.source, "SELECT revoked FROM issue_windows"), [(1,)])
        self.terminal(key, state="PENDING", checked=False)
