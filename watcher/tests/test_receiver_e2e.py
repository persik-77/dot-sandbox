"""R3 runner -> coordinator -> ReceiverHost. No operator transport.

Run in a disposable copy with the original watcher/test_acceptance_acceptance.py.
Its fixture supplies private synthetic roots, grants and a byte-frame checker.
All other watcher components, including both SQLite databases, are real.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from watcher import controller, coordinator, test_acceptance_acceptance as r3
from watcher.receiver_host import Delivery, Lane, Readiness, RECEIVER_DDL, ReceiverHost


ONE = Lane("1", "window1", "Demo One", "Dot Sandbox 1")
THREE = Lane("3", "window3", "Demo Three", "Dot Sandbox 3")


class Probe:
    """Observe committed state from independent connections at each boundary."""

    def __init__(self, observe):
        self.observe = observe
        self.ready = []
        self.sent = []
        self.confirm = True

    def readiness(self, lane):
        self.ready.append((lane, self.observe()))
        return Readiness(lane.dot, lane.window, lane.chat_title, lane.plugin,
                         True, False, False)

    def send(self, lane, text):
        self.sent.append((lane, text, self.observe()))
        if not self.confirm:
            return Delivery(False, None, "unknown")
        return Delivery(True, "local-" + lane.dot, None)


class ReceiverEndToEnd(unittest.TestCase):
    def setUp(self):
        # Composition, not inheritance: do not duplicate the four R3 tests.
        self.r3 = r3.Acceptance()
        self.addCleanup(self.r3.doCleanups)
        self.r3.setUp()
        private = self.r3.plan.parent.parent / "receiver"
        private.mkdir(mode=0o700)
        self.config = private / "mapping.json"
        self.db = private / "receiver.sqlite3"
        self.db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(RECEIVER_DDL)
        self.probe = Probe(self.observe)
        self.r3.receiver = None  # never use the fixture's unconditional ACK

    def bind(self, *, mismatch=False, omit_grant=None):
        self.r3.provision(omit_grant=omit_grant)
        mapping = []
        for alias, lane, number, title in (("3", ONE, 2, "Review One"),
                                           ("4", THREE, 3, "Review Three")):
            task = self.r3.tasks[alias]
            if alias == "3" and mismatch:
                # Same next_id and author, but not the approved source slot.
                task = replace(task, slot=2)
            mapping.append({
                "task_hash": coordinator.approval_id(task), "author": task.author,
                "next_id": task.next_id, "dot": lane.dot,
                "folder": f"AP100/demo/{number}", "title": title,
                "expires": int(task.deadline),
            })
        r3.private_file(self.config, json.dumps({
            "version": 1, "ready_timeout_ms": 300, "send_timeout_ms": 900,
            "lanes": [asdict(ONE), asdict(THREE)], "mapping": mapping,
        }).encode("utf-8"))
        self.r3.receiver = self.reopen()

    def reopen(self):
        return ReceiverHost(self.config, self.db, self.probe)

    def observe(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True,
                                     timeout=0.1)) as db:
            intents = db.execute(
                "SELECT request_key,task_hash,next_id,state,message_id "
                "FROM intents ORDER BY next_id"
            ).fetchall()
        return self.r3.audit(), intents

    def complete_three(self):
        r3.private_file(self.r3.gate, b"RUN\n")
        self.r3.start("3")
        self.r3.finish("3")

    def test_real_issue_and_receipts_follow_confirmed_delivery_only(self):
        self.bind()
        f = self.r3
        f.sweep(3, ("PAUSED",) * 3)
        r3.private_file(f.gate, b"RUN\n")
        for alias in r3.SLOTS:
            f.start(alias)
        f.sweep(3, ("START",) * 3)
        self.assertEqual(self.observe(), ([], []))
        self.assertEqual((self.probe.ready, self.probe.sent), ([], []))
        for alias in r3.SLOTS:
            f.finish(alias)  # includes an untrusted, conflicting REPORT.md

        # Acceptance.sweep calls runner.run(plan, once=True, receiver=...).
        events = f.sweep(0, ("DONE",) * 3)
        self.assertEqual(events["9"]["key"], "")  # no successor, no delivery
        self.assertEqual(len(f.checked), 3)
        audit, intents = self.observe()
        self.assertEqual(len(audit), 2)
        self.assertEqual(len(intents), 2)
        self.assertEqual(len(self.probe.ready), 2)
        self.assertEqual(len(self.probe.sent), 2)
        for i, (alias, lane, text) in enumerate((
            ("3", ONE, "Задание approved-3: Review One\nПапка: AP100/demo/2"),
            ("4", THREE, "Задание approved-4: Review Three\nПапка: AP100/demo/3"),
        )):
            task = f.tasks[alias]
            key = events[alias]["key"]
            token = coordinator.approval_id(task)
            offer = (key, "ISSUE", token, task.author, None, task.next_id,
                     controller.snapshot_digest({r3.NAME: r3.GOOD}))
            intent = (key, token, task.next_id)
            seen_lane, before = self.probe.ready[i]
            self.assertEqual(seen_lane, lane)
            self.assertEqual(self.probe.sent[i], (lane, text, before))
            self.assertIn(offer + (None,), before[0])
            self.assertIn(intent + ("INTENT", None), before[1])
            self.assertIn(offer + ("ACCEPTED",), audit)
            self.assertIn(intent + ("CONFIRMED", "local-" + lane.dot), intents)
        f.receiver = self.reopen()
        self.assertEqual(f.sweep(0, ("DONE",) * 3), events)
        self.assertEqual(self.observe(), (audit, intents))
        self.assertEqual((len(self.probe.ready), len(self.probe.sent)), (2, 2))

    def test_mapping_without_coordinator_grant_cannot_issue_or_send_signal(self):
        self.bind(omit_grant="3")
        self.complete_three()
        held = self.r3.sweep(2, ("HOLD", "WAITING", "WAITING"))
        self.assertEqual(held["3"]["code"], "NO_ADMISSION")
        self.assertEqual(self.r3.checked, [])
        audit, intents = self.observe()
        signal, = audit
        self.assertEqual((signal[1], signal[4], signal[-1]), ("SIGNAL", "NO_ADMISSION", None))
        self.assertEqual((intents, self.probe.ready, self.probe.sent), ([], [], []))

    def uncertain(self):
        self.complete_three()
        statuses = ("HOLD", "WAITING", "WAITING")
        held = self.r3.sweep(2, statuses)
        event = held["3"]
        self.assertEqual(event["code"], "DISPATCH_UNCERTAIN")
        audit, intents = self.observe()
        issue, signal = sorted(audit, key=lambda row: row[1])
        self.assertEqual((issue[1], issue[-1]), ("ISSUE", None))
        self.assertEqual((signal[1], signal[4], signal[-1]), ("SIGNAL", event["code"], None))
        self.assertEqual(signal[0], event["key"])
        self.assertNotEqual(issue[0], event["key"])
        self.r3.receiver = self.reopen()
        self.assertEqual(self.r3.sweep(2, statuses), held)
        self.assertEqual(self.observe(), (audit, intents))
        return coordinator.Request(*issue[:-1]), intents

    def test_same_id_and_author_different_source_slot_never_routed(self):
        self.bind(mismatch=True)
        _, intents = self.uncertain()
        self.assertEqual((intents, self.probe.ready, self.probe.sent), ([], [], []))

    def test_unknown_delivery_leaves_durable_intent_and_no_retry(self):
        self.bind()
        self.probe.confirm = False
        issue, intents = self.uncertain()
        self.assertEqual(intents, [(issue.key, issue.task_hash, issue.next_id, "INTENT", None)])
        self.probe.confirm = True
        self.assertIsNone(self.r3.receiver(issue))
        self.assertEqual((len(self.probe.ready), len(self.probe.sent)), (1, 1))

    def test_ack_lost_between_receiver_and_coordinator_no_replay(self):
        self.bind()
        receiver = self.r3.receiver
        replies = []

        def lose_ack(request):
            replies.append(receiver(request))
            return None

        self.r3.receiver = lose_ack
        issue, intents = self.uncertain()
        self.assertEqual(replies, [coordinator.Ack(issue, "ACCEPTED"), None])
        self.assertEqual(intents, [(issue.key, issue.task_hash, issue.next_id,
                                   "CONFIRMED", "local-1")])
        self.assertIsNone(self.r3.receiver(issue))
        self.assertEqual((len(self.probe.ready), len(self.probe.sent)), (1, 1))


if __name__ == "__main__":
    unittest.main()
