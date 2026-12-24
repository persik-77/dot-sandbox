"""Offline SQLite regression: a rejected replay must not erase measured usage."""

import sqlite3
import unittest

from autopilot import task_journal, action_reservations
from autopilot.contracts import ConflictError, PolicyError
from autopilot.runtime46 import Meter
import test_runtime46 as rt


class RejectedReplay(unittest.TestCase):
    def setUp(self):
        job = self.job = rt.RuntimeTests()
        self.addCleanup(job.doCleanups)
        job.active(disk=True)
        job.book()
        self.wrong = job.receipt | {"result_digest": rt.INPUT}

    def paused(self):
        job = self.job
        job.reconcile(11)
        job.version = job.runtime.checkpoint("verification_failed", now_ms=12)
        job.restart()
        return job

    def reject(self, receipt, actual):
        job = self.job
        with self.assertRaisesRegex(ConflictError, "receipt conflicts"):
            job.runtime.reconcile(receipt, actual, now_ms=13, **rt.READY)
        self.assertFalse(job.db.in_transaction)
        job.restart()

    def assert_original(self, state, reason, at):
        job = self.job
        view = job.runtime.inspect(now_ms=at)
        self.assertEqual((view["state"], view["last_checkpoint"]), (state, reason))
        self.assertEqual(view["reference"], job.ref)
        self.assertTrue(view["acknowledged"])
        self.assertEqual(view["reserved"]["tool_calls"], rt.LIMIT.tool_calls)
        self.assertEqual(job.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        row = action_reservations.lookup(job.db, job.ref["request_id"])
        self.assertEqual((row["status"], row["result_digest"], row["updated_ms"]),
                         ("ACKNOWLEDGED", rt.RESULT, 11))
        kinds = [event.kind for event in task_journal.history(job.db, rt.TASK)]
        self.assertEqual((kinds.count("R46_BOOKED"), kinds.count("R46_RECEIPT")), (1, 1))

    def test_conflict_cannot_mask_overrun_or_allow_retry_after_restart(self):
        job = self.paused()
        self.reject(self.wrong, Meter(rt.LIMIT.tool_calls + 1, 10, 20))
        self.assert_original("PAUSED", "overrun", 14)
        with self.assertRaises(PolicyError):
            job.reconcile(15)
        with self.assertRaises(ConflictError):
            job.book(16)

    def test_missing_replay_cannot_reset_independent_high_water_mark(self):
        job = self.paused()
        self.reject(None, rt.LIMIT)
        job.reconcile(14)  # ACTUAL is smaller than the rejected replay's valid reading.
        job.restart()
        self.assert_original("PAUSED", "unmeasured", 15)
        with self.assertRaises(PolicyError):
            job.runtime.reconcile(job.receipt, rt.LIMIT, now_ms=16, **rt.READY)

    def test_matching_replay_at_previous_peak_resumes_without_another_ack(self):
        job = self.paused()
        self.reject(self.wrong, rt.LIMIT)
        self.assert_original("PAUSED", "verification_failed", 14)
        job.version = job.runtime.reconcile(job.receipt, rt.LIMIT, now_ms=15, **rt.READY)
        job.restart()
        self.assert_original("VERIFYING", "verification_failed", 16)

    def test_interrupted_verify_edge_retains_stop_then_cancel_is_terminal(self):
        job = self.job
        job.db.execute("""CREATE TEMP TRIGGER fail_verify_edge BEFORE INSERT ON events
            WHEN NEW.kind = 'STATE_CHANGED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            job.reconcile(11)
        job.restart()
        self.assert_original("RUNNING", None, 12)
        self.reject(None, None)
        self.assert_original("RUNNING", "unmeasured", 14)
        with self.assertRaises(PolicyError):
            job.reconcile(15)
        job.manage("cancel", 16)
        job.restart()
        with self.assertRaises(ConflictError):
            job.reconcile(17)
        self.assert_original("CANCELLED", "unmeasured", 18)
