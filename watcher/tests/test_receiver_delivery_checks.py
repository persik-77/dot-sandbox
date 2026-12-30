"""R5 delivery boundaries. Run in a disposable copy of the complete watcher.

Real ReceiverHost, SQLiteCoordinator, journals and SQLite databases. The R3
fixture supplies a local plan and fake byte checker; only the transport and,
in budget tests, the wall/monotonic clocks are simulated. No live delivery.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from unittest.mock import patch

from watcher import controller, coordinator as c, receiver_host as rh
from watcher import test_acceptance_acceptance as r3


LANE = rh.Lane("3", "window3", "Demo Three", "Dot Sandbox 3")
READY = rh.Readiness("3", "window3", "Demo Three", "Dot Sandbox 3", True, False, False)
TEXT = "Задание approved-3: Review Three\nПапка: AP100/demo/2"
MESSAGE = "local-73"
DELIVERED = rh.Delivery(True, MESSAGE, None)


class LocalPort:
    def __init__(self):
        self.probes, self.sends, self.checks = [], [], []
        self.probe = lambda: READY
        self.deliver = lambda: DELIVERED
        self.proof = lambda request: rh.Confirmation(request, MESSAGE)

    def readiness(self, lane):
        self.probes.append(lane)
        return self.probe()

    def send(self, lane, text):
        self.sends.append((lane, text))
        return self.deliver()

    def confirm(self, request, lane, text, message_id):
        self.checks.append((request, lane, text, message_id))
        return self.proof(request)


class Clock:
    """Advance only the two delivery modules, not threading.Event or SQLite."""

    def __init__(self):
        self.wall = time.time()
        self.mono = time.monotonic()

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono


class DeliveryBoundaries(unittest.TestCase):
    def setUp(self):
        self.f = r3.Acceptance()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.provision()
        self.f.receiver = None  # never use the fixture's unconditional ACK
        self.task = self.f.tasks["3"]
        digest = controller.snapshot_digest({r3.NAME: r3.GOOD})
        self.request = c.Request("a" * 64, "ISSUE", c.approval_id(self.task),
                                 self.task.author, None, self.task.next_id, digest)
        self.args = self.task, self.request.key, digest
        home = self.f.db.parent.parent / "receiver"
        home.mkdir(mode=0o700)
        self.db = home / "receiver.sqlite3"
        self.db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(rh.RECEIVER_DDL)
        self.config = home / "receiver.json"
        self.policy = {
            "version": 2, "ready_timeout_ms": 8000, "send_timeout_ms": 10000,
            "confirm_timeout_ms": 6000, "lanes": [asdict(LANE)],
            "mapping": [{
                "task_hash": self.request.task_hash, "author": self.task.author,
                "next_id": self.task.next_id, "dot": "3", "folder": "AP100/demo/2",
                "title": "Review Three", "expires": int(self.task.deadline),
            }],
        }
        r3.private_file(self.config, json.dumps(self.policy).encode("utf-8"))
        self.port = LocalPort()
        self.revocations = []

    def clock(self):
        clock = Clock()
        for module in (c, rh):
            override = patch.object(module, "time", clock)
            override.start()
            self.addCleanup(override.stop)
        return clock

    def reopen(self):
        self.f.receiver = rh.ReceiverHost(self.config, self.db, self.port)
        return c.SQLiteCoordinator(self.f.db.parent, receiver=self.f.receiver)

    def intents(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT request_key,state,message_id FROM intents").fetchall()

    def receipts(self):
        with closing(sqlite3.connect(self.f.db.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT rowid,request_key,status,created FROM receipts").fetchall()

    def audit_row(self, status):
        r = self.request
        return (r.key, r.kind, r.task_hash, r.author, r.code, r.next_id, r.digest, status)

    def pending(self):
        self.port.deliver = lambda: rh.Pending(MESSAGE)
        queue = self.reopen()
        self.assertIs(queue.issue(*self.args), False)
        self.assertIs(queue.pending(*self.args), True)
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.intents()[0][:2], (self.request.key, "PENDING"))
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])
        return queue

    def assert_accepted_once(self, queue):
        self.assertEqual(self.f.audit(), [self.audit_row("ACCEPTED")])
        self.assertEqual(self.intents(), [(self.request.key, "CONFIRMED", MESSAGE)])
        first = self.receipts()
        self.assertEqual(len(first), 1)
        for current in (queue, self.reopen()):
            self.assertIs(current.issue(*self.args), False)
            self.assertIs(current.pending(*self.args), False)
            self.assertIs(current.reconcile(*self.args), False)
        self.assertIsNone(self.f.receiver(self.request))
        self.assertIsNone(self.f.receiver.reconcile(self.request))
        self.assertEqual(self.receipts(), first)
        self.assertEqual(self.f.audit(), [self.audit_row("ACCEPTED")])
        self.assertEqual(self.intents(), [(self.request.key, "CONFIRMED", MESSAGE)])

    def test_explicit_v2_budgets_are_strict_bounded_integers(self):
        for field in ("ready_timeout_ms", "send_timeout_ms", "confirm_timeout_ms"):
            for value in (None, True, 1.0, "1000", -1, 0, 30001, "missing"):
                with self.subTest(field=field, invalid=value):
                    config = dict(self.policy, **{field: value})
                    if value == "missing":
                        del config[field]
                    self.config.write_text(json.dumps(config), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        self.reopen()
            for value in (1, 30000):
                with self.subTest(field=field, valid=value):
                    config = dict(self.policy, **{field: value})
                    self.config.write_text(json.dumps(config), encoding="utf-8")
                    self.reopen()
        self.assertEqual(self.port.probes, [])

    def test_virtual_four_second_probe_and_eight_second_send_then_replay(self):
        clock = self.clock()
        seen = []

        def observe(seconds, result):
            seen.append((self.f.audit(), self.intents()))
            clock.advance(seconds)
            return result

        self.port.probe = lambda: observe(4, READY)
        self.port.deliver = lambda: observe(8, DELIVERED)
        queue = self.reopen()
        self.assertIs(queue.issue(*self.args), True)
        self.assertEqual(seen, [([self.audit_row(None)],
                                 [(self.request.key, "INTENT", None)])] * 2)
        self.assert_accepted_once(queue)
        self.assertEqual(self.port.probes, [LANE])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])

    def test_send_times_out_while_in_flight_then_late_success_stays_hold(self):
        self.policy["send_timeout_ms"] = 200
        self.config.write_text(json.dumps(self.policy), encoding="utf-8")
        release, returned = threading.Event(), threading.Event()
        workers, starts = [], []

        def blocked():
            workers.append(threading.current_thread())
            starts.append(time.monotonic())
            release.wait(5)
            returned.set()
            return DELIVERED

        self.port.deliver = blocked
        self.reopen()
        r3.private_file(self.f.gate, b"RUN\n")
        self.f.start("3")
        self.f.finish("3")
        statuses = ("HOLD", "WAITING", "WAITING")
        try:
            held = self.f.sweep(2, statuses)
            self.assertEqual(held["3"]["code"], "DISPATCH_UNCERTAIN")
            self.assertEqual(self.port.sends, [(LANE, TEXT)])
            elapsed = time.monotonic() - starts[0]
            self.assertGreaterEqual(elapsed, 0.15)
            self.assertLess(elapsed, 2.0)
            self.assertFalse(returned.is_set())
        finally:
            release.set()
            for thread in workers:
                if thread is not threading.current_thread():
                    thread.join(2)
        self.assertTrue(returned.is_set())
        self.assertFalse(any(thread.is_alive() for thread in workers))
        audit = self.f.audit()
        issue, = [row for row in audit if row[1] == "ISSUE"]
        self.assertEqual(issue[1:], self.audit_row(None)[1:])
        self.assertTrue(all(row[-1] is None for row in audit))
        self.assertEqual(self.intents(), [(issue[0], "INTENT", None)])
        queue = self.reopen()
        self.assertEqual(self.f.sweep(2, statuses), held)
        self.assertIs(queue.issue(self.task, issue[0], issue[6]), False)
        self.assertIs(queue.reconcile(self.task, issue[0], issue[6]), False)
        self.assertEqual(self.f.audit(), audit)
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])
        self.assertEqual(len(self.f.checked), 1)

    def test_reentrant_host_cannot_extend_the_original_send_budget(self):
        self.policy.update(ready_timeout_ms=3000, send_timeout_ms=800, confirm_timeout_ms=3000)
        self.config.write_text(json.dumps(self.policy), encoding="utf-8")
        clock = self.clock()
        queue = self.reopen()
        other = rh.ReceiverHost(self.config, self.db, self.port)
        overlap, workers = [], []

        def deliver():
            workers.append(threading.current_thread())
            if len(self.port.sends) == 1:  # no unbounded recursion if dedup fails
                overlap.append(other(self.request))
                # After the original send deadline, but still inside the longer
                # readiness window a re-entrant host must not install.
                clock.advance(1.2)
            return DELIVERED

        self.port.deliver = deliver
        try:
            self.assertIs(queue.issue(*self.args), False)
        finally:
            for thread in workers:
                if thread is not threading.current_thread():
                    thread.join(2)
        self.assertFalse(any(thread.is_alive() for thread in workers))
        self.assertEqual(overlap, [None])
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.intents(), [(self.request.key, "INTENT", None)])
        restarted = self.reopen()
        self.assertIs(restarted.issue(*self.args), False)
        self.assertIs(restarted.reconcile(*self.args), False)
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.port.probes, [LANE])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])

    def test_unknown_send_does_not_open_a_confirmation_path(self):
        self.port.deliver = lambda: rh.Delivery(False, None, "unknown")
        self.assertIs(self.reopen().issue(*self.args), False)
        queue = self.reopen()
        self.assertIs(queue.pending(*self.args), False)
        self.assertIs(queue.reconcile(*self.args), False)
        self.assertIs(queue.issue(*self.args), False)
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.intents(), [(self.request.key, "INTENT", None)])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])

    def test_only_exact_request_can_confirm_after_delay(self):
        clock = self.clock()
        queue = self.pending()
        clock.advance(3)
        during = []

        def prove(request):
            intent, = self.intents()
            during.append((intent[:2], self.receipts()))
            return rh.Confirmation(request, MESSAGE)

        self.port.proof = prove
        for key, digest in (("b" * 64, self.request.digest), (self.request.key, "c" * 64)):
            with self.subTest(key=key):
                self.assertIs(queue.reconcile(self.task, key, digest), False)
        self.assertEqual(self.port.checks, [])
        self.assertIs(queue.issue(*self.args), False)
        self.assertIs(queue.reconcile(*self.args), True)
        self.assert_accepted_once(queue)
        self.assertEqual(during, [((self.request.key, "CHECKING"), [])])
        self.assertEqual(self.port.probes, [LANE])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [(self.request, LANE, TEXT, MESSAGE)])

    def test_restart_reopens_both_databases_and_uses_only_confirmation(self):
        self.pending()
        original = self.port
        self.port = LocalPort()
        queue = self.reopen()
        self.assertIs(queue.pending(*self.args), True)
        self.assertIs(queue.issue(*self.args), False)
        self.assertIs(queue.reconcile(*self.args), True)
        self.assert_accepted_once(queue)
        self.assertEqual(original.sends, [(LANE, TEXT)])
        self.assertEqual(original.checks, [])
        self.assertEqual(self.port.probes, [])
        self.assertEqual(self.port.sends, [])
        self.assertEqual(self.port.checks, [(self.request, LANE, TEXT, MESSAGE)])

    def test_confirmation_budget_does_not_restart_with_process(self):
        clock = self.clock()
        self.pending()
        clock.advance(self.policy["confirm_timeout_ms"] / 1000 + 1)
        queue = self.reopen()
        self.assertIs(queue.pending(*self.args), False)
        self.assertIs(queue.reconcile(*self.args), False)
        self.assertIs(queue.issue(*self.args), False)
        self.assertIsNone(self.f.receiver.reconcile(self.request))
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(self.port.checks, [])

    def check_rejected_proof(self, proof):
        queue = self.pending()
        self.port.proof = proof
        self.assertIs(queue.reconcile(*self.args), False)
        self.assertEqual(self.port.checks, [(self.request, LANE, TEXT, MESSAGE)])
        # A later valid proof cannot turn an uncertain check into another try.
        self.port.proof = lambda r: rh.Confirmation(r, MESSAGE)
        restarted = self.reopen()
        self.assertIs(restarted.pending(*self.args), False)
        self.assertIs(restarted.reconcile(*self.args), False)
        self.assertIsNone(self.f.receiver.reconcile(self.request))
        self.assertIs(restarted.issue(*self.args), False)
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.intents()[0][:2], (self.request.key, "CHECKING"))
        self.assertEqual(self.port.sends, [(LANE, TEXT)])
        self.assertEqual(len(self.port.checks), 1)

    def test_missing_confirmation_is_not_polled(self):
        self.check_rejected_proof(lambda r: None)

    def test_failure_after_starting_confirmation_is_not_replayed(self):
        def lost(request):
            raise OSError("confirmation unavailable")

        self.check_rejected_proof(lost)

    def test_other_digest_is_not_proof_for_this_key(self):
        self.check_rejected_proof(lambda r: rh.Confirmation(replace(r, digest="c" * 64), MESSAGE))

    def test_other_message_is_not_proof_for_this_request(self):
        self.check_rejected_proof(lambda r: rh.Confirmation(r, "different-message"))

    def test_proof_arriving_after_confirm_deadline_is_not_accepted(self):
        clock = self.clock()

        def late(request):
            clock.advance(self.policy["confirm_timeout_ms"] / 1000 + 1)
            return rh.Confirmation(request, MESSAGE)

        self.check_rejected_proof(late)

    def revoke(self, result):
        # A separate writer commits while the external call is still running.
        # Assert outside callbacks, since fail-closed code can swallow exceptions.
        with closing(sqlite3.connect(self.f.db, isolation_level=None, timeout=0.25)) as db:
            changed = db.execute("DELETE FROM approvals WHERE task_hash=?",
                                 (self.request.task_hash,)).rowcount
            self.revocations.append(changed)
        return result

    def assert_revoked(self):
        self.assertEqual(self.revocations, [1])
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        restarted = self.reopen()
        self.assertIs(restarted.issue(*self.args), False)
        self.assertIs(restarted.reconcile(*self.args), False)
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.port.sends, [(LANE, TEXT)])

    def test_revocation_during_send_blocks_receipt_even_with_delivery(self):
        self.port.deliver = lambda: self.revoke(DELIVERED)
        self.assertIs(self.reopen().issue(*self.args), False)
        self.assert_revoked()
        self.assertEqual(self.port.checks, [])

    def test_restoring_identical_grant_cannot_hide_a_mid_send_revocation(self):
        def restore():
            self.revoke(None)
            with closing(sqlite3.connect(self.f.db, isolation_level=None)) as db:
                db.execute("INSERT INTO approvals VALUES(?,?,?,?)",
                           (self.request.task_hash, c.PROFILE, self.task.next_id,
                            int(self.task.deadline)))
            return DELIVERED

        self.port.deliver = restore
        self.assertIs(self.reopen().issue(*self.args), False)
        with closing(sqlite3.connect(self.f.db)) as db:
            self.assertEqual(db.execute("SELECT profile,next_id,expires FROM approvals "
                                        "WHERE task_hash=?", (self.request.task_hash,)).fetchall(),
                             [(c.PROFILE, self.task.next_id, int(self.task.deadline))])
        self.assert_revoked()

    def test_revocation_during_confirmation_blocks_receipt_too(self):
        queue = self.pending()
        self.port.proof = lambda r: self.revoke(rh.Confirmation(r, MESSAGE))
        self.assertIs(queue.reconcile(*self.args), False)
        self.assert_revoked()
        self.assertEqual(self.port.checks, [(self.request, LANE, TEXT, MESSAGE)])

    def refuse_probe(self, **changes):
        self.port.probe = lambda: replace(READY, **changes)
        queue = self.reopen()
        self.assertIs(queue.issue(*self.args), False)
        self.assertEqual(self.intents(), [(self.request.key, "INTENT", None)])
        self.port.probe = lambda: READY
        restarted = self.reopen()
        self.assertIs(restarted.issue(*self.args), False)
        self.assertIs(restarted.reconcile(*self.args), False)
        self.assertIsNone(self.f.receiver(self.request))
        self.assertEqual(self.f.audit(), [self.audit_row(None)])
        self.assertEqual(self.port.probes, [LANE])
        self.assertEqual(self.port.sends, [])
        self.assertEqual(self.port.checks, [])

    def test_busy_chat(self):
        self.refuse_probe(busy=True)

    def test_foreign_draft_even_when_input_looks_empty(self):
        self.refuse_probe(has_draft=True)

    def test_nonempty_input_even_without_draft_flag(self):
        self.refuse_probe(input_empty=False)

    def test_wrong_dot(self):
        self.refuse_probe(dot="4")

    def test_wrong_window(self):
        self.refuse_probe(window="another")

    def test_wrong_chat(self):
        self.refuse_probe(chat_title="another")

    def test_wrong_plugin(self):
        self.refuse_probe(plugin="another")


if __name__ == "__main__":
    unittest.main()
