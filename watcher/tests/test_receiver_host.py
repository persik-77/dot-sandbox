"""Receiver boundary tests: real callback and SQLite, in-memory transport only."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from watcher import coordinator as c
from watcher.controller import Task
from watcher.receiver_host import Delivery, Lane, Readiness, RECEIVER_DDL, ReceiverHost


KEY, DIGEST, OTHER = "a" * 64, "b" * 64, "c" * 64
LANE = Lane("3", "window3", "Demo Three", "Dot Sandbox 3")
READY = Readiness("3", "window3", "Demo Three", "Dot Sandbox 3", True, False, False)
DELIVERED = Delivery(True, "msg-7", None)
TEXT = "Задание job-2: Demo job\nПапка: AP100/demo/2"


class LocalTransport:
    def __init__(self):
        self.events = []
        self.probe = lambda: READY
        self.deliver = lambda: DELIVERED

    def readiness(self, lane):
        self.events.append(("readiness", lane))
        return self.probe()

    def send(self, lane, text):
        self.events.append(("send", lane, text))
        return self.deliver()


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.config = self.home / "mapping.json"
        self.config.touch(mode=0o600)
        self.wire = LocalTransport()
        self.expires = int(time.time()) + 600
        self.task = Task("3", 1, "alice", ("src/a.py",), self.expires, 60, "job-2")
        self.request = c.Request(KEY, "ISSUE", c.approval_id(self.task), "alice",
                                 None, "job-2", DIGEST)
        self.policy = {
            "version": 1, "ready_timeout_ms": 300, "send_timeout_ms": 900,
            "lanes": [{"dot": "3", "window": "window3", "chat_title": "Demo Three",
                       "plugin": "Dot Sandbox 3"}],
            "mapping": [{"task_hash": self.request.task_hash, "author": "alice",
                         "next_id": "job-2", "dot": "3", "folder": "AP100/demo/2",
                         "title": "Demo job", "expires": self.expires}],
        }
        self.write_policy()
        self.db = self.provision("receiver.sqlite3", RECEIVER_DDL)

    def provision(self, name, ddl):
        path = self.home / name
        path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(path)) as db:
            db.executescript(ddl)
        return path

    def write_policy(self):
        self.config.write_text(json.dumps(self.policy), encoding="utf-8")

    def host(self):
        return ReceiverHost(self.config, self.db, self.wire)

    @staticmethod
    def sql(path, statement, *params):
        with closing(sqlite3.connect(path, isolation_level=None, timeout=0.25)) as db:
            return db.execute(statement, params).fetchall()

    def intents(self):
        return self.sql(self.db, "SELECT request_key,task_hash,next_id,state FROM intents")

    def assert_no_replay(self):
        events = self.wire.events.copy()
        self.wire.probe = lambda: READY
        self.wire.deliver = lambda: DELIVERED
        self.assertIsNone(self.host()(self.request))
        self.assertEqual(self.wire.events, events)

    def test_committed_intent_before_probe_and_send_then_bound_ack(self):
        snapshots = []

        def observe(result):
            # Another SQLite connection must already see a durable fence.
            snapshots.append(self.intents())
            return result

        self.wire.probe = lambda: observe(READY)
        self.wire.deliver = lambda: observe(DELIVERED)
        receiver = self.host()
        ack = receiver(self.request)
        self.assertIs(type(ack), c.Ack)
        self.assertEqual(ack, c.Ack(self.request, "ACCEPTED"))
        row = (KEY, self.request.task_hash, "job-2")
        self.assertEqual(snapshots, [[(*row, "INTENT")], [(*row, "INTENT")]])
        self.assertEqual(self.intents(), [(*row, "CONFIRMED")])
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
        self.assertIsNone(receiver(self.request))
        self.assertEqual(len(self.wire.events), 2)
        self.assert_no_replay()

    def test_no_approved_route_or_not_an_issue(self):
        receiver = self.host()
        for change in (dict(task_hash=OTHER), dict(author="bob"), dict(next_id="job-3"),
                       dict(kind="SIGNAL", code="BLOCKED", next_id=None, digest=None),
                       dict(code="BLOCKED"), dict(key="bad"), dict(digest="bad")):
            with self.subTest(change=change):
                self.assertIsNone(receiver(replace(self.request, **change)))
                self.assertEqual(self.wire.events, [])
                self.assertEqual(self.intents(), [])
        self.assertEqual(receiver(self.request), c.Ack(self.request, "ACCEPTED"))

    def test_expired_mapping_does_not_authorize_delivery(self):
        self.policy["mapping"][0]["expires"] = 1
        self.write_policy()
        self.assertIsNone(self.host()(self.request))
        self.assertEqual(self.wire.events, [])
        self.assertEqual(self.intents(), [])

    def test_foreign_draft_busy_chat_wrong_lane_or_malformed_probe(self):
        for index, result in enumerate((
                replace(READY, has_draft=True), replace(READY, input_empty=False),
                replace(READY, busy=True), replace(READY, dot="4"),
                replace(READY, window="window4"), replace(READY, chat_title="Other"),
                replace(READY, plugin="Other"), replace(READY, input_empty=1), True, None)):
            with self.subTest(result=result):
                self.db = self.provision(f"probe-{index}.sqlite3", RECEIVER_DDL)
                self.wire = LocalTransport()
                self.wire.probe = lambda result=result: result
                self.assertIsNone(self.host()(self.request))
                self.assertEqual(self.wire.events, [("readiness", LANE)])
                self.assert_no_replay()

    def test_uncertain_or_inconsistent_delivery_never_acks_or_retries(self):
        for index, result in enumerate((
                None, True, Delivery(False, None, "unknown"), Delivery(False, "msg-7", None),
                Delivery(True, "", None), Delivery(True, None, None),
                Delivery(1, "msg-7", None), Delivery(True, "msg-7", "uncertain"),
                Delivery(True, "msg-7\n", None))):
            with self.subTest(result=result):
                self.db = self.provision(f"reply-{index}.sqlite3", RECEIVER_DDL)
                self.wire = LocalTransport()
                self.wire.deliver = lambda result=result: result
                self.assertIsNone(self.host()(self.request))
                self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
                self.assertEqual(self.intents(),
                                 [(KEY, self.request.task_hash, "job-2", "INTENT")])
                self.assert_no_replay()

    def test_missing_transport_or_preflight_failure(self):
        for transport in (None, object()):
            with self.subTest(transport=transport):
                receiver = ReceiverHost(self.config, self.db, transport)
                self.assertIsNone(receiver(self.request))
        self.assertEqual(self.wire.events, [])
        self.db = self.provision("failed-probe.sqlite3", RECEIVER_DDL)

        def failed():
            raise OSError("no readiness information")

        self.wire.probe = failed
        self.assertIsNone(self.host()(self.request))
        self.assertEqual(self.wire.events, [("readiness", LANE)])
        self.assert_no_replay()

    def test_transport_loses_confirmation_after_send(self):
        def lost():
            raise OSError("no confirmation")

        self.wire.deliver = lost
        self.assertIsNone(self.host()(self.request))
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
        self.assert_no_replay()

    def test_restart_after_intent_before_send(self):
        self.sql(self.db, "INSERT INTO intents(request_key, task_hash, next_id) VALUES(?,?,?)",
                 KEY, self.request.task_hash, self.request.next_id)
        receiver = self.host()
        self.assertIsNone(receiver(self.request))
        self.assertIsNone(receiver(replace(self.request, key=OTHER)))
        self.assertEqual(self.wire.events, [])
        self.assertEqual(self.intents(), [(KEY, self.request.task_hash, "job-2", "INTENT")])

    def test_reentrant_offer_during_send(self):
        receiver = self.host()
        nested = []

        def overlap():
            if len(self.wire.events) == 2:
                nested.append(receiver(self.request))
                nested.append(self.host()(self.request))
            return DELIVERED

        self.wire.deliver = overlap
        self.assertEqual(receiver(self.request), c.Ack(self.request, "ACCEPTED"))
        self.assertEqual(nested, [None, None])
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])

    def test_key_and_successor_are_independent_fences(self):
        peer = replace(self.task, slot=2, next_id="job-3")
        peer_hash = c.approval_id(peer)
        self.policy["mapping"].append(dict(
            self.policy["mapping"][0], task_hash=peer_hash, next_id="job-3",
            folder="AP100/demo/3", title="Another job"))
        self.write_policy()
        self.assertEqual(self.host()(self.request), c.Ack(self.request, "ACCEPTED"))
        same_key = replace(self.request, task_hash=peer_hash, next_id="job-3")
        self.assertIsNone(self.host()(same_key))
        self.assertIsNone(self.host()(replace(self.request, key=OTHER)))
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
        # The second route is valid, but reusing the first message id is not a receipt.
        other = replace(same_key, key=OTHER)
        self.assertIsNone(self.host()(other))
        self.assertEqual(self.wire.events[2:], [
            ("readiness", LANE),
            ("send", LANE, "Задание job-3: Another job\nПапка: AP100/demo/3")])
        self.assertIsNone(self.host()(other))
        self.assertEqual(len(self.wire.events), 4)

    def check_timeout(self, phase):
        self.policy[phase + "_timeout_ms"] = 100
        self.write_policy()
        release = threading.Event()
        entered = threading.Event()
        returned = threading.Event()
        exhausted = threading.Event()

        def stalled():
            entered.set()
            if not release.wait(3):
                exhausted.set()
            returned.set()
            return READY if phase == "ready" else DELIVERED

        expected = [("readiness", LANE)]
        if phase == "ready":
            self.wire.probe = stalled
        else:
            self.wire.deliver = stalled
            expected.append(("send", LANE, TEXT))
        receiver = self.host()
        start = time.monotonic()
        try:
            self.assertIsNone(receiver(self.request))
            self.assertTrue(entered.is_set())
            self.assertLess(time.monotonic() - start, 1.0)
            self.assertFalse(returned.is_set())
        finally:
            release.set()
        self.assertTrue(returned.wait(1))
        self.assertFalse(exhausted.is_set())
        self.assertEqual(self.wire.events, expected)
        self.assert_no_replay()
        self.assertEqual(self.intents(), [(KEY, self.request.task_hash, "job-2", "INTENT")])

    def test_late_readiness_must_not_start_send(self):
        self.check_timeout("ready")

    def test_late_send_success_must_not_confirm(self):
        self.check_timeout("send")

    def queue_db(self, *, grant):
        path = self.provision("coordinator.sqlite3", c.COORDINATOR_DDL)
        self.sql(path, "INSERT INTO routes VALUES (?,?)", self.request.task_hash, "alice")
        if grant:
            self.sql(path, "INSERT INTO approvals VALUES (?,?,?,?)",
                     self.request.task_hash, c.PROFILE, "job-2", self.expires)
        return path

    def test_mapping_is_not_a_coordinator_approval(self):
        path = self.queue_db(grant=False)
        queue = c.SQLiteCoordinator(self.home, receiver=self.host())
        self.assertIs(queue.issue(self.task, KEY, DIGEST), False)
        self.assertEqual(self.sql(path, "SELECT * FROM outbox"), [])
        self.assertEqual(self.wire.events, [])
        self.assertEqual(self.intents(), [])

    def test_receipt_only_after_transport_confirmation(self):
        path = self.queue_db(grant=True)
        snapshots = []

        def confirm():
            snapshots.append(self.sql(path, "SELECT request_key FROM outbox"))
            snapshots.append(self.sql(path, "SELECT * FROM receipts"))
            return DELIVERED

        self.wire.deliver = confirm
        queue = c.SQLiteCoordinator(self.home, receiver=self.host())
        self.assertIs(queue.issue(self.task, KEY, DIGEST), True)
        self.assertEqual(snapshots, [[(KEY,)], []])
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
        self.assertEqual(self.sql(path, "SELECT request_key,status FROM receipts"),
                         [(KEY, "ACCEPTED")])

    def test_ack_lost_between_receiver_and_coordinator(self):
        path = self.queue_db(grant=True)
        receiver = self.host()
        received = []

        def broken_link(request):
            received.append(receiver(request))
            raise TimeoutError("ACK lost")

        queue = c.SQLiteCoordinator(self.home, receiver=broken_link)
        self.assertIs(queue.issue(self.task, KEY, DIGEST), False)
        self.assertEqual(received, [c.Ack(self.request, "ACCEPTED")])
        self.assertEqual(self.sql(path, "SELECT request_key FROM outbox"), [(KEY,)])
        self.assertEqual(self.sql(path, "SELECT * FROM receipts"), [])
        restarted = c.SQLiteCoordinator(self.home, receiver=self.host())
        self.assertIs(restarted.issue(self.task, KEY, DIGEST), False)
        self.assertEqual(self.wire.events, [("readiness", LANE), ("send", LANE, TEXT)])
        self.assert_no_replay()

    def test_configuration_rejects_missing_ambiguous_or_unsafe_fields(self):
        valid = self.config.read_text(encoding="utf-8")
        for group, field, value in (
                (None, "version", True), (None, "ready_timeout_ms", None),
                (None, "send_timeout_ms", 0), (None, "send_timeout_ms", 1400),
                (None, "extra", "ignored"), ("lanes", "dot", "2"),
                ("lanes", "plugin", None), ("mapping", "dot", "9"),
                ("mapping", "folder", "AP100/../2"), ("mapping", "folder", "/demo/2"),
                ("mapping", "title", "Demo\nother"), ("mapping", "expires", None)):
            with self.subTest(group=group, field=field, value=value):
                data = json.loads(valid)
                item = data if group is None else data[group][0]
                if value is None:
                    del item[field]
                else:
                    item[field] = value
                self.config.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.host()
        for group in ("lanes", "mapping"):
            with self.subTest(duplicate=group):
                data = json.loads(valid)
                data[group].append(data[group][0])
                self.config.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.host()
        self.config.write_text('{"version":1,' + valid[1:], encoding="utf-8")
        with self.assertRaises(ValueError):
            self.host()
        self.assertEqual(self.wire.events, [])

    def test_insecure_controls_or_missing_schema_fail_closed(self):
        for path in (self.config, self.db):
            with self.subTest(path=path.name):
                path.chmod(0o644)
                try:
                    with self.assertRaises(ValueError):
                        self.host()
                finally:
                    path.chmod(0o600)
        self.db = self.provision("empty.sqlite3", "")
        with self.assertRaises(ValueError):
            self.host()
        self.assertEqual(self.wire.events, [])


if __name__ == "__main__":
    unittest.main()
