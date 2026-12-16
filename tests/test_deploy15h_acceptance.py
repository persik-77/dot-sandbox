"""Independent, offline failure matrix for pilot15h. Only the UI is synthetic.

Exercise the ordinary generator, provisioner, --once, Autopilot journal, R5,
checker and transport on fresh disposable inputs. A restart is a fresh launch
and driver on the same files except where separate processes are explicit.
No test boots a host, opens the UI or claims live delivery.

Fence                     Fault                              Required evidence
Before ISSUE              stale jobs, unarmed gate, busy     no UI or booking
After INTENT              draft, drift, interrupted action   no retry or receipt
After Return              lost ID, PAUSE                     no implicit ACK
PENDING on restart        paused, stale/wrong row, expiry    one read at most
After ACCEPTED            lost receipt or altered intent     no second review
After both verifications  repeated restart                   no third job
"""
from __future__ import annotations

import fcntl
import io
import json
import multiprocessing
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from watcher import driver, launch, pilot15h
from watcher.receiver_host import Lane
from watcher.transport import Row, Snapshot


PIN = "https://chatgpt.com/c/00000000-0000-4000-8000-000000000033"
LANE = Lane("3", "X11:101:123456:4321:Dot - Google Chrome", "Dot 3", "Dot Sandbox 3")
NEXT = "pilot15h-2"
TEXT = ("Задание pilot15h-2: Выполни TASK.md через Dot Sandbox 3\n"
        "Папка: AP100/pilot15h/2")
ROW = Row(42, "00000000-0000-4000-8000-000000000042", "user", TEXT)
OLD = Row(41, "00000000-0000-4000-8000-000000000041", "user", "Earlier task")
RUN = b"RUN\n"
PAUSE = b"PAUSE\n"


def private(path: Path, data: bytes) -> None:
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


def rows(path: Path, query: str):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


class Screen:
    """Shared synthetic observations and effects, no transport state or ticket."""

    def __init__(self):
        self.view = Snapshot(LANE, PIN, False, "", False, OLD)
        self.calls = []
        self.submissions = []
        self.after_paste = self.after_return = self.before_return = None
        self.observing = None


class Fixture:
    def __init__(self, screen):
        self.screen = screen

    def observe(self, deadline):
        s = self.screen
        s.calls.append("observe")
        if time.monotonic() >= deadline:
            raise TimeoutError
        if s.observing:
            s.observing()
        return s.view

    def guard(self, expected, deadline, allowed):
        if (self.screen.view != expected or time.monotonic() >= deadline
                or allowed() is not True):
            raise RuntimeError("fixture refused")

    def paste(self, expected, text, deadline, allowed):
        s = self.screen
        s.calls.append(("paste", text))
        self.guard(expected, deadline, allowed)
        s.view = replace(expected, draft=text, has_draft=True)
        if s.after_paste:
            s.after_paste()
        return True

    def press_return(self, expected, deadline, allowed):
        s = self.screen
        s.calls.append(("return", expected.draft))
        if s.before_return:
            s.before_return()
        self.guard(expected, deadline, allowed)
        s.submissions.append(expected.draft)
        s.view = replace(expected, draft="", has_draft=False)
        if s.after_return:
            s.after_return()
        return ROW.message_id


class PilotDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="accept-", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name).resolve(strict=True)
        self.root, control, receiver, locks = (home / n for n in
                                              ("workspace", "control", "receiver", "locks"))
        for directory in (self.root, self.root / "AP100", control, receiver, locks):
            directory.mkdir(mode=0o700)
        self.project = self.root / "AP100" / "pilot15h"
        self.plan = control / "live.json"
        self.gate = control / "RUN.state"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.host = receiver / "receiver.sqlite3"
        self.ap = locks / "pilot15h.sqlite3"
        self.log1, self.log2 = (home / "journal" / f"3-{i}.jsonl" for i in (1, 2))
        operator = control / "operator.json"
        end = int(time.time()) + 600
        private(operator, json.dumps({
            "root": str(self.root), "journal": str(self.log1.parent),
            "coordinator": str(self.queue.parent), "receiver_db": str(self.host),
            "lock_dir": str(locks), "pin": PIN, "window": LANE.window,
            "chat_title": LANE.chat_title, "author": "offline-owner",
            "deadline": end, "expires": end, "timeout": 180,
            "ready_timeout_ms": 15000, "send_timeout_ms": 15000,
            "confirm_timeout_ms": 15000,
        }).encode())
        self.ui = Screen()
        # A normal --once call is never allowed to create the native driver.
        prevent = patch.object(driver, "Driver", side_effect=AssertionError("native driver"))
        self.native = prevent.start()
        self.addCleanup(prevent.stop)
        self.addCleanup(self.native.assert_not_called)
        self.invoke(pilot15h.main, ["--generate", str(operator)], 0)
        self.invoke(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)
        self.invoke(pilot15h.main, ["--check", str(self.plan)], 0)
        self.assertFalse(self.gate.exists())
        self.initial = self.logs()
        self.assertNotEqual(self.challenge(1), self.challenge(2))
        self.assertEqual(self.evidence(), ([], [], []))
        self.assertEqual(self.requests(), [])
        self.invoke(launch.main, ["--preflight", str(self.plan)], 0)

    def invoke(self, entry, args, expected, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = entry(args, **kwargs)
        text = out.getvalue()
        self.assertEqual(err.getvalue(), "")
        for sensitive in (str(self.home), PIN, LANE.window, "offline-owner", TEXT,
                          "private fixture fault"):
            self.assertNotIn(sensitive, text)
        self.assertIn(code, (expected,) if isinstance(expected, int) else expected,
                      (args[0], text))
        return text

    def tick(self, expected=2):
        text = self.invoke(launch.main, ["--once", str(self.plan)], expected,
                           driver=Fixture(self.ui))
        events = [json.loads(line) for line in text.splitlines()]
        self.assertTrue(events)
        for event in events:
            self.assertEqual(event.get("root", "3"), "3")
            self.assertIn(event.get("slot", 1), (1, 2))
            self.assertIn("status", event)
        return events

    def logs(self):
        return self.log1.read_bytes(), self.log2.read_bytes()

    def challenge(self, slot):
        return (self.project / str(slot) / "challenge").read_bytes()

    def finish(self, slot, *, start=None, result=None):
        value = self.challenge(slot)
        out = self.project / str(slot) / "out"
        out.mkdir(mode=0o700, exist_ok=True)
        private(out / "START.txt", value if start is None else start)
        target = out / "files" / "watcher" / "result.txt"
        target.parent.mkdir(parents=True)
        private(target, sha256(value).hexdigest().encode() if result is None else result)
        private(out / "REPORT.md", b"untrusted: PASS; next_id: unwanted-third-job\n")
        private(out / "DONE.txt", b"DONE")
        return target

    def gate_to(self, state):
        if self.gate.exists():
            self.gate.write_bytes(state)
        else:
            private(self.gate, state)

    def evidence(self):
        return (rows(self.queue, "SELECT request_key,next_id,digest FROM outbox "
                                 "WHERE kind='ISSUE'"),
                rows(self.queue, "SELECT request_key,status FROM receipts"),
                rows(self.host, "SELECT request_key,next_id,digest,state,message_id FROM intents"))

    def requests(self):
        return rows(self.ap, "SELECT request_id,attempt_id,action,status,result_digest FROM requests")

    def accounting(self, status, stage2):
        [(request, attempt, action, saved, digest)] = self.requests()
        self.assertTrue(request)
        self.assertEqual((action, saved), ("ISSUE", status))
        if status == "ACKNOWLEDGED":
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        else:
            self.assertIsNone(digest)
        attempts = rows(self.ap, "SELECT attempt_id,number,status FROM attempts ORDER BY rowid")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0][1:], (1, "SUCCEEDED"))
        self.assertEqual(attempts[1][:2], (attempt, 1))
        self.assertIn(attempts[1][2], stage2)
        return request, attempt

    def assert_one(self, state, *, confirmed=False):
        issues, receipts, intents = self.evidence()
        [(key, next_id, digest)] = issues
        self.assertEqual(next_id, NEXT)
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(receipts, [(key, "ACCEPTED")] if confirmed else [])
        [intent] = intents
        self.assertEqual(intent[:4], (key, NEXT, digest, state))
        if state == "INTENT":
            self.assertIsNone(intent[4])
        else:
            self.assertRegex(intent[4], r"^x11v2\.41\.[0-9a-f]{64}$")
        return key

    def assert_idle(self):
        self.assertEqual((self.ui.calls, self.ui.submissions), ([], []))
        self.assertEqual(self.evidence(), ([], [], []))
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.logs(), self.initial)

    def issue(self):
        self.gate_to(RUN)
        self.finish(1)
        events = self.tick()
        self.assertEqual([(e["status"], e.get("code")) for e in events],
                         [("HOLD", "DISPATCH_PENDING")], events)
        key = self.assert_one("PENDING")
        self.assertEqual(events[0]["key"], key)
        self.assertEqual(self.log2.read_bytes(), self.initial[1])
        self.assertEqual(self.ui.submissions, [TEXT])
        self.assertEqual([x for x in self.ui.calls if x != "observe"],
                         [("paste", TEXT), ("return", TEXT)])
        return self.accounting("INTENT", {"OPEN"})

    def assert_frozen(self, state):
        # Even with a valid-looking late row, clear composer and RUN restored,
        # a new launcher may not consume the untrusted proof or book again.
        self.ui.view = Snapshot(LANE, PIN, False, "", False, ROW)
        self.ui.after_return = self.ui.after_paste = self.ui.before_return = None
        self.ui.observing = None
        self.gate_to(RUN)
        seen = list(self.ui.calls), list(self.ui.submissions)
        saved = self.evidence(), self.requests()
        for _ in range(2):
            events = self.tick()
            self.assertNotIn("DONE", [e["status"] for e in events])
            self.assert_one(state)
            self.assertEqual((self.ui.calls, self.ui.submissions), seen)
            self.assertEqual((self.evidence(), self.requests()), saved)
            self.assertEqual(self.log2.read_bytes(), self.initial[1])
            self.accounting("INTENT", {"UNKNOWN", "OPEN"})

    def accepted(self):
        booking = self.issue()
        self.ui.view = replace(self.ui.view, row=ROW)
        calls = self.ui.calls.copy()
        events = self.tick(3)
        self.assertEqual([e["status"] for e in events], ["DONE", "WAITING"])
        self.assertEqual(self.ui.calls, calls + ["observe"])
        self.assert_one("CONFIRMED", confirmed=True)
        self.assertEqual(self.accounting("ACKNOWLEDGED", {"OPEN"}), booking)

    def test_no_operator_mode_or_armed_preflight_by_accident(self):
        self.invoke(launch.main, ["--once", str(self.plan)], 2)
        self.invoke(launch.main, [str(self.plan)], 2)
        self.gate_to(RUN)
        self.invoke(launch.main, ["--preflight", str(self.plan)], 2)
        self.assert_idle()

    def test_gate_requires_exact_run_and_paused_restart_cannot_consume_first(self):
        self.finish(1)
        for state in (None, PAUSE, b"RUN", b"RUN\n\n", b"run\n", PAUSE):
            with self.subTest(state=state):
                if state is not None:
                    self.gate_to(state)
                self.tick((2, 3))
                self.assert_idle()
        self.gate_to(RUN)
        self.tick()
        self.assert_one("PENDING")

    def test_busy_lock_does_not_spend_approval(self):
        self.gate_to(RUN)
        self.finish(1)
        lock = self.ap.parent / "dot3.lock"
        if not lock.exists():
            private(lock, b"")
        with lock.open("rb+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.tick(3)[0]["status"], "BUSY")
            self.assert_idle()
        self.tick()
        self.assert_one("PENDING")

    def test_pause_pending_restart_confirm_then_stop_forever(self):
        booking = self.issue()
        self.ui.view = replace(self.ui.view, row=ROW)
        before = self.evidence(), self.logs(), self.requests(), self.ui.calls.copy()
        self.gate_to(PAUSE)
        for _ in range(2):
            self.assertEqual(self.tick(3)[0]["status"], "PAUSED")
            self.assertEqual((self.evidence(), self.logs(), self.requests(), self.ui.calls), before)
        self.gate_to(RUN)
        events = self.tick(3)
        self.assertEqual([e["status"] for e in events], ["DONE", "WAITING"])
        self.assertEqual(self.accounting("ACKNOWLEDGED", {"OPEN"}), booking)
        self.assertEqual(self.ui.calls, before[-1] + ["observe"])
        self.assert_one("CONFIRMED", confirmed=True)
        self.finish(2)
        for _ in range(3):
            self.assertEqual([e["status"] for e in self.tick(0)], ["DONE", "DONE"])
            self.assertEqual(self.accounting("ACKNOWLEDGED", {"SUCCEEDED"}), booking)
            self.assert_one("CONFIRMED", confirmed=True)
            self.assertEqual(self.ui.calls, before[-1] + ["observe"])
            self.assertEqual(self.ui.submissions, [TEXT])

    def test_two_processes_pending_then_confirm_without_resending(self):
        # Both launchers are separate short-lived Linux children of the
        # fixture owner. The first is joined before the second exists.
        # The second inherits no transport, driver or receipt from the first.
        def recover():
            self.assertEqual(self.ui.calls, [])
            self.assert_one("PENDING")
            booking = self.accounting("INTENT", {"OPEN"})
            self.ui.view = replace(self.ui.view, row=ROW)
            self.assertEqual([e["status"] for e in self.tick(3)], ["DONE", "WAITING"])
            self.assertEqual(self.ui.calls, ["observe"])
            self.assertEqual(self.ui.submissions, [])
            self.assert_one("CONFIRMED", confirmed=True)
            self.assertEqual(self.accounting("ACKNOWLEDGED", {"OPEN"}), booking)
            self.native.assert_not_called()

        context = multiprocessing.get_context("fork")
        for operation in (self.issue, recover):
            child = context.Process(target=operation)
            try:
                child.start()
            except (PermissionError, BlockingIOError) as error:
                self.skipTest(f"NOT_RUN: cannot start isolated fixture child: {error}")
            try:
                child.join(25)
                if child.is_alive():
                    child.terminate()
                    child.join(5)
                    self.fail("fixture child exceeded its deadline")
                self.assertEqual(child.exitcode, 0, operation.__name__)
            finally:
                if child.is_alive():
                    child.kill()
                    child.join()
                child.close()
        self.assert_one("CONFIRMED", confirmed=True)
        self.accounting("ACKNOWLEDGED", {"OPEN"})

    def test_output_from_other_challenge_cannot_arm_first(self):
        self.gate_to(RUN)
        self.finish(1, start=self.challenge(2))
        for _ in range(2):
            self.tick()
            self.assertEqual((self.ui.calls, self.requests()), ([], []))
            self.assertEqual(self.evidence(), ([], [], []))
            self.assertEqual(self.log2.read_bytes(), self.initial[1])

    def test_old_result_and_claim_of_pass_are_not_verification(self):
        self.gate_to(RUN)
        self.finish(1, result=sha256(self.challenge(2)).hexdigest().encode())
        for _ in range(2):
            self.tick()
            self.assertEqual((self.ui.calls, self.requests()), ([], []))
            self.assertEqual(self.evidence(), ([], [], []))

    def test_even_correct_but_premature_second_output_blocks_dispatch(self):
        self.gate_to(RUN)
        self.finish(1)
        self.finish(2)
        for _ in range(2):
            self.tick()
            self.assertEqual((self.ui.calls, self.requests()), ([], []))
            self.assertEqual(self.evidence(), ([], [], []))
            self.assertEqual(self.log2.read_bytes(), self.initial[1])

    def test_existing_draft_is_never_overwritten_or_retried(self):
        self.gate_to(RUN)
        self.finish(1)
        self.ui.view = replace(self.ui.view, draft="keep", has_draft=True)
        self.tick()
        self.assertEqual(self.ui.view.draft, "keep")
        self.assertEqual(self.ui.calls, ["observe"])
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def test_changed_pin_between_readiness_and_typing(self):
        def drift():
            if len(self.ui.calls) == 2:
                self.ui.view = replace(self.ui.view, pin=PIN + "-other")
        self.ui.observing = drift
        self.gate_to(RUN)
        self.finish(1)
        self.tick()
        self.assertEqual(self.ui.calls, ["observe", "observe"])
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def test_pause_after_paste_prevents_return_even_after_restart(self):
        self.ui.after_paste = lambda: self.gate_to(PAUSE)
        self.gate_to(RUN)
        self.finish(1)
        self.tick((2, 3))
        self.assertEqual(self.ui.view.draft, TEXT)
        self.assertEqual(self.ui.submissions, [])
        self.assertNotIn(("return", TEXT), self.ui.calls)
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def test_pause_at_action_guard_prevents_submission(self):
        self.ui.before_return = lambda: self.gate_to(PAUSE)
        self.gate_to(RUN)
        self.finish(1)
        self.tick((2, 3))
        self.assertIn(("return", TEXT), self.ui.calls)
        self.assertEqual(self.ui.submissions, [])
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def test_pause_immediately_after_return_cannot_promote_to_ack(self):
        self.ui.after_return = lambda: self.gate_to(PAUSE)
        self.gate_to(RUN)
        self.finish(1)
        self.tick((2, 3))
        self.assertEqual(self.ui.submissions, [TEXT])
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def test_return_timeout_after_effect_cannot_be_retried(self):
        def lost_id():
            self.ui.view = replace(self.ui.view, row=ROW)
            raise TimeoutError("private fixture fault")
        self.ui.after_return = lost_id
        self.gate_to(RUN)
        self.finish(1)
        self.tick()
        self.assertEqual(self.ui.submissions, [TEXT])
        self.assert_one("INTENT")
        self.assert_frozen("INTENT")

    def reject_proof(self, row):
        self.issue()
        self.ui.view = replace(self.ui.view, row=row)
        calls = self.ui.calls.copy()
        self.tick()
        self.assertEqual(self.ui.calls, calls + ["observe"])
        self.assert_one("CHECKING")
        self.assert_frozen("CHECKING")

    def test_missing_transcript_row(self):
        self.reject_proof(None)

    def test_same_text_and_id_but_no_sequence_advance(self):
        self.reject_proof(replace(ROW, seq=OLD.seq))

    def test_right_text_wrong_message(self):
        self.reject_proof(replace(ROW, message_id="different"))

    def test_right_message_wrong_text(self):
        self.reject_proof(replace(ROW, text=TEXT + "\n"))

    def test_assistant_echo_is_not_user_evidence(self):
        self.reject_proof(replace(ROW, role="assistant"))

    def test_restart_with_expired_confirmation_never_extends_budget(self):
        self.issue()
        calls = self.ui.calls.copy()
        self.ui.view = replace(self.ui.view, row=ROW)
        with closing(sqlite3.connect(self.host)) as db, db:
            changed = db.execute("UPDATE intents SET opened=1,started=1,confirm_by=2,"
                                 "confirm_cutoff=2 WHERE state='PENDING'")
            self.assertEqual(changed.rowcount, 1)
        self.tick()
        self.assertEqual(self.ui.calls, calls)
        self.assert_frozen("PENDING")

    def test_approval_removed_after_paste_cannot_be_restored_into_a_retry(self):
        def revoke():
            with closing(sqlite3.connect(self.queue)) as db, db:
                db.execute("DELETE FROM approvals WHERE next_id IS NULL")
        [grant] = rows(self.queue, "SELECT * FROM approvals WHERE next_id IS NULL")
        self.gate_to(RUN)
        self.finish(1)
        self.ui.after_paste = revoke
        self.tick((2, 3))
        self.assertEqual(self.ui.view.draft, TEXT)
        self.assertEqual(self.ui.submissions, [])
        self.assertEqual(rows(self.queue, "SELECT * FROM approvals WHERE next_id IS NULL"), [])
        self.assert_one("INTENT")
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute("INSERT INTO approvals VALUES(?,?,?,?)", grant)
        self.assert_frozen("INTENT")

    def test_first_submission_changed_while_pending_cannot_be_confirmed(self):
        self.issue()
        calls = self.ui.calls.copy()
        self.ui.view = replace(self.ui.view, row=ROW)
        report = self.project / "1" / "out" / "REPORT.md"
        report.write_bytes(b"replaced after verification\n")
        self.tick()
        self.assertEqual(self.ui.calls, calls)
        self.assert_frozen("PENDING")

    def test_r5_receipt_alone_is_not_an_autopilot_booking(self):
        self.accepted()
        calls = self.ui.calls.copy()
        with closing(sqlite3.connect(self.ap)) as db, db:
            self.assertEqual(db.execute("DELETE FROM requests").rowcount, 1)
        self.finish(2)
        for _ in range(2):
            self.tick()
            self.assert_one("CONFIRMED", confirmed=True)
            self.assertEqual(self.requests(), [])
            self.assertEqual(self.log2.read_bytes(), self.initial[1])
            self.assertEqual(self.ui.calls, calls)
            self.assertEqual(self.ui.submissions, [TEXT])

    def test_restart_after_confirming_but_losing_receipt_cannot_unlock_second(self):
        self.accepted()
        calls = self.ui.calls.copy()
        with closing(sqlite3.connect(self.queue)) as db, db:
            self.assertEqual(db.execute("DELETE FROM receipts").rowcount, 1)
        self.finish(2)
        for _ in range(2):
            self.tick()
            self.assert_one("CONFIRMED")
            self.assertEqual(self.log2.read_bytes(), self.initial[1])
            self.assertEqual(self.ui.calls, calls)

    def test_restart_with_accepted_receipt_but_wrong_host_binding(self):
        self.accepted()
        calls = self.ui.calls.copy()
        with closing(sqlite3.connect(self.host)) as db, db:
            changed = db.execute("UPDATE intents SET binding=? WHERE state='CONFIRMED'",
                                 ("0" * 64,))
            self.assertEqual(changed.rowcount, 1)
        self.finish(2)
        for _ in range(2):
            self.tick()
            self.assertEqual(self.log2.read_bytes(), self.initial[1])
            self.assertEqual(self.ui.calls, calls)
            self.assertEqual(self.ui.submissions, [TEXT])


if __name__ == "__main__":
    unittest.main()
