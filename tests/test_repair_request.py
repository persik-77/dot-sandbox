"""Offline A016 clock regressions. Real SQLite; no external action or UI."""
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace
import unittest

from autopilot import db_schema, task_journal, stage_attempts, action_reservations, task_ownership
from autopilot.contracts import ConflictError, State, digest, new_id


class ReceiptClock(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(db_schema.connect(":memory:")))
        with task_journal.transaction(self.db):
            db_schema.create_schema(self.db)
        task_journal.create_task(self.db, "task", "fixture", {}, 1)
        with task_journal.transaction(self.db):
            self.db.execute("INSERT INTO stages VALUES('task','one','{}')")
            self.attempt = stage_attempts.begin_attempt(self.db, "task", "one", {}, 5)
            self.log("ATTEMPT_OPENED", {"attempt_id": self.attempt}, 5)
        self.data = digest("input")
        self.result = digest("independent receipt")

    def log(self, kind, payload, now):
        return task_journal.append_event(self.db, "task", kind, payload, now)

    def book(self, action="send", created=0):
        with task_journal.transaction(self.db):
            key, fresh = action_reservations.reserve(self.db, self.attempt, action, self.data, 10)
            self.assertIs(fresh, True)
            self.log("RESERVED", {"request_id": key}, 10)
            # Legacy storage fixture: keep the original reservation in A014.
            self.db.execute("UPDATE requests SET created_ms=? WHERE request_id=?",
                            (created, key))
        return key

    def ack(self, key, now):
        action_reservations.acknowledge(self.db, key, self.data, self.result, now)

    def test_zero_origin_binds_reservation_and_survives_equality_and_old_replay(self):
        key = self.book()
        before = action_reservations.lookup(self.db, key)
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            self.ack(key, 9)
        self.assertEqual(action_reservations.lookup(self.db, key), before)
        with task_journal.transaction(self.db):
            self.ack(key, 10)
            self.log("ACKNOWLEDGED", {"request_id": key}, 10)
        changes = self.db.total_changes
        with task_journal.transaction(self.db):
            self.ack(key, 0)
            self.assertEqual(action_reservations.reserve(self.db, self.attempt, "send", self.data, 0),
                             (key, False))
            self.assertEqual(action_reservations.audit_request(self.db, key), {
                **before, "status": "ACKNOWLEDGED", "result_digest": self.result,
            })
        self.assertEqual(self.db.total_changes, changes)

    def test_independent_late_receipt_after_closure_does_not_move_creation(self):
        key = self.book()
        with task_journal.transaction(self.db):
            stage_attempts.finish_attempt(self.db, self.attempt, "UNKNOWN", 11)
            self.ack(key, 21)
            self.log("ACKNOWLEDGED", {"request_id": key}, 21)
        with task_journal.transaction(self.db):
            self.ack(key, 2)
            row = action_reservations.audit_request(self.db, key)
        self.assertEqual((row["created_ms"], row["updated_ms"]), (0, 21))

    def test_wrong_input_or_result_never_claims_an_existing_reservation(self):
        key = self.book()
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, key, digest("other"), self.result, 20)
        with task_journal.transaction(self.db):
            self.ack(key, 20)
        saved = action_reservations.lookup(self.db, key)
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, key, self.data, digest("different"), 21)
        self.assertEqual(action_reservations.lookup(self.db, key), saved)

    def test_legacy_clocks_never_apply_to_issue_or_nearby_actions(self):
        for action in ("ISSUE", "Send", "send ", "execute", "handoff_stage"):
            with self.subTest(action=action):
                key = self.book(action)
                with self.assertRaises(ConflictError), task_journal.transaction(self.db):
                    self.ack(key, 20)
                with self.assertRaises(ConflictError), task_journal.transaction(self.db):
                    action_reservations.reserve(self.db, self.attempt, action, self.data, 20)
                self.assertEqual(action_reservations.lookup(self.db, key)["status"], "INTENT")

    def test_nonzero_clock_corruption_and_wrong_attempt_window_fail_closed(self):
        key = self.book()
        before = action_reservations.lookup(self.db, key)
        for sql in (
            "UPDATE requests SET created_ms=4",
            "UPDATE requests SET created_ms=6",
            "UPDATE requests SET updated_ms=11",
            "UPDATE attempts SET started_ms=6",
            "UPDATE attempts SET started_ms=-1",
            "UPDATE attempts SET ended_ms=10",
            "UPDATE attempts SET status='FAILED',ended_ms=9",
            "UPDATE attempts SET status='FAILED',ended_ms=NULL",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ConflictError), task_journal.transaction(self.db):
                    self.db.execute(sql)
                    self.ack(key, 20)
                self.assertEqual(action_reservations.lookup(self.db, key), before)

    def test_missing_ambiguous_or_unrelated_evidence_is_not_a_clock(self):
        key = self.book()
        for kind, body in (
            ("RESERVED", {"request_id": key}),
            ("RESERVED", {"request_id": key, "extra": 1}),
            ("ISSUE_RESERVED", {"request_id": key}),
            ("ATTEMPT_OPENED", {"attempt_id": self.attempt}),
            ("ACKNOWLEDGED", {"request_id": key}),
        ):
            with self.subTest(kind=kind, payload=body):
                with self.assertRaises(ConflictError), task_journal.transaction(self.db):
                    self.log(kind, body, 10)
                    self.ack(key, 20)
        for sql in (
            "DELETE FROM events WHERE kind='RESERVED'",
            "UPDATE events SET at_ms=8 WHERE kind='RESERVED'",
            "UPDATE events SET kind='OTHER' WHERE kind='ATTEMPT_OPENED'",
            "UPDATE events SET payload_json='{}' WHERE kind='RESERVED'",
            "UPDATE events SET payload_json='not-json' WHERE kind='RESERVED'",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ConflictError), task_journal.transaction(self.db):
                    self.db.execute(sql)
                    self.ack(key, 20)
        self.assertEqual(action_reservations.lookup(self.db, key)["status"], "INTENT")

    def test_opening_must_belong_to_reserving_attempt(self):
        with task_journal.transaction(self.db):
            self.log("ATTEMPT_OPENED", {"attempt_id": new_id()}, 7)
        key = self.book()
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            self.ack(key, 20)

    def test_rewritten_reservation_during_ack_rolls_back_both_records(self):
        key = self.book()
        events = task_journal.history(self.db, "task")
        self.db.execute("CREATE TEMP TRIGGER changed AFTER UPDATE OF status ON requests "
                        "BEGIN UPDATE events SET at_ms=9 WHERE kind='RESERVED'; END")
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            self.ack(key, 20)
        self.assertEqual(action_reservations.lookup(self.db, key)["status"], "INTENT")
        self.assertEqual(task_journal.history(self.db, "task"), events)

    def test_damaged_ack_event_cannot_pass_as_a_read_only_replay(self):
        key = self.book()
        with task_journal.transaction(self.db):
            self.ack(key, 12)
            self.log("ACKNOWLEDGED", {"request_id": key}, 12)
        self.db.execute("UPDATE events SET at_ms=9 WHERE kind='ACKNOWLEDGED'")
        before = self.db.total_changes
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            self.ack(key, 0)
        self.assertEqual(self.db.total_changes, before)


class PilotAudit(unittest.TestCase):
    """Exercise the actual pilot clock consumer with an inert RUNNING journal."""

    def setUp(self):
        from watcher import live

        self.live = live
        self.db = db = self.enterContext(closing(db_schema.connect(":memory:")))
        db.row_factory = None  # The pilot uses tuples, not sqlite3.Row.
        with task_journal.transaction(db):
            db_schema.create_schema(db)
        task_journal.create_task(db, "pilot", "fixture", {}, 1)
        answer = sha256(b"synthetic").hexdigest()
        self.cfg = SimpleNamespace(tasks=(SimpleNamespace(challenge_sha256=answer),))
        self.data, self.receipt = digest("input"), digest("receipt")
        with task_journal.transaction(db):
            self.fence = task_ownership.claim(db, "pilot", "fixture", "chat", "work", 2, 100)
            self.version = 0
            self.move(State.ANALYZING, 3)
            self.move(State.PLANNING, 4)
            first = self.open_stage("first", 5)
            self.move(State.VERIFYING, 9, writers_stopped=True, frozen=True)
            stage_attempts.finish_attempt(db, first, "SUCCEEDED", 10)
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?)",
                       (first, "answer", sha256(answer.encode("ascii")).hexdigest(), live._RESULT))
            task_journal.append_event(db, "pilot", "CHECKED", {
                "attempt_id": first, "check_id": "first.sha256",
                "evidence_digest": digest("fixture"),
            }, 10)
            second = self.open_stage("second", 11)
            self.key, fresh = action_reservations.reserve(db, second, "ISSUE", self.data, 15)
            self.assertIs(fresh, True)
            task_journal.append_event(db, "pilot", "ISSUE_RESERVED", {
                "request_id": self.key, "input_digest": self.data,
            }, 16)
            live._audit_cycle(db, self.cfg, "pilot")

    def move(self, target, at, **facts):
        self.version = task_journal.transition_locked(
            self.db, self.fence, self.version, target, facts, at)

    def open_stage(self, name, at):
        db = self.db
        db.execute("INSERT INTO stages VALUES('pilot',?,'{}')", (name,))
        self.move(State.PREPARING, at, next_stage_ready=True,
                  approval_required=True, approved=True)
        binding = {"task_id": "pilot", "stage_id": name}
        attempt = stage_attempts.begin_attempt(db, "pilot", name, binding, at + 1)
        task_journal.append_event(db, "pilot", "ATTEMPT_OPENED", {"attempt_id": attempt}, at + 2)
        self.move(State.RUNNING, at + 3, approval_required=True, approved=True)
        return attempt

    def ack(self, at):
        action_reservations.acknowledge(self.db, self.key, self.data, self.receipt, at)
        task_journal.append_event(self.db, "pilot", "ISSUE_CONFIRMED", {
            "request_id": self.key, "receipt_digest": self.receipt,
        }, 19)
        self.live._audit_cycle(self.db, self.cfg, "pilot")

    def test_pilot_rejects_bad_intent_before_and_after_first_receipt(self):
        for changes in ("created_ms=0", "created_ms=11,updated_ms=11",
                        "updated_ms=16", "created_ms=17,updated_ms=17"):
            with self.subTest(change=changes):
                with self.assertRaises(ValueError), task_journal.transaction(self.db):
                    self.db.execute("UPDATE requests SET " + changes)
                    self.live._audit_cycle(self.db, self.cfg, "pilot")
        with self.assertRaises(ValueError), task_journal.transaction(self.db):
            self.ack(15)  # after creation but before the ISSUE_RESERVED event
        self.assertEqual(action_reservations.lookup(self.db, self.key)["status"], "INTENT")
        self.assertNotIn("ISSUE_CONFIRMED", [e.kind for e in task_journal.history(self.db, "pilot")])
        with task_journal.transaction(self.db):
            self.ack(16)
        with self.assertRaises(ValueError), task_journal.transaction(self.db):
            self.db.execute("UPDATE requests SET updated_ms=20")
            self.live._audit_cycle(self.db, self.cfg, "pilot")
        with task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, self.key, self.data, self.receipt, 0)
            self.live._audit_cycle(self.db, self.cfg, "pilot")
        self.assertEqual(action_reservations.lookup(self.db, self.key)["updated_ms"], 16)
        self.assertEqual([e.kind for e in task_journal.history(self.db, "pilot")].count(
            "ISSUE_CONFIRMED"), 1)
