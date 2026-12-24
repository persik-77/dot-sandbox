"""Real offline pilot15h path, from operator files to the two durable answers.

Only a disposable copy is used. The UI and the two workers are synthetic.
A row in the in-memory fixture is NOT evidence about any real delivery.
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
from watcher import launch, pilot15h
from watcher.receiver_host import Lane
from watcher.transport import Row, Snapshot


RESULT = "watcher/result.txt"
PIN = "https://chatgpt.com/c/offline-fixture"
LANE = Lane("3", "X11:101:123456:4321:Dot - Google Chrome", "Dot 3", "Dot Sandbox 3")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def commitment(values):
    return sha(json.dumps(values, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8"))


def rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def private(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


class MemoryScreen:
    """No GUI discovery or driver creation. Capture committed facts before each effect."""

    def __init__(self, facts):
        self.facts = facts
        self.effects = []
        self.view = Snapshot(LANE, PIN, False, "", False,
                             Row(17, "fixture-17", "user", "Synthetic task one"))

    def observe(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError
        return self.view

    def guard(self, kind, expected, deadline, allowed):
        before = self.facts()
        if self.view != expected or allowed() is not True or time.monotonic() >= deadline:
            raise ValueError("fixture refused")
        self.effects.append((kind, before))

    def paste(self, expected, text, deadline, allowed):
        self.guard("paste", expected, deadline, allowed)
        self.view = replace(self.view, draft=text, has_draft=True)
        return True

    def press_return(self, expected, deadline, allowed):
        self.guard("return", expected, deadline, allowed)
        row = Row(18, "fixture-18", "user", self.view.draft)
        self.view = replace(self.view, draft="", has_draft=False, row=row)
        return row.message_id


class EventStream(io.StringIO):
    """Produce answer two only after observing the first durable receipt."""

    def __init__(self, confirmed):
        super().__init__()
        self.confirmed = confirmed
        self.served = False

    def flush(self):
        super().flush()
        if not self.served and self.getvalue().strip():
            event = json.loads(self.getvalue().splitlines()[-1])
            if event.get("slot") == 1 and event.get("status") == "DONE":
                self.served = True
                self.confirmed(event["key"])


class TestPilotTransition(unittest.TestCase):
    def setUp(self):
        tree = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tree.cleanup)
        home = self.home = Path(tree.name)
        root, locks = home / "root", home / "locks"
        root.mkdir(mode=0o700)
        (root / "AP100").mkdir(mode=0o700)
        locks.mkdir(mode=0o700)
        self.project = root / "AP100" / "pilot15h"
        self.auto = locks / "pilot15h.sqlite3"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.receiver = home / "receiver.sqlite3"
        self.plan = home / "live.json"
        operator = home / "operator.json"
        deadline = int(time.time()) + 60
        spec = dict(root=str(root), journal=str(home / "journal"),
                    coordinator=str(self.queue.parent), receiver_db=str(self.receiver),
                    lock_dir=str(locks), pin=PIN, window=LANE.window,
                    chat_title=LANE.chat_title, author="fixture-operator",
                    deadline=deadline, expires=deadline, timeout=40,
                    ready_timeout_ms=15000, send_timeout_ms=15000, confirm_timeout_ms=15000)
        private(operator, json.dumps(spec).encode("utf-8"))
        self.invoke(pilot15h.main, ["--generate", str(operator)], 0)
        self.assertFalse(self.auto.exists() or self.queue.exists() or self.receiver.exists())
        self.inputs = [(self.project / str(i) / "challenge").read_bytes() for i in (1, 2)]
        self.assertNotEqual(*self.inputs)
        self.answers = [sha(value).encode("ascii") for value in self.inputs]
        for data in self.inputs:
            self.assertRegex(data, rb"\A[0-9a-f]{64}\n\Z")
        self.invoke(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)
        self.invoke(pilot15h.main, ["--check", str(self.plan)], 0)
        self.invoke(launch.main, ["--preflight", str(self.plan)], 0)
        self.assertEqual(rows(self.auto, "SELECT project,state,version FROM tasks"),
                         [("pilot15h", "CREATED", 0)])
        self.assertFalse(rows(self.auto, "SELECT 1 FROM requests"))
        self.assertFalse(rows(self.queue, "SELECT 1 FROM outbox"))
        self.assertFalse(rows(self.receiver, "SELECT 1 FROM intents"))
        self.driver = MemoryScreen(self.facts)
        private(home / "RUN.state", b"RUN\n")

    def invoke(self, entry, args, expected, *, stream=None, **kwargs):
        out = io.StringIO() if stream is None else stream
        with redirect_stdout(out):
            actual = entry(args, **kwargs)
        raw = out.getvalue()
        self.assertNotIn(PIN, raw)
        self.assertNotIn(str(self.home), raw)
        self.assertEqual(actual, expected, (args[0], raw))
        return [json.loads(line) for line in raw.splitlines()]

    def tick(self, expected):
        return self.invoke(launch.main, ["--once", str(self.plan)], expected, driver=self.driver)

    def facts(self):
        return (
            rows(self.auto, "SELECT stage_id,status FROM attempts ORDER BY stage_id"),
            rows(self.auto, "SELECT action,status FROM requests"),
            rows(self.queue, "SELECT kind,next_id FROM outbox"),
            rows(self.receiver, "SELECT state FROM intents"),
            rows(self.queue, "SELECT status FROM receipts"),
        )

    def submit(self, slot, answer=None):
        out = self.project / str(slot) / "out"
        out.mkdir(mode=0o700)
        private(out / "START.txt", self.inputs[slot - 1])
        result = out / "files" / RESULT
        result.parent.mkdir(parents=True)
        private(result, self.answers[slot - 1] if answer is None else answer)
        private(out / "REPORT.md", b"synthetic answer; status text is not proof\n")
        private(out / "DONE.txt", b"DONE")

    def test_autonomous_two_stage_transition_and_stop(self):
        self.submit(1)
        snapshots = []

        def after_receipt(key):
            snapshots.append((key, self.facts()))
            self.submit(2)

        stream = EventStream(after_receipt)
        events = self.invoke(launch.main, [str(self.plan)], 0, stream=stream, driver=self.driver)
        self.assertTrue(stream.served)
        self.assertEqual([(e["slot"], e["status"], e["code"]) for e in events],
                         [(1, "HOLD", "DISPATCH_PENDING"), (1, "DONE", ""), (2, "DONE", "")])
        key = events[0]["key"]
        self.assertEqual([e["key"] for e in events], [key, key, ""])
        self.assertRegex(key, r"\A[0-9a-f]{64}\Z")
        active = [("first", "SUCCEEDED"), ("second", "OPEN")]
        issued = [("ISSUE", "pilot15h-2")]
        before = (active, [("ISSUE", "INTENT")], issued, [("INTENT",)], [])
        self.assertEqual(self.driver.effects, [("paste", before), ("return", before)])
        self.assertEqual(self.driver.view.row.text,
                         "Задание pilot15h-2: Выполни TASK.md через Dot Sandbox 3\n"
                         "Папка: AP100/pilot15h/2")
        self.assertEqual(snapshots, [(key, (active, [("ISSUE", "ACKNOWLEDGED")],
                                            issued, [("CONFIRMED",)], [("ACCEPTED",)]))])
        self.assertEqual(rows(self.queue, "SELECT request_key,status FROM receipts"),
                         [(key, "ACCEPTED")])
        self.assertEqual(rows(self.receiver, "SELECT request_key,state FROM intents"),
                         [(key, "CONFIRMED")])
        (task_id, state), = rows(self.auto, "SELECT task_id,state FROM tasks")
        self.assertEqual(state, "COMPLETED")
        attempts = rows(self.auto, "SELECT stage_id,number,status,attempt_id FROM attempts "
                                   "ORDER BY stage_id")
        self.assertEqual([row[:3] for row in attempts], [("first", 1, "SUCCEEDED"),
                                                        ("second", 1, "SUCCEEDED")])
        first, second = [row[3] for row in attempts]
        self.assertNotEqual(first, second)
        self.assertEqual(rows(self.auto, "SELECT stage_id,digest,path FROM artifacts "
                                         "JOIN attempts USING(attempt_id) ORDER BY stage_id"),
                         [("first", sha(self.answers[0]), RESULT),
                          ("second", sha(self.answers[1]), RESULT)])
        snapshot = commitment([[RESULT, sha(self.answers[0])]])
        self.assertEqual(rows(self.queue, "SELECT request_key,digest FROM outbox"),
                         [(key, snapshot)])
        self.assertEqual(rows(self.auto, "SELECT attempt_id,input_digest,status FROM requests"),
                         [(second, commitment([task_id, second, "ISSUE", key, snapshot]),
                           "ACKNOWLEDGED")])
        history = rows(self.auto, "SELECT kind,payload_json FROM events ORDER BY seq")
        self.assertEqual([json.loads(payload)["to"] for kind, payload in history
                          if kind == "STATE_CHANGED"],
                         ["ANALYZING", "PLANNING", "PREPARING", "RUNNING", "VERIFYING",
                          "PREPARING", "RUNNING", "VERIFYING", "COMPLETED"])
        self.assertEqual([kind for kind, _ in history if kind in
                          {"CHECKED", "ISSUE_RESERVED", "ISSUE_CONFIRMED"}],
                         ["CHECKED", "ISSUE_RESERVED", "ISSUE_CONFIRMED", "CHECKED"])
        self.assertFalse(rows(self.auto, "SELECT 1 FROM decisions"))
        self.tick(0)
        self.assertEqual(rows(self.auto, "SELECT kind,payload_json FROM events ORDER BY seq"),
                         history)
        self.assertEqual(self.driver.effects, [("paste", before), ("return", before)])

    def test_incorrect_first_sha_never_issues_even_if_syntax_passes(self):
        self.submit(1, sha(self.inputs[0].rstrip()).encode("ascii"))
        events = self.tick(2)
        self.assertEqual([(e["slot"], e["code"]) for e in events], [(1, "CHECK_FAILED")])
        self.assertFalse(self.driver.effects)
        self.assertFalse(rows(self.queue, "SELECT 1 FROM outbox WHERE kind='ISSUE'"))
        self.assertFalse(rows(self.auto, "SELECT 1 FROM requests"))
        self.assertFalse(rows(self.receiver, "SELECT 1 FROM intents"))

    def test_swapping_first_sha_into_second_cannot_complete(self):
        self.submit(1)
        self.assertEqual(self.tick(2)[0]["code"], "DISPATCH_PENDING")
        self.assertEqual(self.tick(3)[-1]["status"], "WAITING")
        self.submit(2, self.answers[0])
        events = self.tick(2)
        self.assertEqual((events[-1]["slot"], events[-1]["code"]), (2, "CHECK_FAILED"))
        self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("NEEDS_INPUT",)])
        self.assertEqual(rows(self.auto, "SELECT status FROM requests"), [("ACKNOWLEDGED",)])
        self.assertEqual(rows(self.auto, "SELECT attempt_id FROM artifacts"),
                         rows(self.auto, "SELECT attempt_id FROM attempts WHERE stage_id='first'"))
        self.assertEqual(len(self.driver.effects), 2)

    def test_scheduler_veto_of_second_stage_cannot_fall_back_to_watcher(self):
        self.submit(1)
        schedule = stage_selector.next_stage
        stages = []

        def veto(*args, **kwargs):
            proposal = schedule(*args, **kwargs)
            stages.append((proposal.action, proposal.stage_id))
            if proposal.stage_id == "second":
                return stage_selector.Decision(stage_selector.Action.WAIT, "OFFLINE_NEGATIVE_CONTROL")
            return proposal

        with patch.object(stage_selector, "next_stage", side_effect=veto):
            self.tick(2)
        self.assertEqual(stages, [(stage_selector.Action.START, "first"), (stage_selector.Action.START, "second")])
        self.assertFalse(self.driver.effects)
        self.assertFalse(rows(self.auto, "SELECT 1 FROM requests"))
        self.assertFalse(rows(self.queue, "SELECT 1 FROM outbox WHERE kind='ISSUE'"))
        self.assertFalse(rows(self.receiver, "SELECT 1 FROM intents"))
