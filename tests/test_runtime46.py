"""Offline release 46: real SQLite, injected milliseconds, no agent or transport."""

from pathlib import Path
import sqlite3
import tempfile
import unittest

from autopilot import task_journal, stage_attempts, action_reservations, task_ownership
from autopilot.contracts import (
    ConflictError, ContractError, Fence, PolicyError, State, canonical_json, digest,
)
from autopilot.db_schema import connect
from autopilot.db_migrations import migrate
from autopilot.direct_config import effective_limits, validate_config
from autopilot.runtime46 import Meter, Supervisor, control


TASK = "t"
LIMIT = Meter(2, 100, 200)
ACTUAL = Meter(1, 10, 20)
INPUT = digest("input")
RESULT = digest("result")
READY = dict(available=True, frozen=True, writers_stopped=True)


class RuntimeTests(unittest.TestCase):
    def setup_task(self, *, disk=False, **limits):
        self.path = Path(":memory:")
        if disk:
            directory = tempfile.TemporaryDirectory(dir=".")
            self.addCleanup(directory.cleanup)
            self.path = Path(directory.name) / "runtime.sqlite"
        self.open_db()
        task_journal.create_task(self.db, TASK, "project", validate_config({"limits": limits}), 0)
        with task_journal.transaction(self.db):
            self.fence = task_ownership.claim(self.db, TASK, "test", "chat", "copy", 0, 10_000_000)
        self.version = 0

    def open_db(self):
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        migrate(self.db)

    def restart(self):
        self.db.close()
        self.open_db()
        self.version = self.db.execute("SELECT version FROM tasks").fetchone()[0]

    @property
    def runtime(self):
        return Supervisor(self.db, self.fence, self.version)

    @property
    def state(self):
        return self.db.execute("SELECT state FROM tasks WHERE task_id=?", (TASK,)).fetchone()[0]

    def manage(self, action, at):
        self.version = control(self.db, self.fence, self.version, action, now_ms=at)

    def enter(self, state, at, **facts):
        self.version = task_journal.transition(self.db, self.fence, self.version, state, facts, at)

    def open_attempt(self, at):
        self.binding = {
            "task_id": TASK, "stage_id": "fix", "stage_digest": digest(self.spec),
            "plan_digest": digest([self.spec]), "chat_key": "chat", "workspace_key": "copy",
        }
        with task_journal.transaction(self.db):
            aid = stage_attempts.begin_attempt(self.db, TASK, "fix", self.binding, at)
            self.binding["attempt_id"] = aid
            task_journal.append_event(self.db, TASK, "ATTEMPT_OPENED", {"attempt_id": aid}, at)

    def active(self, *, preparing=False, approval=False, max_attempts=2, **kwargs):
        self.setup_task(**kwargs)
        self.spec = {
            "stage_id": "fix", "goal": "Check the fix", "dependencies": [],
            "allowed_paths": ["safe.py"], "expected_results": ["a patch"],
            "required_checks": ["regression"], "completion_criteria": ["passes"],
            "approval_required": approval, "max_attempts": max_attempts,
        }
        self.enter(State.ANALYZING, 1)
        self.enter(State.PLANNING, 2)
        self.enter(State.PREPARING, 3, approval_required=approval, approved=approval)
        self.db.execute("INSERT INTO stages VALUES(?,?,?)", (TASK, "fix", canonical_json(self.spec)))
        self.open_attempt(4)
        if not preparing:
            self.enter(State.RUNNING, 5, approval_required=approval, approved=approval)

    def book(self, at=10):
        self.ref = self.runtime.reserve(INPUT, LIMIT, now_ms=at)
        self.receipt = {**self.ref, "result_digest": RESULT}

    def reconcile(self, at, **overrides):
        self.version = self.runtime.reconcile(
            self.receipt, ACTUAL, now_ms=at, **(READY | overrides),
        )

    def retry(self):
        with task_journal.transaction(self.db):
            stage_attempts.finish_attempt(self.db, self.ref["attempt_id"], "FAILED", 12)
        self.enter(State.PREPARING, 13, approval_required=False, retry_authorized=True)
        self.open_attempt(14)
        self.enter(State.RUNNING, 15, approval_required=False)

    def test_local_pause_resume_cancel_and_no_implicit_work(self):
        self.setup_task()
        self.manage("pause", 1)
        self.assertEqual(self.state, "PAUSED")
        self.manage("resume", 2)
        self.assertEqual((self.state, self.version), ("ANALYZING", 3))
        self.manage("cancel", 3)
        self.assertEqual((self.state, self.version), ("CANCELLED", 4))
        for action in ("resume", "pause", "cancel", "send"):
            with self.assertRaises(ContractError):
                self.manage(action, 4)
        for table in ("budgets", "requests", "attempts"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual([e.payload["to"] for e in task_journal.history(self.db, TASK)[1:]],
                         ["PAUSED", "RECOVERING", "ANALYZING", "CANCELLED"])

    def test_restart_between_resume_edges(self):
        self.setup_task(disk=True)
        self.manage("pause", 1)
        self.enter(State.RECOVERING, 2)
        self.restart()
        self.manage("resume", 3)
        self.assertEqual(self.state, "ANALYZING")

    def test_management_cannot_bypass_input_or_decision(self):
        self.setup_task()
        self.enter(State.NEEDS_INPUT, 1)
        for action in ("resume", "pause"):
            with self.assertRaises(ContractError):
                self.manage(action, 2)
        self.manage("cancel", 3)
        self.assertEqual(self.state, "CANCELLED")

    def test_stale_version_clock_or_owner(self):
        self.active()
        for version, owner, at in (
            (self.version - 1, self.fence, 6), (self.version, self.fence, 4),
            (self.version, self.fence, 10_000_000), (True, self.fence, 6),
            (self.version, Fence(TASK, "other", 2), 6),
        ):
            with self.assertRaises(ContractError):
                Supervisor(self.db, owner, version).reserve(INPUT, LIMIT, now_ms=at)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 0)

    def test_deadline_before_during_and_across_restart(self):
        self.active(time_s=1, disk=True)
        with self.assertRaises(PolicyError):
            self.book(1000)
        self.book(999)
        self.restart()
        self.version = self.runtime.observe(ACTUAL, now_ms=1000)
        info = self.runtime.inspect(now_ms=1100)
        self.assertEqual((info["deadline_ms"], info["elapsed_s"]), (1000, 1))
        self.assertEqual((info["state"], info["last_checkpoint"]), ("PAUSED", "time_exhausted"))
        with self.assertRaises(PolicyError):
            self.reconcile(1101)

    def test_exact_caps_unmeasured_and_oversized_booking(self):
        self.active(tool_calls=2, transfer_bytes=100, workspace_bytes=200)
        for ceiling in (None, Meter(None, 1, 1), Meter(True, 1, 1), Meter(1, -1, 2),
                        Meter(3, 10, 20), Meter(2, 101, 200), Meter(1, 100, 201)):
            with self.assertRaises(PolicyError):
                self.runtime.reserve(INPUT, ceiling, now_ms=9)
        self.book()
        info = self.runtime.inspect(now_ms=10)
        self.assertEqual(info["limits"], effective_limits(
            "Standard", {"tool_calls": 2, "transfer_bytes": 100, "workspace_bytes": 200},
        ))
        self.assertEqual(info["reserved"]["tool_calls"], 2)
        self.assertEqual(info["reserved"]["transfer_bytes"], 100)
        self.assertEqual(info["reserved"]["workspace_bytes"], 200)
        self.assertEqual(info["reserved"]["parallelism"], 1)

    def test_debit_not_refunded_after_retry_or_reopen(self):
        self.active(disk=True, tool_calls=3, workspace_bytes=200)
        self.book()
        self.reconcile(11)
        self.retry()
        self.restart()
        with self.assertRaises(PolicyError):
            self.book(16)
        self.runtime.reserve(INPUT, Meter(1, 100, 200), now_ms=16)
        used = self.runtime.inspect(now_ms=17)["reserved"]
        self.assertEqual((used["attempts_per_stage"], used["tool_calls"]), (2, 3))
        self.assertEqual((used["workspace_bytes"], used["transfer_bytes"]), (200, 200))

    def test_stage_attempt_limit_stricter_than_profile(self):
        self.active(max_attempts=1)
        self.book()
        self.reconcile(11)
        self.retry()
        with self.assertRaises(PolicyError):
            self.book(16)

    def test_profile_attempt_limit_stricter_than_stage(self):
        self.active(attempts_per_stage=1)
        self.book()
        self.reconcile(11)
        self.retry()
        with self.assertRaises(PolicyError):
            self.book(16)

    def test_stage_count_bound(self):
        self.active(stages=1)
        self.db.execute("INSERT INTO stages VALUES(?,?,?)", (
            TASK, "extra", canonical_json(self.spec | {"stage_id": "extra"}),
        ))
        with self.assertRaises(PolicyError):
            self.book()

    def test_missing_approval_not_replaced_by_budget(self):
        self.active(approval=True)
        with self.assertRaises(PolicyError):
            self.book()
        self.runtime.reserve(INPUT, LIMIT, now_ms=10, approved_plan_digest=self.binding["plan_digest"])

    def test_runtime_overrun_stops_and_cannot_be_cleared_by_resume(self):
        self.active()
        self.book()
        self.version = self.runtime.observe(Meter(1, 10, 201), now_ms=20)
        self.assertEqual(self.runtime.inspect(now_ms=20)["last_checkpoint"], "overrun")
        with self.assertRaises(PolicyError):
            self.manage("resume", 21)
        with self.assertRaises(PolicyError):
            self.reconcile(22)

    def test_invalid_or_regressive_meter_is_not_zero(self):
        self.active()
        self.book()
        self.runtime.observe(ACTUAL, now_ms=20)
        self.version = self.runtime.observe(Meter(0, 1, 20), now_ms=21)
        self.assertEqual(self.runtime.inspect(now_ms=21)["last_checkpoint"], "unmeasured")

    def test_heartbeat_and_replayed_outputs_do_not_renew_watchdog(self):
        self.active(disk=True)
        self.book()
        for at, marker in ((11, INPUT), (20, RESULT), (50_000, None), (60_019, INPUT)):
            self.version = self.runtime.observe(ACTUAL, now_ms=at, progress_digest=marker)
            self.assertEqual(self.state, "RUNNING")
        self.restart()
        self.version = self.runtime.observe(ACTUAL, now_ms=60_020)
        self.assertEqual(self.runtime.inspect(now_ms=60_021)["last_checkpoint"], "no_progress")

    def test_repeated_error_survives_heartbeats_not_new_results(self):
        self.active()
        self.book()
        for at in (11, 12):
            self.runtime.observe(ACTUAL, now_ms=at, error_digest=INPUT)
        self.runtime.observe(ACTUAL, now_ms=13, progress_digest=RESULT)
        for at in (14, 15):
            self.runtime.observe(ACTUAL, now_ms=at, error_digest=INPUT)
        self.runtime.observe(ACTUAL, now_ms=16)
        self.version = self.runtime.observe(ACTUAL, now_ms=17, error_digest=INPUT)
        self.assertEqual(self.runtime.inspect(now_ms=17)["last_checkpoint"], "same_error")

    def test_failure_before_intent_rolls_back_calls_and_journal(self):
        self.active()
        self.db.execute("""CREATE TEMP TRIGGER fail_before_send BEFORE INSERT ON events
            WHEN NEW.kind = 'R46_BOOKED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.book()
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT count(*) FROM budgets").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 0)
        self.assertFalse(any(e.kind == "R46_BOOKED" for e in task_journal.history(self.db, TASK)))

    def test_failure_while_preparing_resumes_same_attempt_only(self):
        self.active(preparing=True, disk=True)
        self.version = self.runtime.checkpoint("pre_send", now_ms=5)
        self.restart()
        for proof in (None, INPUT):
            with self.assertRaises(PolicyError):
                self.runtime.resume_preparation(proof, now_ms=6, available=True)
        self.version = self.runtime.resume_preparation(digest(self.binding), now_ms=6, available=True)
        self.assertEqual(self.state, "PREPARING")
        self.assertEqual(len(stage_attempts.attempt_history(self.db, TASK, "fix")), 1)
        self.assertFalse(self.runtime.inspect(now_ms=6)["reference"])

    def test_loss_after_send_reopen_lookup_only_never_resend(self):
        self.active(disk=True)
        sent = []

        def fake_send_once(ref):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(action_reservations.lookup(self.db, ref["request_id"])["status"], "INTENT")
            sent.append(dict(ref))
            raise ConnectionError("simulated lost acknowledgement")

        self.book()
        with self.assertRaises(ConnectionError):
            fake_send_once(self.ref)
        self.restart()
        self.assertEqual(self.runtime.inspect(now_ms=11)["reference"], sent[0])
        with self.assertRaises(ConflictError):
            self.runtime.reserve(INPUT, LIMIT, now_ms=11)
        for bad in (None, self.receipt | {"input_digest": RESULT},
                    self.receipt | {"task_id": "other"}, self.receipt | {"status": "PASSED"}):
            self.version = self.runtime.reconcile(bad, ACTUAL, now_ms=12, **READY)
            self.assertEqual(self.state, "NEEDS_INPUT")
        self.restart()
        self.reconcile(13)
        self.assertEqual(self.state, "VERIFYING")
        self.assertEqual(sent, [self.ref])
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 1)
        self.assertTrue(self.runtime.inspect(now_ms=14)["acknowledged"])

    def test_cancel_pending_is_terminal_even_if_reply_arrives(self):
        self.active()
        self.book()
        self.version = self.runtime.checkpoint("ack_lost", now_ms=11)
        self.manage("cancel", 12)
        with self.assertRaises(ConflictError):
            self.reconcile(13)
        self.assertEqual(self.state, "CANCELLED")
        self.assertEqual(action_reservations.lookup(self.db, self.ref["request_id"])["status"], "INTENT")

    def test_quota_requires_positive_availability_same_reservation(self):
        self.active()
        self.book()
        self.version = self.runtime.checkpoint("quota", now_ms=11)
        for bad in (False, None, 1):
            with self.assertRaises(PolicyError):
                self.reconcile(12, available=bad)
        with self.assertRaises(PolicyError):
            self.manage("resume", 12)
        self.reconcile(13)
        self.assertEqual(self.runtime.inspect(now_ms=14)["reference"], self.ref)

    def test_mcp_docker_and_process_failures_require_freeze(self):
        self.active()
        self.book()
        self.version = self.runtime.checkpoint("mcp_lost", now_ms=11)
        for missing in ("writers_stopped", "frozen", "available"):
            with self.assertRaises(PolicyError):
                self.reconcile(12, **{missing: False})
        self.reconcile(13)
        for at, failure in enumerate(("docker_stopped", "process_stopped", "authorization_lost"), 14):
            self.version = self.runtime.checkpoint(failure, now_ms=at)
            self.assertEqual(self.state, "PAUSED")
            self.reconcile(at + 1)
            self.assertEqual(self.state, "VERIFYING")

    def test_verifier_and_export_stop_never_complete_or_resend(self):
        self.active(disk=True)
        self.book()
        self.reconcile(11)
        for at, fault in ((12, "verification_failed"), (14, "export_failed")):
            self.version = self.runtime.checkpoint(fault, now_ms=at)
            self.restart()
            self.assertEqual(self.state, "PAUSED")
            with self.assertRaises(ConflictError):
                self.runtime.reserve(INPUT, LIMIT, now_ms=at)
            self.reconcile(at + 1)
            self.assertEqual(self.state, "VERIFYING")
        self.assertEqual(self.db.execute("SELECT count(*) FROM artifacts").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 1)

    def test_durable_hold_even_if_state_edge_rolls_back(self):
        self.active(disk=True)
        self.db.execute("""CREATE TEMP TRIGGER fail_edge BEFORE INSERT ON events
            WHEN NEW.kind = 'STATE_CHANGED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.checkpoint("quota", now_ms=10)
        self.restart()
        self.assertEqual(self.state, "RUNNING")
        with self.assertRaises(PolicyError):
            self.book(11)

    def test_storage_and_authority_corruption_cannot_reset_accounting(self):
        self.active()
        self.book()
        self.db.execute("UPDATE budgets SET used_value=NULL WHERE metric='tool_calls'")
        with self.assertRaises(ConflictError):
            self.reconcile(11)
        self.db.execute("UPDATE budgets SET used_value=2 WHERE metric='tool_calls'")
        self.db.execute("UPDATE owners SET workspace_key='foreign'")
        with self.assertRaises(ConflictError):
            self.reconcile(12)
        self.assertEqual(self.state, "RUNNING")

    def test_earlier_or_foreign_intent_blocks_new_reservation(self):
        self.active()
        with task_journal.transaction(self.db):
            action_reservations.reserve(self.db, self.binding["attempt_id"], "handoff_stage", INPUT, 8)
        with self.assertRaises(ConflictError):
            self.book()
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 1)

    def test_existing_preparation_can_resume_after_manual_pause(self):
        self.active(preparing=True)
        self.manage("pause", 5)
        with self.assertRaises(PolicyError):
            self.manage("resume", 6)
        self.version = self.runtime.resume_preparation(digest(self.binding), now_ms=7, available=True)
        self.assertEqual(self.state, "PREPARING")
        self.assertEqual(self.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 1)

    def test_second_connection_cannot_use_stale_new_booking(self):
        self.active(disk=True)
        other = connect(self.path)
        self.addCleanup(other.close)
        stale = Supervisor(other, self.fence, self.version)
        self.book()
        with self.assertRaises(ConflictError):
            stale.reserve(INPUT, LIMIT, now_ms=11)
        self.assertEqual(stale.inspect(now_ms=12)["reference"], self.ref)
        self.manage("cancel", 13)
        with self.assertRaises(ConflictError):
            stale.reconcile(self.receipt, ACTUAL, now_ms=14, **READY)
        self.assertEqual(self.state, "CANCELLED")

    def test_expired_owner_reconciliation_keeps_original_request(self):
        self.active()
        self.book()
        old = self.runtime
        with task_journal.transaction(self.db):
            task_ownership.renew(self.db, self.fence, 11, 1)
        with task_journal.transaction(self.db):
            task_ownership.release_reconciled(
                self.db, self.fence, 12, observed_expiry_ms=12,
                verify_stopped=lambda f, e: f == self.fence and e == 12,
                append_event=task_journal.append_event,
            )
            self.fence = task_ownership.claim(self.db, TASK, "successor", "chat", "copy", 12, 1000)
        with self.assertRaises(ConflictError):
            old.observe(ACTUAL, now_ms=13)
        with self.assertRaises(ConflictError):
            self.runtime.reserve(INPUT, LIMIT, now_ms=13)
        self.reconcile(14)
        self.assertEqual(self.runtime.inspect(now_ms=14)["reference"], self.ref)

    def test_unknown_outcome_without_freeze_proof_is_not_a_retry(self):
        self.active()
        self.book()
        self.version = self.runtime.reconcile(
            None, ACTUAL, now_ms=11, available=False, writers_stopped=False, frozen=False,
        )
        self.assertEqual(self.state, "NEEDS_INPUT")
        self.assertFalse(self.runtime.inspect(now_ms=12)["acknowledged"])
        with self.assertRaises(ContractError):
            self.manage("resume", 12)

    def test_receipt_commit_survives_interrupted_state_change(self):
        self.active(disk=True)
        self.book()
        self.db.execute("""CREATE TEMP TRIGGER fail_verify_edge BEFORE INSERT ON events
            WHEN NEW.kind = 'STATE_CHANGED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.reconcile(11)
        self.restart()
        self.assertTrue(self.runtime.inspect(now_ms=12)["acknowledged"])
        with self.assertRaises(ConflictError):
            self.book(13)
        self.reconcile(14)
        self.assertEqual(self.state, "VERIFYING")
        self.assertEqual(sum(e.kind == "R46_RECEIPT" for e in task_journal.history(self.db, TASK)), 1)

    def test_no_idle_work_required_on_quota_pause_but_wall_clock_continues(self):
        self.active()
        self.book()
        self.version = self.runtime.checkpoint("quota", now_ms=11)
        self.reconcile(90_000)
        self.assertEqual(self.state, "VERIFYING")
        self.assertEqual(self.runtime.inspect(now_ms=90_000)["elapsed_s"], 90)
        self.runtime.observe(ACTUAL, now_ms=90_001)
        self.version = self.runtime.observe(None, now_ms=90_002)
        self.assertEqual(self.runtime.inspect(now_ms=90_002)["last_checkpoint"], "unmeasured")

    def test_verifier_usage_cannot_decrease_after_recovery(self):
        self.active(disk=True)
        self.book()
        self.reconcile(11)
        self.version = self.runtime.checkpoint("export_failed", now_ms=12)
        self.version = self.runtime.reconcile(self.receipt, LIMIT, now_ms=13, **READY)
        self.restart()
        self.version = self.runtime.observe(ACTUAL, now_ms=14)
        self.assertEqual(self.runtime.inspect(now_ms=14)["last_checkpoint"], "unmeasured")

    def test_corrupt_sample_rejected_before_receipt(self):
        self.active()
        self.book()
        self.runtime.observe(ACTUAL, now_ms=11)
        self.db.execute("UPDATE events SET payload_json='{}' WHERE kind='R46_SAMPLE'")
        with self.assertRaises(ConflictError):
            self.reconcile(12)
        self.assertEqual(action_reservations.lookup(self.db, self.ref["request_id"])["status"], "INTENT")

    def test_untrusted_failure_text_does_not_enter_history(self):
        self.active()
        self.book()
        with self.assertRaises(ContractError):
            self.runtime.checkpoint("untrusted text", now_ms=12)
        with self.assertRaises(ContractError):
            self.runtime.observe(ACTUAL, now_ms=13, error_digest="untrusted text")
        journal = canonical_json([e.payload for e in task_journal.history(self.db, TASK)])
        self.assertNotIn("untrusted text", journal)
        self.assertNotIn(self.spec["goal"], journal)
