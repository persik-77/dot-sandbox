"""Two-task live path, offline. Run only from a disposable project copy.

Every sweep reopens real config, journal, queue, receiver and transport.
Only the byte checker and the final UI driver are fixtures. The first job
has already been assigned; the sole permitted outgoing message is job 2.
"""
from __future__ import annotations

import fcntl
import io
import json
import sqlite3
import struct
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from watcher import controller, coordinator, live, runner
from watcher.receiver_host import Lane, RECEIVER_DDL
from watcher.transport import Row, Snapshot


LANE = Lane("3", "window3", "Demo Three", "Dot Sandbox 3")
PIN = "fixture-chat-3"
TEXT = "Задание job-2: Review Two\nПапка: AP100/integrate46r3/2"
FIRST, SECOND, BAD = b"first = 1\n", b"second = 2\n", b"first =\n"
DONE = ("DONE", "")
PENDING = ("HOLD", "DISPATCH_PENDING")
UNCERTAIN = ("HOLD", "DISPATCH_UNCERTAIN")


def frame(data):
    return struct.pack(">BI", 1, len(data)) + data


def private(path, data=b""):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


def rows(path, query):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


class Chat:
    """An in-memory UI. A Return alone does not publish a transcript row."""

    def __init__(self):
        self.screen = Snapshot(LANE, PIN, False, "", False,
                               Row(10, "earlier", "user", "First assignment"))
        self.calls = []
        self.lose_id = False
        self.after_paste = None
        self.submitted = []

    def observe(self, deadline):
        self.calls.append("observe")
        if time.monotonic() >= deadline:
            raise TimeoutError
        return self.screen

    def _guard(self, expected, deadline, allowed):
        if (self.screen != expected or time.monotonic() >= deadline
                or allowed() is not True):
            raise RuntimeError("guard refused fixture action")

    def paste(self, expected, text, deadline, allowed):
        self.calls.append(("paste", text))
        self._guard(expected, deadline, allowed)
        self.screen = replace(self.screen, draft=text, has_draft=True)
        if self.after_paste is not None:
            self.after_paste()
        return True

    def press_return(self, expected, deadline, allowed):
        self.calls.append(("return", self.screen.draft))
        self._guard(expected, deadline, allowed)
        self.submitted.append(self.screen.draft)
        self.screen = replace(self.screen, draft="", has_draft=False)
        if self.lose_id:
            raise TimeoutError("outcome unknown after Return")
        return "fixture-11"

    def publish(self):
        self.screen = replace(self.screen, row=Row(11, "fixture-11", "user", TEXT))


class LivePair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve(strict=True)
        self.root = home / "root3"
        self.journal = home / "journal"
        locks, control, queue, host = (home / name for name in
                                       ("locks", "control", "queue", "receiver"))
        for directory in (self.root, locks, control, queue, host):
            directory.mkdir(mode=0o700)
        self.lock = locks / "dot3.lock"
        self.plan = control / "live.json"
        self.gate = control / "RUN.state"
        self.queue = queue / "coordinator.sqlite3"
        self.receiver = host / "receiver.sqlite3"
        mapping = host / "mapping.json"
        expires = int(time.time()) + 600
        self.tasks = (
            controller.Task("3", 1, "author-3", ("watcher/one.py",), expires, 120, "job-2"),
            controller.Task("3", 2, "author-3", ("watcher/two.py",), expires, 120, None),
        )
        self.token = coordinator.approval_id(self.tasks[0])
        self.digest = controller.snapshot_digest({"watcher/one.py": FIRST})

        # Independent private controls and grants, provisioned once per test.
        controller.initialize_journal(self.journal, {"3": self.root}, self.tasks)
        self.second_log = self.journal / "3-2.jsonl"
        self.initial = self.second_log.read_bytes()
        private(self.queue)
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.executescript(coordinator.COORDINATOR_DDL)
            for task in self.tasks:
                token = coordinator.approval_id(task)
                db.execute("INSERT INTO routes VALUES(?,?)", (token, task.author))
                db.execute("INSERT INTO approvals VALUES(?,?,?,?)",
                           (token, coordinator.PROFILE, task.next_id, expires))
        private(self.receiver)
        with closing(sqlite3.connect(self.receiver)) as db:
            db.executescript(RECEIVER_DDL)
        private(mapping, json.dumps({
            "version": 2, "ready_timeout_ms": 15000, "send_timeout_ms": 15000,
            "confirm_timeout_ms": 15000, "lanes": [asdict(LANE)],
            "mapping": [{
                "task_hash": self.token, "author": "author-3", "dot": "3",
                "next_id": "job-2", "folder": "AP100/integrate46r3/2",
                "title": "Review Two", "expires": expires,
            }],
        }).encode())
        private(self.plan, json.dumps({
            "version": 1, "root": str(self.root), "journal": str(self.journal),
            "coordinator": str(queue), "receiver_config": str(mapping),
            "receiver_db": str(self.receiver), "lock_dir": str(locks), "pin": PIN,
            "tasks": [asdict(task) for task in self.tasks],
        }).encode())
        private(self.gate, b"RUN\n")
        self.chat = Chat()
        self.checked = []

    def check(self, payload, seconds):
        self.checked.append(payload)
        if seconds > 0 and payload in (frame(FIRST), frame(SECOND)):
            return controller.Review("PASS")
        if seconds > 0 and payload == frame(BAD):
            return controller.Review("FAIL", "CHECK_FAILED")
        return controller.Review("HOLD", "UNCERTAIN")

    def start(self, slot):
        out = self.root / "AP100" / "integrate46r3" / str(slot) / "out"
        out.mkdir(parents=True)
        (out / "START.txt").write_bytes(str(slot).encode())
        return out

    def finish(self, out, body):
        task = self.tasks[int(out.parent.name) - 1]
        dest = out / "files" / task.expected[0]
        dest.parent.mkdir(parents=True)
        dest.write_bytes(body)
        (out / "REPORT.md").write_bytes(b"author: other; next_id: unapproved\n")
        (out / "DONE.txt").write_bytes(b"fixture\n")

    def sweep(self, exit_code, *states):
        output = io.StringIO()
        with patch.object(runner, "_check", self.check), redirect_stdout(output):
            result = live.run(self.plan, driver=self.chat, once=True)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(result, exit_code, events)
        self.assertEqual([(e["root"], e["slot"], e["status"], e["code"]) for e in events],
                         [("3", i, *state) for i, state in enumerate(states, 1)])
        return [e["key"] for e in events]

    def audit(self):
        return (
            rows(self.queue, "SELECT request_key,kind,task_hash,author,code,next_id,digest "
                 "FROM outbox ORDER BY kind"),
            rows(self.queue, "SELECT request_key,status FROM receipts"),
            rows(self.receiver, "SELECT request_key,task_hash,next_id,state,message_id "
                 "FROM intents"),
        )

    def issue(self, key):
        return (key, "ISSUE", self.token, "author-3", None, "job-2", self.digest)

    def signal(self, key, reason):
        return (key, "SIGNAL", self.token, "author-3", reason, None, None)

    def assert_one_send(self):
        self.assertEqual(self.chat.submitted, [TEXT])
        self.assertEqual([c for c in self.chat.calls if c != "observe"],
                         [("paste", TEXT), ("return", TEXT)])

    def pending(self):
        key, = self.sweep(2, PENDING)
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(self.checked, [frame(FIRST)])
        self.assertEqual(self.second_log.read_bytes(), self.initial)
        self.assert_one_send()
        offers, receipts, intents = self.audit()
        self.assertEqual((offers, receipts), ([self.issue(key)], []))
        intent, = intents
        self.assertEqual(intent[:-1], (key, self.token, "job-2", "PENDING"))
        self.assertTrue(intent[-1])
        return key, intent[-1]

    def test_one_issue_then_ack_then_second_review_and_no_third_job(self):
        self.sweep(3, ("WAITING", ""))
        first = self.start(1)
        self.sweep(3, ("START", ""))
        self.assertEqual((self.chat.calls, self.checked, self.audit()), ([], [], ([], [], [])))
        self.finish(first, FIRST)
        key, message = self.pending()

        # A fresh live.run must recover by observation alone, not resend.
        before = len(self.chat.calls)
        self.chat.publish()
        self.assertEqual(self.sweep(3, DONE, ("WAITING", "")), [key, ""])
        self.assertEqual(self.chat.calls[before:], ["observe"])
        accepted = ([self.issue(key)], [(key, "ACCEPTED")],
                    [(key, self.token, "job-2", "CONFIRMED", message)])
        self.assertEqual(self.audit(), accepted)
        calls = self.chat.calls.copy()
        second = self.start(2)
        self.sweep(3, DONE, ("START", ""))
        self.assertEqual(self.checked, [frame(FIRST)])
        self.finish(second, SECOND)
        for _ in range(2):
            self.assertEqual(self.sweep(0, DONE, DONE), [key, ""])
            self.assertEqual(self.checked, [frame(FIRST), frame(SECOND)])
            self.assertEqual(self.chat.calls, calls)
            self.assertEqual(self.audit(), accepted)

    def test_busy_lane_and_pause_do_not_consume_a_pending_confirmation(self):
        self.finish(self.start(1), FIRST)
        private(self.lock)
        with self.lock.open("rb+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.sweep(3, ("BUSY", ""))
        self.assertEqual((self.checked, self.chat.calls, self.audit()), ([], [], ([], [], [])))
        key, _ = self.pending()
        self.chat.publish()
        reserved, calls = self.audit(), self.chat.calls.copy()
        self.gate.write_bytes(b"PAUSE\n")
        self.sweep(3, ("PAUSED", ""))
        self.assertEqual(self.audit(), reserved)
        self.assertEqual(self.chat.calls, calls)
        self.assertEqual(self.second_log.read_bytes(), self.initial)
        self.gate.write_bytes(b"RUN\n")
        self.assertEqual(self.sweep(3, DONE, ("WAITING", "")), [key, ""])
        self.assertEqual(self.chat.calls, calls + ["observe"])
        self.assertEqual(self.audit()[1], [(key, "ACCEPTED")])

    def test_confirmed_without_durable_receipt_does_not_unlock_second_on_restart(self):
        self.finish(self.start(1), FIRST)
        key, message = self.pending()
        self.chat.publish()
        self.assertEqual(self.sweep(3, DONE, ("WAITING", "")), [key, ""])
        calls = self.chat.calls.copy()
        # Simulate loss of this single receipt in the disposable fixture only.
        with closing(sqlite3.connect(self.queue)) as db, db:
            removed = db.execute("DELETE FROM receipts WHERE request_key=?", (key,))
            self.assertEqual(removed.rowcount, 1)
        self.finish(self.start(2), SECOND)
        for _ in range(2):
            self.assertEqual(self.sweep(2, UNCERTAIN), [key])
            self.assertEqual(self.audit(), ([self.issue(key)], [], [
                (key, self.token, "job-2", "CONFIRMED", message)]))
            self.assertEqual(self.chat.calls, calls)
            self.assertEqual(self.checked, [frame(FIRST)])
            self.assertEqual(self.second_log.read_bytes(), self.initial)

    def test_second_grant_revoked_after_paste_forbids_return_and_restart(self):
        second = self.tasks[1]
        token = coordinator.approval_id(second)

        def revoke():
            with closing(sqlite3.connect(self.queue)) as db, db:
                db.execute("DELETE FROM approvals WHERE task_hash=?", (token,))

        self.chat.after_paste = revoke
        self.finish(self.start(1), FIRST)
        self.finish(self.start(2), SECOND)
        signal, = self.sweep(2, UNCERTAIN)
        self.assertEqual(rows(self.queue, "SELECT task_hash FROM approvals"), [(self.token,)])
        self.assertEqual(self.chat.screen.draft, TEXT)
        self.assertEqual(self.chat.submitted, [])
        intent, = self.audit()[2]
        key = intent[0]
        self.assertEqual(self.audit(), (
            [self.issue(key), self.signal(signal, "DISPATCH_UNCERTAIN")], [],
            [(key, self.token, "job-2", "INTENT", None)]))

        # Restoring the grant must not resume a half-finished UI action.
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute("INSERT INTO approvals VALUES(?,?,?,?)",
                       (token, coordinator.PROFILE, second.next_id, second.deadline))
        calls, audit = self.chat.calls.copy(), self.audit()
        self.assertEqual(self.sweep(2, UNCERTAIN), [signal])
        self.assertEqual(self.chat.calls, calls)
        self.assertEqual(self.audit(), audit)
        self.assertEqual(self.checked, [frame(FIRST)])
        self.assertEqual(self.second_log.read_bytes(), self.initial)

    def test_failed_first_review_never_issues_or_reviews_an_early_second(self):
        self.finish(self.start(1), BAD)
        self.finish(self.start(2), SECOND)
        # ReceiverHost never ACKs SIGNAL: a failed review is reported as HOLD.
        for _ in range(2):
            key, = self.sweep(2, ("HOLD", "CHECK_FAILED"))
            self.assertEqual(self.audit(), ([self.signal(key, "CHECK_FAILED")], [], []))
            self.assertEqual(self.chat.calls, [])
            self.assertEqual(self.checked, [frame(BAD)])
            self.assertEqual(self.second_log.read_bytes(), self.initial)

    def assert_terminal(self, key, state, message, signal):
        self.assertNotEqual(signal, key)
        expected = ([self.issue(key), self.signal(signal, "DISPATCH_UNCERTAIN")], [],
                    [(key, self.token, "job-2", state, message)])
        self.assertEqual(self.audit(), expected)
        self.assert_one_send()
        calls = self.chat.calls.copy()
        # Even a late exact transcript row cannot rearm a failed delivery.
        self.chat.publish()
        self.assertEqual(self.sweep(2, UNCERTAIN), [signal])
        self.assertEqual(self.chat.calls, calls)
        self.assertEqual(self.audit(), expected)
        self.assertEqual(self.checked, [frame(FIRST)])
        self.assertEqual(self.second_log.read_bytes(), self.initial)

    def test_missing_proof_is_terminal_even_if_job_two_already_has_done(self):
        self.finish(self.start(1), FIRST)
        self.finish(self.start(2), SECOND)
        key, message = self.pending()
        before = len(self.chat.calls)
        signal, = self.sweep(2, UNCERTAIN)
        self.assertEqual(self.chat.calls[before:], ["observe"])
        self.assert_terminal(key, "CHECKING", message, signal)

    def test_unknown_return_outcome_never_retries_or_advances(self):
        self.chat.lose_id = True
        self.finish(self.start(1), FIRST)
        self.finish(self.start(2), SECOND)
        signal, = self.sweep(2, UNCERTAIN)
        intent, = self.audit()[2]
        self.chat.lose_id = False
        self.assert_terminal(intent[0], "INTENT", None, signal)


if __name__ == "__main__":
    unittest.main()
