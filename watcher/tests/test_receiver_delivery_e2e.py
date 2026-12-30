"""Offline R5 through runner.run; real wall time, no delivery service.

The R3 fixture supplies only disposable controls, synthetic submissions and a
byte checker. Each sweep constructs a new runner, controller and coordinator.
Reopening the host and the port simulates restart, not an OS crash.
"""
from __future__ import annotations

import json
import sqlite3
import time
import unittest
from contextlib import closing
from dataclasses import asdict, replace

from watcher import controller, coordinator, test_acceptance_acceptance as r3
from watcher.receiver_host import (
    Confirmation, Delivery, Lane, Pending, Readiness, RECEIVER_DDL, ReceiverHost,
)


LANE = Lane("3", "window3", "Demo Three", "Dot Sandbox 3")
OBSERVED = Readiness("3", "window3", "Demo Three", "Dot Sandbox 3", True, False, False)
TEXT = "Задание approved-3: Review Three\nПапка: AP100/demo/2"
MESSAGE = "synthetic-3"
DONE = ("DONE", "WAITING", "WAITING")
HELD = ("HOLD", "WAITING", "WAITING")


class FakePort:
    """Observe committed state on separate connections, never write either DB."""

    def __init__(self, observe, mode):
        self.observe = observe
        self.mode = mode
        self.calls = []
        self.elapsed = None

    def readiness(self, lane):
        self.calls.append(("ready", lane, self.observe()))
        return OBSERVED

    def send(self, lane, text):
        self.calls.append(("send", lane, text, self.observe()))
        if self.mode == "pending":
            return Pending(MESSAGE)
        if self.mode != "sync":
            raise AssertionError("unexpected send on a reopened port")
        before = time.monotonic()
        time.sleep(5.2)
        self.elapsed = time.monotonic() - before
        self.calls.append(("before proof", self.observe()))
        return Delivery(True, MESSAGE, None)

    def confirm(self, request, lane, text, message_id):
        self.calls.append(("confirm", request, lane, text, message_id, self.observe()))
        if self.mode not in ("matching", "mismatch"):
            raise AssertionError("unexpected confirmation")
        if self.mode == "mismatch":
            request = replace(request, digest="0" * 64)
        return Confirmation(request, MESSAGE)


class DelayedDelivery(unittest.TestCase):
    def setUp(self):
        self.f = f = r3.Acceptance()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.receiver = None  # never use the fixture's unconditional ACK
        f.provision()
        self.task = f.tasks["3"]
        self.token = coordinator.approval_id(self.task)
        self.digest = controller.snapshot_digest({r3.NAME: r3.GOOD})
        directory = f.plan.parent.parent / "receiver"
        directory.mkdir(mode=0o700)
        self.config = directory / "mapping.json"
        self.db = directory / "receiver.sqlite3"
        self.db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(RECEIVER_DDL)
        r3.private_file(self.config, json.dumps({
            "version": 2, "ready_timeout_ms": 4000, "send_timeout_ms": 10000,
            "confirm_timeout_ms": 12000, "lanes": [asdict(LANE)],
            "mapping": [{
                "task_hash": self.token, "author": self.task.author,
                "next_id": self.task.next_id, "dot": "3", "folder": "AP100/demo/2",
                "title": "Review Three", "expires": int(self.task.deadline),
            }],
        }).encode("utf-8"))
        r3.private_file(f.gate, b"RUN\n")
        f.start("3")
        f.finish("3")  # conflicting author and next_id in the synthetic report

    def open_port(self, mode):
        port = FakePort(self.observe, mode)
        self.f.receiver = ReceiverHost(self.config, self.db, port)
        return port

    def observe(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True,
                                     timeout=0.1)) as db:
            intents = db.execute(
                "SELECT request_key,task_hash,next_id,state,message_id FROM intents"
            ).fetchall()
        return self.f.audit(), intents

    def expected(self, key, state):
        accepted = "ACCEPTED" if state == "CONFIRMED" else None
        message = None if state == "INTENT" else MESSAGE
        return ([(key, "ISSUE", self.token, self.task.author, None,
                  self.task.next_id, self.digest, accepted)],
                [(key, self.token, self.task.next_id, state, message)])

    def assert_stable(self, code, statuses, events):
        durable = self.observe()
        reopened = self.open_port("forbidden")
        self.assertEqual(self.f.sweep(code, statuses), events)
        self.assertEqual(self.observe(), durable)
        self.assertEqual(reopened.calls, [])
        self.assertEqual(self.f.checked, [r3.frame(r3.GOOD)])

    def test_synchronous_send_really_waits_over_five_seconds(self):
        port = self.open_port("sync")
        events = self.f.sweep(3, DONE)
        key = events["3"]["key"]
        intent = self.expected(key, "INTENT")
        self.assertEqual(port.calls, [("ready", LANE, intent),
                                      ("send", LANE, TEXT, intent),
                                      ("before proof", intent)])
        self.assertGreaterEqual(port.elapsed, 5.0)
        self.assertLess(port.elapsed, 10.0)
        self.assertEqual(self.observe(), self.expected(key, "CONFIRMED"))
        self.assert_stable(3, DONE, events)
        if __name__ == "__main__":
            print(f"FakePort.send elapsed (monotonic): {port.elapsed:.6f} s")

    def start_pending(self):
        port = self.open_port("pending")
        event = self.f.sweep(2, HELD)["3"]
        self.assertEqual(event["code"], "DISPATCH_PENDING")
        key = event["key"]
        intent = self.expected(key, "INTENT")
        self.assertEqual(port.calls, [("ready", LANE, intent), ("send", LANE, TEXT, intent)])
        pending = self.expected(key, "PENDING")
        self.assertEqual(self.observe(), pending)
        # A separate pass with new objects, after the send call has returned.
        time.sleep(0.25)
        self.assertEqual(self.observe(), pending)
        offers, _ = pending
        offer, = offers
        return coordinator.Request(*offer[:-1])

    def test_later_proof_after_restart_no_second_send_or_receipt(self):
        request = self.start_pending()
        self.f.gate.write_bytes(b"PAUSE\n")
        paused = self.open_port("forbidden")
        self.f.sweep(3, ("PAUSED",) * 3)
        self.assertEqual(paused.calls, [])
        self.assertEqual(self.observe(), self.expected(request.key, "PENDING"))
        self.f.gate.write_bytes(b"RUN\n")
        port = self.open_port("matching")
        events = self.f.sweep(3, DONE)
        self.assertEqual(events["3"]["key"], request.key)
        self.assertEqual(port.calls, [("confirm", request, LANE, TEXT, MESSAGE,
                                       self.expected(request.key, "CHECKING"))])
        self.assertEqual(self.observe(), self.expected(request.key, "CONFIRMED"))
        self.assert_stable(3, DONE, events)

    def test_other_digest_is_terminal_even_if_message_id_matches(self):
        request = self.start_pending()
        port = self.open_port("mismatch")
        events = self.f.sweep(2, HELD)
        self.assertEqual(events["3"]["code"], "DISPATCH_UNCERTAIN")
        checking = self.expected(request.key, "CHECKING")
        self.assertEqual(port.calls, [("confirm", request, LANE, TEXT, MESSAGE, checking)])
        audit, intents = self.observe()
        self.assertEqual(intents, checking[1])
        self.assertEqual([row for row in audit if row[1] == "ISSUE"], checking[0])
        self.assertTrue(all(row[-1] is None for row in audit))
        self.assert_stable(2, HELD, events)


if __name__ == "__main__":
    unittest.main()
