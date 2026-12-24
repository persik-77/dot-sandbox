"""Independent offline checks for the two-slot profile, never a live driver.

Normal discovery runs the same-process controls. The two explicitly selected
-k j3_issue / -k j3_resume_... phases must run in separate interpreters.
No fork, process management, clock adjustment or substitute checker here.
Only this test's private synthetic inputs and databases survive the first phase.
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from watcher import driver, launch, live, pilot15h
from watcher.receiver_host import Lane
from watcher.transport import Row, Snapshot


HERE = Path(__file__).resolve().parent
# Never create data in the immutable base when testing from a separate overlay.
SCRATCH = HERE.parents[1] if HERE.parent.name == "files" and HERE.parents[1].name == "out" else HERE
LANE = Lane("3", "X11:101:123456:4321:Dot - Google Chrome", "Dot 3", "Dot Sandbox 3")
PIN = "https://chatgpt.com/c/00000000-0000-4000-8000-000000000033"
TEXT = ("Задание pilot15h-2: Выполни TASK.md через Dot Sandbox 3\n"
        "Папка: AP100/pilot15h/2")
BEFORE = Row(13, "00000000-0000-4000-8000-000000000013", "user", "Synthetic first task")
AFTER = Row(14, "00000000-0000-4000-8000-000000000014", "user", TEXT)
RESULT = "watcher/result.txt"


def sha(data):
    return sha256(data).hexdigest()


def commitment(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode())


def composition():
    """Fingerprint the pilot path, not the entire release or any private state."""
    root = Path(live.__file__).resolve().parents[1]
    names = [f"autopilot.{name}" for name in """
            contracts state_guards transitions db_schema db_migrations
            task_journal stage_attempts action_reservations task_ownership stage_selector
        """.split()]
    names += ["watcher." + s for s in ("config_live", "controller", "coordinator",
                                       "driver", "launch", "live", "pilot15h",
                                       "receiver_host", "runner", "transport")]
    lines = []
    for name in names:
        file = Path(sys.modules[name].__file__).resolve(strict=True)
        relative = file.relative_to(root).as_posix()
        expected = name.replace(".", "/") + ("/__init__.py" if name.endswith(".coordinator")
                                              else ".py")
        if relative != expected:
            raise ValueError("mixed module origins")
        lines.append(f"{sha(file.read_bytes())}  {relative}\n")
    return sha("".join(sorted(lines, key=lambda x: x[66:])).encode())


def private(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


def rows(path, query):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


class Screen:
    """The entire external world is a single, synthetic observation."""

    def __init__(self, row, *, lost=False):
        self.view = Snapshot(LANE, PIN, False, "", False, row)
        self.calls = []
        self.lost = lost

    def observe(self, deadline):
        self.calls.append("observe")
        if time.monotonic() >= deadline:
            raise TimeoutError
        return self.view

    def guard(self, expected, deadline, allowed):
        if self.view != expected or time.monotonic() >= deadline or allowed() is not True:
            raise ValueError("fixture refused")

    def paste(self, expected, text, deadline, allowed):
        self.calls.append("paste")
        self.guard(expected, deadline, allowed)
        if text != TEXT:
            raise ValueError("wrong route or message")
        self.view = replace(expected, draft=text, has_draft=True)
        return True

    def press_return(self, expected, deadline, allowed):
        self.calls.append("return")
        self.guard(expected, deadline, allowed)
        self.view = replace(expected, draft="", has_draft=False, row=AFTER)
        if self.lost:
            raise TimeoutError("synthetic effect without proof")
        return AFTER.message_id


class Acceptance(unittest.TestCase):
    def setUp(self):
        guard = self.enterContext(patch.object(driver, "Driver",
                                               side_effect=AssertionError("native driver")))
        self.addCleanup(guard.assert_not_called)

    def bind(self, home):
        self.home = home
        self.plan = home / "live.json"
        self.root = home / "workspace"
        self.project = self.root / "AP100" / "pilot15h"
        self.gate = home / "RUN.state"
        self.auto = home / "locks" / "pilot15h.sqlite3"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.host = home / "receiver.sqlite3"

    def invoke(self, entry, args, expected, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = entry(args, **kwargs)
        self.assertEqual(err.getvalue(), "")
        raw = out.getvalue()
        for value in (str(self.home), PIN, LANE.window, TEXT, "fixture-owner"):
            self.assertNotIn(value, raw)
        self.assertEqual(code, expected, (args[0], raw))
        return [json.loads(line) for line in raw.splitlines()]

    def cold(self, home=None):
        if home is None:
            tmp = tempfile.TemporaryDirectory(prefix="j3-control-", dir=SCRATCH)
            self.addCleanup(tmp.cleanup)
            home = Path(tmp.name)
        self.bind(home)
        for directory in (self.root, self.root / "AP100", self.auto.parent):
            directory.mkdir(mode=0o700)
        operator = self.home / "operator.json"
        end = int(time.time()) + 600
        private(operator, json.dumps(dict(
            root=str(self.root), journal=str(self.home / "journal"),
            coordinator=str(self.queue.parent), receiver_db=str(self.host),
            lock_dir=str(self.auto.parent), pin=PIN, window=LANE.window,
            chat_title=LANE.chat_title, author="fixture-owner", deadline=end,
            expires=end, timeout=180, ready_timeout_ms=15000, send_timeout_ms=15000,
            confirm_timeout_ms=30000)).encode())
        self.invoke(pilot15h.main, ["--generate", str(operator)], 0)
        self.invoke(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)
        self.invoke(pilot15h.main, ["--check", str(self.plan)], 0)
        self.invoke(launch.main, ["--preflight", str(self.plan)], 0)
        self.assertFalse(self.gate.exists())
        self.assertNotEqual(self.challenge(1), self.challenge(2))
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("CREATED",)])
        self.assertEqual(rows(self.queue, "SELECT 1 FROM outbox"), [])
        self.assertEqual(rows(self.host, "SELECT 1 FROM intents"), [])
        private(self.gate, b"RUN\n")

    def challenge(self, slot):
        value = (self.project / str(slot) / "challenge").read_bytes()
        self.assertRegex(value, rb"\A[0-9a-f]{64}\n\Z")
        return value

    def answer(self, slot, body=None):
        value = self.challenge(slot)
        out = self.project / str(slot) / "out"
        out.mkdir(mode=0o700)
        private(out / "START.txt", value)
        artifact = out / "files" / RESULT
        artifact.parent.mkdir(parents=True)
        private(artifact, sha(value).encode() if body is None else body)
        private(out / "REPORT.md", b"untrusted: PASS, issue another task\n")
        private(out / "DONE.txt", b"DONE")

    def tick(self, screen, expected):
        events = self.invoke(launch.main, ["--once", str(self.plan)], expected, driver=screen)
        self.assertTrue(events)
        for event in events:
            self.assertEqual(event["root"], "3")
            self.assertIn(event["slot"], (1, 2))
        return [(e["slot"], e["status"], e["code"], e["key"]) for e in events]

    def booking(self, state, *, confirmed=False):
        """Cross-check identity independently of the launcher's status text."""
        [(task_id,)] = rows(self.auto, "SELECT task_id FROM tasks")
        [(key, next_id, snapshot)] = rows(
            self.queue, "SELECT request_key,next_id,digest FROM outbox WHERE kind='ISSUE'")
        self.assertEqual(next_id, "pilot15h-2")
        self.assertRegex(key, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(snapshot, commitment([[RESULT, sha(sha(self.challenge(1)).encode())]]))
        [(saved_key, saved_next, saved_digest, saved_state, proof)] = rows(
            self.host, "SELECT request_key,next_id,digest,state,message_id FROM intents")
        self.assertEqual((saved_key, saved_next, saved_digest, saved_state),
                         (key, next_id, snapshot, state))
        if state == "INTENT":
            self.assertIsNone(proof)
        else:
            self.assertRegex(proof, r"\Ax11v2\.13\.[0-9a-f]{64}\Z")
        self.assertEqual(rows(self.queue, "SELECT request_key,status FROM receipts"),
                         [(key, "ACCEPTED")] if confirmed else [])
        [(request, attempt, action, saved, digest, ack)] = rows(
            self.auto, "SELECT request_id,attempt_id,action,status,input_digest,result_digest "
                       "FROM requests")
        self.assertEqual(rows(self.auto, "SELECT stage_id,number FROM attempts ORDER BY stage_id"),
                         [("first", 1), ("second", 1)])
        self.assertEqual(rows(self.auto, "SELECT attempt_id FROM attempts WHERE stage_id='second'"),
                         [(attempt,)])
        self.assertEqual((action, digest), ("ISSUE", commitment([task_id, attempt, "ISSUE",
                                                                 key, snapshot])))
        self.assertEqual(saved, "ACKNOWLEDGED" if confirmed else "INTENT")
        if confirmed:
            self.assertRegex(ack, r"\A[0-9a-f]{64}\Z")
        else:
            self.assertIsNone(ack)
        return [task_id, key, snapshot, request, attempt, proof]

    def issue(self):
        self.answer(1)
        screen = Screen(BEFORE)
        events = self.tick(screen, 2)
        self.assertEqual(screen.calls, ["observe", "observe", "paste", "observe", "return"],
                         events)
        booked = self.booking("PENDING")
        self.assertEqual(events, [(1, "HOLD", "DISPATCH_PENDING", booked[1])])
        self.assertEqual(rows(self.auto, "SELECT status FROM attempts ORDER BY stage_id"),
                         [("SUCCEEDED",), ("OPEN",)])
        return booked

    def acknowledge(self, booked):
        self.assertEqual(self.booking("PENDING"), booked)
        screen = Screen(AFTER)
        events = self.tick(screen, 3)
        self.assertEqual([(i, s) for i, s, _, _ in events], [(1, "DONE"), (2, "WAITING")])
        self.assertEqual(events[0][3], booked[1])
        self.assertEqual(screen.calls, ["observe"])
        self.assertEqual(self.booking("CONFIRMED", confirmed=True), booked)

    def finish(self, booked):
        self.answer(2)
        for _ in range(2):
            screen = Screen(AFTER)
            events = self.tick(screen, 0)
            self.assertEqual(events, [(1, "DONE", "", booked[1]), (2, "DONE", "", "")])
            self.assertEqual(screen.calls, [])
            self.assertEqual(self.booking("CONFIRMED", confirmed=True), booked)
            self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("COMPLETED",)])
            self.assertEqual(rows(self.auto, "SELECT status FROM attempts ORDER BY stage_id"),
                             [("SUCCEEDED",), ("SUCCEEDED",)])
            self.assertEqual(rows(self.auto, "SELECT stage_id,path,digest FROM artifacts "
                                             "JOIN attempts USING(attempt_id) ORDER BY stage_id"),
                             [(stage, RESULT, sha(sha(self.challenge(i)).encode()))
                              for i, stage in enumerate(("first", "second"), 1)])
            self.assertEqual(rows(self.auto, "SELECT kind FROM events WHERE kind IN "
                                             "('ISSUE_RESERVED','ISSUE_CONFIRMED','CHECKED') "
                                             "ORDER BY seq"),
                             [("CHECKED",), ("ISSUE_RESERVED",), ("ISSUE_CONFIRMED",),
                              ("CHECKED",)])

    def test_reopened_objects_and_pause_not_process_restart(self):
        self.cold()
        booked = self.issue()
        self.gate.write_bytes(b"PAUSE\n")
        paused = Screen(AFTER)
        self.assertEqual(self.tick(paused, 3)[0][1], "PAUSED")
        self.assertEqual(paused.calls, [])
        self.assertEqual(self.booking("PENDING"), booked)
        self.gate.write_bytes(b"RUN\n")
        self.acknowledge(booked)
        self.finish(booked)

    def test_wrong_first_sha_even_when_report_claims_pass(self):
        self.cold()
        self.answer(1, sha(self.challenge(1).rstrip()).encode())
        screen = Screen(BEFORE)
        self.assertEqual(self.tick(screen, 2)[0][2], "CHECK_FAILED")
        self.assertEqual(screen.calls, [])
        self.assertFalse(rows(self.queue, "SELECT 1 FROM outbox WHERE kind='ISSUE'"))
        self.assertFalse(rows(self.host, "SELECT 1 FROM intents"))
        self.assertFalse(rows(self.auto, "SELECT 1 FROM requests"))

    def test_second_cannot_reuse_first_digest(self):
        self.cold()
        booked = self.issue()
        self.acknowledge(booked)
        self.answer(2, sha(self.challenge(1)).encode())
        screen = Screen(AFTER)
        self.assertEqual(self.tick(screen, 2)[-1][2], "CHECK_FAILED")
        self.assertEqual(screen.calls, [])
        self.assertEqual(self.booking("CONFIRMED", confirmed=True), booked)
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("NEEDS_INPUT",)])
        self.assertEqual(rows(self.auto, "SELECT COUNT(*) FROM artifacts"), [(1,)])

    def test_wrong_id_burns_confirmation_no_second_read_or_send(self):
        self.cold()
        booked = self.issue()
        wrong = Screen(replace(AFTER, message_id="00000000-0000-4000-8000-000000000015"))
        self.tick(wrong, 2)
        self.assertEqual(wrong.calls, ["observe"])
        self.assertEqual(self.booking("CHECKING"), booked)
        late = Screen(AFTER)
        self.tick(late, 2)
        self.assertEqual(late.calls, [])
        self.assertEqual(self.booking("CHECKING"), booked)

    def test_lost_id_after_effect_no_resend_even_with_matching_late_row(self):
        self.cold()
        self.answer(1)
        fault = Screen(BEFORE, lost=True)
        self.tick(fault, 2)
        self.assertEqual(fault.calls.count("return"), 1)
        booked = self.booking("INTENT")
        late = Screen(AFTER)
        self.tick(late, 2)
        self.assertEqual(late.calls, [])
        self.assertEqual(self.booking("INTENT"), booked)

    def phase_issue(self):
        """Explicit first invocation only. A partial failure is never resumed."""
        nonce = secrets.token_hex(16)
        home = SCRATCH / ("j3-synthetic-" + nonce)
        home.mkdir(mode=0o700)
        try:
            self.cold(home)
            sources = composition()
            booked = self.issue()
            proof = json.dumps([os.getpid(), sources, booked]).encode()
            private(home / "issued.json", proof)
            print(f"PENDING pid={os.getpid()} sources={sources} "
                  f"selector=j3_resume_{nonce}_{sha(proof)}", flush=True)
        except Exception:
            shutil.rmtree(home)
            raise

    def phase_resume(self):
        """Open the original synthetic databases under a new interpreter."""
        nonce, digest = self.selector
        home = SCRATCH / ("j3-synthetic-" + nonce)
        info = home.lstat()
        self.assertEqual((info.st_uid, info.st_mode), (os.geteuid(), stat.S_IFDIR | 0o700))
        marker = home / "issued.json"
        info = marker.lstat()
        self.assertEqual((info.st_uid, info.st_mode, info.st_nlink),
                         (os.geteuid(), stat.S_IFREG | 0o600, 1))
        proof = marker.read_bytes()
        self.assertEqual(sha(proof), digest)
        old_pid, sources, booked = json.loads(proof)
        self.assertNotEqual(old_pid, os.getpid(), "distinct process not established")
        self.assertEqual(composition(), sources)
        self.bind(home)
        self.acknowledge(booked)
        self.finish(booked)
        print(f"COMPLETED pid={os.getpid()} prior={old_pid} sources={sources} "
              "resume_observations=1 resume_effects=0 issues=1 receipts=1", flush=True)
        shutil.rmtree(home)


def load_tests(loader, standard_tests, pattern):
    """Use unittest's public loader hook; never start phase 1 during discovery."""
    selected = loader.testNamePatterns or ()
    if len(selected) == 1:
        if selected[0] == "*j3_issue*":
            return unittest.TestSuite([Acceptance("phase_issue")])
        match = re.fullmatch(r"\*j3_resume_([0-9a-f]{32})_([0-9a-f]{64})\*", selected[0])
        if match:
            test = Acceptance("phase_resume")
            test.selector = match.groups()
            return unittest.TestSuite([test])
        if selected[0].startswith("*j3_resume_"):
            raise ValueError("invalid synthetic checkpoint selector")
    return standard_tests
