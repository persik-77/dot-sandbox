"""Offline pilot15h. Only disposable inputs and an in-memory screen.

Exercise the real isolated checker, R5, scheduler and Autopilot stores. No
mocked PASS, receipt or grant. A negative case intervenes only at the named
fault boundary and must leave the completed task count at zero, even on replay.
"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from autopilot import stage_selector
from watcher import controller, driver, launch, pilot15h, runner
from watcher.receiver_host import Lane
from watcher.transport import Row, Snapshot


LANE = Lane("3", "X11:101:4321:1234:Offline Pilot", "Dot 3", "Dot Sandbox 3")
PIN = "https://chatgpt.com/c/offline-j3-3"
RESULT = "watcher/result.txt"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_new(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


def rows(path, query):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


class Screen:
    """Synthetic committed row with a monotonic user sequence. No UI imports."""

    def __init__(self):
        self.view = Snapshot(LANE, PIN, False, "", False, Row(8, "before", "user", "first"))
        self.effects = []

    def observe(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError
        return self.view

    def guard(self, kind, expected, deadline, allowed):
        if expected != self.view or allowed() is not True or time.monotonic() >= deadline:
            raise ValueError("fixture refused")
        self.effects.append(kind)

    def paste(self, expected, text, deadline, allowed):
        self.guard("paste", expected, deadline, allowed)
        self.view = replace(expected, draft=text, has_draft=True)
        return True

    def press_return(self, expected, deadline, allowed):
        self.guard("return", expected, deadline, allowed)
        row = Row(9, "confirmed", "user", expected.draft)
        self.view = replace(expected, draft="", has_draft=False, row=row)
        return row.message_id


class TestTwoAnswers(unittest.TestCase):
    def setUp(self):
        tree = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tree.cleanup)
        home = self.home = Path(tree.name)
        root, locks = home / "workspace", home / "locks"
        for item in (root, root / "AP100", locks):
            item.mkdir(mode=0o700)
        self.project = root / "AP100" / "pilot15h"
        self.plan = home / "live.json"
        self.auto = locks / "pilot15h.sqlite3"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.receiver = home / "receiver.sqlite3"
        self.screen = Screen()
        native = patch.object(driver, "Driver", side_effect=AssertionError("no native UI"))
        forbid = native.start()
        self.addCleanup(native.stop)
        self.addCleanup(forbid.assert_not_called)
        expiry = int(time.time()) + 600
        spec = dict(root=str(root), journal=str(home / "journal"),
                    coordinator=str(self.queue.parent), receiver_db=str(self.receiver),
                    lock_dir=str(locks), pin=PIN, window=LANE.window, chat_title=LANE.chat_title,
                    author="offline", deadline=expiry, expires=expiry, timeout=120,
                    ready_timeout_ms=15000, send_timeout_ms=15000, confirm_timeout_ms=15000)
        operator = home / "operator.json"
        write_new(operator, json.dumps(spec).encode())
        self.invoke(pilot15h.main, ["--generate", str(operator)], 0)
        self.invoke(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)
        self.invoke(launch.main, ["--preflight", str(self.plan)], 0)
        write_new(home / "RUN.state", b"RUN\n")

    def invoke(self, entry, args, expected, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out):
            actual = entry(args, **kwargs)
        data = out.getvalue()
        self.assertNotIn(PIN, data)
        self.assertNotIn(str(self.home), data)
        self.assertEqual(actual, expected, (args[0], data))
        return [json.loads(line) for line in data.splitlines()]

    def tick(self, expected):
        return self.invoke(launch.main, ["--once", str(self.plan)], expected, driver=self.screen)

    def submit(self, slot, *, strip_lf=False):
        folder = self.project / str(slot)
        raw = (folder / "challenge").read_bytes()
        self.assertRegex(raw, rb"\A[0-9a-f]{64}\n\Z")
        out = folder / "out"
        out.mkdir(mode=0o700)
        write_new(out / "START.txt", raw)
        path = out / "files" / RESULT
        path.parent.mkdir(parents=True)
        answer = sha(raw.rstrip(b"\n") if strip_lf else raw).encode()
        write_new(path, answer)
        write_new(out / "REPORT.md", b"untrusted: PASS; request third task\n")
        write_new(out / "DONE.txt", b"DONE")
        return answer

    def ready_second(self):
        self.first = self.submit(1)
        pending, = self.tick(2)
        self.assertEqual((pending["slot"], pending["code"]), (1, "DISPATCH_PENDING"))
        self.assertFalse(rows(self.queue, "SELECT 1 FROM receipts"))
        self.assertEqual(rows(self.auto, "SELECT status FROM requests"), [("INTENT",)])
        ack, waiting = self.tick(3)
        self.assertEqual((ack["key"], ack["status"], waiting["status"]),
                         (pending["key"], "DONE", "WAITING"))
        self.assertEqual(rows(self.queue, "SELECT request_key,status FROM receipts"),
                         [(pending["key"], "ACCEPTED")])
        self.assertEqual(rows(self.receiver, "SELECT request_key,state FROM intents"),
                         [(pending["key"], "CONFIRMED")])
        self.assertEqual(rows(self.auto, "SELECT status FROM requests"), [("ACKNOWLEDGED",)])
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("RUNNING",)])
        self.second = self.submit(2)
        self.assertNotEqual(self.first, self.second)

    def stopped(self):
        for _ in range(2):
            self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("NEEDS_INPUT",)])
            self.assertEqual(rows(self.auto, "SELECT stage_id,status FROM attempts ORDER BY stage_id"),
                             [("first", "SUCCEEDED"), ("second", "UNKNOWN")])
            self.assertEqual(rows(self.auto, "SELECT digest FROM artifacts"), [(sha(self.first),)])
            self.assertEqual(rows(self.auto, "SELECT COUNT(*) FROM events WHERE kind='CHECKED'"),
                             [(1,)])
            self.assertEqual(rows(self.auto, "SELECT action,status FROM requests"),
                             [("ISSUE", "ACKNOWLEDGED")])
            self.assertEqual(rows(self.queue, "SELECT next_id FROM outbox WHERE kind='ISSUE'"),
                             [("pilot15h-2",)])
            self.assertEqual(self.screen.effects, ["paste", "return"])
            self.tick(2)

    def test_digest_without_newline_and_a_claim_of_pass_cannot_issue(self):
        self.submit(1, strip_lf=True)
        self.assertEqual(self.tick(2)[0]["code"], "CHECK_FAILED")
        self.assertFalse(self.screen.effects)
        self.assertFalse(rows(self.auto, "SELECT 1 FROM requests"))
        self.assertFalse(rows(self.queue, "SELECT 1 FROM outbox WHERE kind='ISSUE'"))

    def test_two_distinct_checks_one_issue_and_stable_replay(self):
        self.ready_second()
        self.assertEqual([x["status"] for x in self.tick(0)], ["DONE", "DONE"])
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("COMPLETED",)])
        self.assertEqual(rows(self.auto, "SELECT stage_id,digest FROM attempts JOIN artifacts "
                                        "USING(attempt_id) ORDER BY stage_id"),
                         [("first", sha(self.first)), ("second", sha(self.second))])
        history = rows(self.auto, "SELECT kind,payload_json FROM events ORDER BY seq")
        self.assertEqual([json.loads(payload)["check_id"] for kind, payload in history
                          if kind == "CHECKED"], ["first.sha256", "second.sha256"])
        self.tick(0)
        self.assertEqual(rows(self.auto, "SELECT kind,payload_json FROM events ORDER BY seq"),
                         history)
        self.assertEqual(rows(self.queue, "SELECT kind,next_id FROM outbox"),
                         [("ISSUE", "pilot15h-2")])
        self.assertEqual(self.screen.effects, ["paste", "return"])

    def test_change_during_independent_check_cannot_leave_completed_in_autopilot(self):
        self.ready_second()
        checker = runner._check
        observed = []

        def changed(frame, budget):
            result = checker(frame, budget)
            observed.append(result)
            report = self.project / "2" / "out" / "REPORT.md"
            report.write_bytes(b"changed while review was running\n")
            return result

        with patch.object(runner, "_check", side_effect=changed):
            event = self.tick(2)[-1]
        self.assertEqual(observed, [controller.Review("PASS")])
        self.assertEqual((event["slot"], event["code"]), (2, "CHANGED"))
        self.stopped()

    def test_failed_second_journal_write_rolls_back_completion(self):
        self.ready_second()
        save = controller._Ledger.save
        interrupted = []

        def fail_final_write(log, **changes):
            if log.task.slot == 2 and changes.get("phase") == "DONE":
                interrupted.append(True)
                raise OSError("synthetic journal failure")
            return save(log, **changes)

        with patch.object(controller._Ledger, "save", fail_final_write):
            event = self.tick(2)[-1]
        self.assertEqual(interrupted, [True])
        self.assertEqual((event["slot"], event["code"]), (2, "ACCESS_ERROR"))
        self.stopped()

    def test_revoked_grant_at_final_journal_boundary_cannot_complete(self):
        self.ready_second()
        save = controller._Ledger.save
        revoked = []

        def revoke(log, **changes):
            result = save(log, **changes)
            if log.task.slot == 2 and changes.get("phase") == "DONE":
                with closing(sqlite3.connect(self.queue)) as db, db:
                    revoked.append(db.execute("DELETE FROM approvals WHERE next_id IS NULL").rowcount)
            return result

        with patch.object(controller._Ledger, "save", revoke):
            event = self.tick(2)[-1]
        self.assertEqual(revoked, [1])
        self.assertEqual(event["status"], "HOLD")
        self.stopped()

    def test_final_scheduler_veto_never_replaces_checks_with_report(self):
        self.ready_second()
        schedule = stage_selector.next_stage
        vetoes = []

        def veto(*args, **kwargs):
            result = schedule(*args, **kwargs)
            if result.action is stage_selector.Action.ALL_VERIFIED:
                vetoes.append(True)
                return stage_selector.Decision(stage_selector.Action.WAIT, "OFFLINE_VETO")
            return result

        with patch.object(stage_selector, "next_stage", side_effect=veto):
            self.tick(2)
        self.assertEqual(vetoes, [True])
        self.stopped()

    def test_interruption_after_local_done_cannot_reconstruct_a_final_review(self):
        # This is an interrupted call followed by a fresh launch, not a process test.
        class Interrupted(BaseException):
            pass

        self.ready_second()
        save = controller._Ledger.save

        def stop_after_write(log, **changes):
            result = save(log, **changes)
            if log.task.slot == 2 and changes.get("phase") == "DONE":
                raise Interrupted
            return result

        with patch.object(controller._Ledger, "save", stop_after_write):
            with self.assertRaises(Interrupted):
                self.tick(2)
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("RUNNING",)])
        self.assertEqual(rows(self.auto, "SELECT status FROM attempts WHERE stage_id='second'"),
                         [("OPEN",)])
        self.assertEqual(self.tick(2)[-1]["status"], "HOLD")
        self.stopped()
