"""A053–064 adversarial restart scenarios with local SQLite and synthetic evidence."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from autopilot import db_schema, db_migrations, task_journal, stage_attempts, action_reservations, task_ownership, direct_config
from autopilot.contracts import ConflictError, PolicyError, State, canonical_json, digest
from autopilot.runtime46 import Meter, Supervisor, control


TASK = "task"
BOUND = Meter(2, 100, 200)
ACTUAL = Meter(1, 10, 20)
READY = dict(available=True, frozen=True, writers_stopped=True)
FIRST = {
    "stage_id": "first", "goal": "Check result", "dependencies": [],
    "allowed_paths": ["safe.py"], "expected_results": ["a patch"],
    "required_checks": ["regression"], "completion_criteria": ["passes"],
    "approval_required": False, "max_attempts": 2,
}
SECOND = FIRST | {"stage_id": "second", "dependencies": ["first"]}


class RestartAccounting(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir="."))
        self.path = Path(directory) / "accounting.sqlite"
        self.connect()
        task_journal.create_task(self.db, TASK, "demo", direct_config.validate_config({"limits": {"time_s": 100}}), 0)
        with task_journal.transaction(self.db):
            self.owner = task_ownership.claim(self.db, TASK, "unit", "chat", "copy", 0, 500_000)
        self.version = 0

    def connect(self):
        self.db = self.enterContext(closing(db_schema.connect(self.path)))
        db_migrations.migrate(self.db)

    def restart(self):
        self.db.close()
        self.connect()
        self.version = self.db.execute("SELECT version FROM tasks").fetchone()[0]

    @property
    def runtime(self):
        return Supervisor(self.db, self.owner, self.version)

    def move(self, state, at, **facts):
        self.version = task_journal.transition(self.db, self.owner, self.version, state, facts, at)

    def begin(self, spec, at, plan=None):
        binding = dict(task_id=TASK, stage_id=spec["stage_id"], stage_digest=digest(spec),
                       plan_digest=plan or self.plan, chat_key="chat", workspace_key="copy")
        with task_journal.transaction(self.db):
            self.aid = stage_attempts.begin_attempt(self.db, TASK, spec["stage_id"], binding, at)
            self.prepared_digest = digest(binding | {"attempt_id": self.aid})
            task_journal.append_event(self.db, TASK, "ATTEMPT_OPENED", {"attempt_id": self.aid}, at)

    def prepare(self, spec=FIRST):
        self.move(State.ANALYZING, 1)
        self.move(State.PLANNING, 2)
        stages = [FIRST, SECOND]
        self.plan = digest({"version": 1, "task_id": TASK, "stages": stages})
        for row in stages:
            self.db.execute("INSERT INTO stages VALUES(?,?,?)",
                            (TASK, row["stage_id"], canonical_json(row)))
        self.move(State.PREPARING, 3, approval_required=False)
        self.begin(spec, 4)

    def book(self):
        self.prepare()
        self.move(State.RUNNING, 5, approval_required=False)
        ref = self.runtime.reserve(digest("input"), BOUND, now_ms=6)
        self.receipt = ref | {"result_digest": digest("patch")}

    def ack(self):
        self.version = self.runtime.reconcile(self.receipt, ACTUAL, now_ms=7, **READY)

    def close_attempt(self, status, at):
        with task_journal.transaction(self.db):
            stage_attempts.finish_attempt(self.db, self.aid, status, at)

    def advance(self, status, stage, *, end=10, plan=None):
        self.close_attempt(status, end)
        self.move(State.PREPARING, 11, approval_required=False,
                  **({"retry_authorized": True} if stage == FIRST else {"next_stage_ready": True}))
        self.begin(stage, 12, plan)
        self.move(State.RUNNING, 13, approval_required=False)

    def reject_booking(self, exception, *, existing=1, **options):
        before = list(map(tuple, self.db.execute("SELECT * FROM budgets ORDER BY metric")))
        with self.assertRaises(exception):
            self.runtime.reserve(digest("next"), BOUND, now_ms=14, **options)
        self.assertEqual(list(map(tuple, self.db.execute("SELECT * FROM budgets ORDER BY metric"))),
                         before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], existing)
        self.assertFalse(self.db.in_transaction)

    def break_edge(self):
        self.db.execute("""CREATE TEMP TRIGGER fail_edge BEFORE INSERT ON events
            WHEN NEW.kind = 'STATE_CHANGED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")

    def test_expired_paused_queue_stays_paused_and_can_be_cancelled(self):
        self.move(State.PAUSED, 1)
        self.restart()
        with self.assertRaises(PolicyError):
            control(self.db, self.owner, self.version, "resume", now_ms=100_000)
        self.assertEqual(control(self.db, self.owner, self.version, "cancel", now_ms=100_001), 2)

    def test_interrupted_queue_resume_keeps_original_deadline(self):
        self.move(State.PAUSED, 1)
        self.move(State.RECOVERING, 99_999)
        self.restart()
        with self.assertRaises(PolicyError):
            control(self.db, self.owner, self.version, "resume", now_ms=100_000)

    def test_prior_decision_is_not_an_empty_queue(self):
        self.move(State.PAUSED, 1)
        self.db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?)",
                        (TASK, "d", "plan", digest("old"), "DENIED", 1))
        with self.assertRaises(PolicyError):
            control(self.db, self.owner, self.version, "resume", now_ms=2)

    def test_dependency_must_have_finished_successfully(self):
        self.prepare(SECOND)
        self.move(State.RUNNING, 5, approval_required=False)
        self.reject_booking(PolicyError, existing=0)

    def test_failed_dependency_cannot_be_declared_ready(self):
        self.book()
        self.ack()
        self.advance("FAILED", SECOND)
        self.restart()
        self.reject_booking(PolicyError)

    def test_valid_dependency_keeps_cumulative_budget(self):
        self.book()
        self.ack()
        self.advance("SUCCEEDED", SECOND)
        self.restart()
        ref = self.runtime.reserve(digest("next"), BOUND, now_ms=14)
        self.assertEqual(ref["stage_id"], "second")
        self.assertEqual(self.runtime.inspect(now_ms=15)["reserved"]["tool_calls"], 4)

    def test_second_opening_in_one_preparation_is_not_a_retry(self):
        self.prepare()
        self.close_attempt("FAILED", 5)
        self.begin(FIRST, 6)
        self.move(State.RUNNING, 7, approval_required=False)
        self.reject_booking(ConflictError, existing=0)

    def test_lost_verification_edge_cannot_authorize_another_attempt(self):
        self.book()
        self.break_edge()
        with self.assertRaises(sqlite3.IntegrityError):
            self.ack()
        self.restart()
        self.assertEqual(action_reservations.lookup(self.db, self.receipt["request_id"])["status"], "ACKNOWLEDGED")
        self.close_attempt("FAILED", 8)
        self.begin(FIRST, 9)  # a new attempt injected while still RUNNING
        self.reject_booking(ConflictError)

    def test_retry_cannot_switch_plan_digest(self):
        self.book()
        self.ack()
        self.advance("FAILED", FIRST, plan=digest("another plan"))
        self.reject_booking(ConflictError)

    def test_supplied_approval_cannot_name_another_plan(self):
        self.prepare()
        self.move(State.RUNNING, 5, approval_required=False)
        self.reject_booking(PolicyError, existing=0, approved_plan_digest=digest("stale"))

    def test_last_sample_must_fit_the_previous_attempt(self):
        self.book()
        self.ack()
        self.runtime.observe(ACTUAL, now_ms=9)
        self.advance("FAILED", FIRST, end=8)
        self.reject_booking(ConflictError)

    def test_failed_hold_edge_cannot_erase_an_overrun_on_retry(self):
        self.book()
        self.ack()
        self.break_edge()
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.observe(Meter(3, 10, 20), now_ms=8)
        self.restart()
        self.assertEqual(self.runtime.inspect(now_ms=9)["last_checkpoint"], "overrun")
        self.advance("FAILED", FIRST)
        self.reject_booking(PolicyError)

    def test_missing_ack_and_meter_require_input_and_keep_the_hard_stop(self):
        self.book()
        self.version = self.runtime.reconcile(None, None, now_ms=7, **READY)
        self.restart()
        view = self.runtime.inspect(now_ms=8)
        self.assertEqual((view["state"], view["last_checkpoint"]), ("NEEDS_INPUT", "unmeasured"))
        with self.assertRaises(PolicyError):
            self.runtime.reconcile(self.receipt, ACTUAL, now_ms=9, **READY)
        self.assertEqual(action_reservations.lookup(self.db, self.receipt["request_id"])["status"], "INTENT")

    def test_rejected_availability_proof_cannot_reset_meter_after_restart(self):
        self.book()
        self.version = self.runtime.checkpoint("quota", now_ms=7)
        with self.assertRaises(PolicyError):
            self.runtime.reconcile(self.receipt, BOUND, now_ms=8, **(READY | {"available": False}))
        self.restart()
        self.version = self.runtime.reconcile(self.receipt, ACTUAL, now_ms=9, **READY)
        view = self.runtime.inspect(now_ms=10)
        self.assertEqual((view["state"], view["last_checkpoint"]), ("PAUSED", "unmeasured"))
        self.assertFalse(view["acknowledged"])

    def test_quota_hold_without_pause_edge_still_requires_reconciliation(self):
        self.book()
        self.ack()
        self.break_edge()
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.checkpoint("quota", now_ms=8)
        self.restart()
        self.advance("FAILED", FIRST)
        self.reject_booking(PolicyError)

    def test_overrun_is_not_masked_by_invalid_progress(self):
        self.book()
        self.version = self.runtime.observe(Meter(3, 10, 20), now_ms=7, progress_digest="invalid")
        self.assertEqual(self.runtime.inspect(now_ms=8)["last_checkpoint"], "overrun")

    def test_rewritten_reservation_is_not_the_original_input(self):
        self.prepare()
        self.move(State.RUNNING, 5, approval_required=False)
        # Simulate both redundant storage records drifting together.
        source, other = digest("next"), digest("different")
        self.db.execute(f"""CREATE TEMP TRIGGER alter_booking AFTER INSERT ON events
            WHEN NEW.kind = 'R46_BOOKED' BEGIN
            UPDATE requests SET input_digest='{other}' WHERE input_digest='{source}';
            UPDATE events SET payload_json=replace(payload_json, '{source}', '{other}')
                WHERE seq=NEW.seq AND task_id=NEW.task_id;
            END""")
        self.reject_booking(ConflictError, existing=0)

    def test_rewritten_acknowledgement_is_not_the_trusted_receipt(self):
        self.book()
        source, other = self.receipt["result_digest"], digest("another patch")
        self.db.execute(f"""CREATE TEMP TRIGGER alter_ack AFTER INSERT ON events
            WHEN NEW.kind = 'R46_RECEIPT' BEGIN
            UPDATE requests SET result_digest='{other}' WHERE result_digest='{source}';
            UPDATE events SET payload_json=replace(payload_json, '{source}', '{other}')
                WHERE seq=NEW.seq AND task_id=NEW.task_id;
            END""")
        with self.assertRaises(ConflictError):
            self.ack()
        self.restart()
        self.assertFalse(self.runtime.inspect(now_ms=8)["acknowledged"])
        self.assertEqual(action_reservations.lookup(self.db, self.receipt["request_id"])["status"], "INTENT")

    def test_rewritten_hard_hold_is_not_a_recoverable_quota_pause(self):
        self.book()
        self.db.execute("""CREATE TEMP TRIGGER alter_hold AFTER INSERT ON events
            WHEN NEW.kind = 'R46_HOLD' BEGIN
            UPDATE events SET payload_json=replace(payload_json, 'overrun', 'quota')
                WHERE seq=NEW.seq AND task_id=NEW.task_id;
            END""")
        with self.assertRaises(ConflictError):
            self.runtime.observe(Meter(3, 10, 20), now_ms=7)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(action_reservations.lookup(self.db, self.receipt["request_id"])["status"], "INTENT")

    def test_preparation_quota_hold_survives_failed_pause_edge(self):
        self.prepare()
        self.break_edge()
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.checkpoint("quota", now_ms=5)
        self.restart()
        self.move(State.RUNNING, 6, approval_required=False)
        self.reject_booking(PolicyError, existing=0)

    def test_checked_preparation_resume_preserves_original_attempt(self):
        self.prepare()
        self.version = self.runtime.checkpoint("quota", now_ms=5)
        self.restart()
        self.version = self.runtime.resume_preparation(self.prepared_digest, now_ms=6, available=True)
        self.move(State.RUNNING, 7, approval_required=False)
        ref = self.runtime.reserve(digest("input"), BOUND, now_ms=8)
        self.assertEqual(ref["attempt_id"], self.aid)
