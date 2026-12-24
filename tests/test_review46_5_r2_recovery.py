"""R2: independent, offline queue and restart checks for the supplied candidate.

Run from a disposable checkout only, with Python 3.11+:
python3 -B -S -m unittest discover -s tests -p 'test_review46_5_r2_recovery.py' -v

These cases open real local SQLite files, but no external dispatcher or sender.
Reopening a connection and passing fixed facts are not a system crash or live ACK.
"""
from pathlib import Path
import tempfile
import unittest

from autopilot import task_journal, stage_attempts, task_ownership
from autopilot.contracts import ConflictError, PolicyError, State, canonical_json, digest
from autopilot.db_schema import connect
from autopilot.db_migrations import migrate
from autopilot.direct_config import validate_config
from autopilot.state_location import state_path
from autopilot.release import command
from autopilot.runtime46 import Meter, Supervisor, control


class LocalQueue(unittest.TestCase):
    def test_two_continuous_goals_keep_order_and_do_not_claim_success(self):
        with tempfile.TemporaryDirectory(dir=".") as name:
            root = Path(name).resolve()
            def call(action, **kw):
                return command(action, state_root=root, **kw)
            a, b = [call("start", goal=f"Check fixture {i} for duplicate entries.",
                         mode="Continuous", project="demo")["task_id"] for i in (1, 2)]
            self.assertNotEqual(a, b)
            self.assertEqual(call("pause", task_id=a)["state"], "PAUSED")
            self.assertEqual(call("resume", task_id=a)["state"], "ANALYZING")
            self.assertEqual(call("cancel", task_id=a)["state"], "CANCELLED")
            records = call("status")["tasks"]
            self.assertEqual([(r["task_id"], r["state"]) for r in records],
                             [(a, "CANCELLED"), (b, "CREATED")])
            self.assertEqual(call("inspect", task_id=b)["mode"], "Continuous")
            self.assertEqual(call("report", task_id=b)["report"]["status"], "NOT_RUN")
            db = connect(state_path(root))
            try:
                for table in ("requests", "attempts", "artifacts"):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            finally:
                db.close()


class LocalReopen(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "review.sqlite"
        self.open_db()

    def open_db(self):
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        migrate(self.db)

    def reopen(self):
        self.db.close()
        self.open_db()

    def ready_task(self, task):
        config = validate_config({"mode": "Continuous", "limits": {"time_s": 180}})
        task_journal.create_task(self.db, task, "project-" + task, config, 0)
        chat, workspace = "chat-" + task, "workspace-" + task
        with task_journal.transaction(self.db):
            owner = task_ownership.claim(self.db, task, "owner-" + task, chat, workspace, 0, 500000)
        v = task_journal.transition(self.db, owner, 0, State.ANALYZING, {}, 1)
        v = task_journal.transition(self.db, owner, v, State.PLANNING, {}, 2)
        v = task_journal.transition(self.db, owner, v, State.PREPARING, {"approval_required": False}, 3)
        spec = {"stage_id": "check", "goal": "Check the fixture", "dependencies": [],
                "allowed_paths": ["fixture.py"], "expected_results": ["a patch"],
                "required_checks": ["regression"], "completion_criteria": ["passes"],
                "approval_required": False, "max_attempts": 2}
        binding = {"task_id": task, "stage_id": "check", "stage_digest": digest(spec),
                   "plan_digest": digest([spec]), "chat_key": chat, "workspace_key": workspace}
        with task_journal.transaction(self.db):
            self.db.execute("INSERT INTO stages VALUES(?,?,?)", (task, "check", canonical_json(spec)))
            aid = stage_attempts.begin_attempt(self.db, task, "check", binding, 4)
            task_journal.append_event(self.db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, 4)
        v = task_journal.transition(self.db, owner, v, State.RUNNING, {"approval_required": False}, 5)
        return owner, v, digest({**binding, "attempt_id": aid})

    def test_two_projects_reopen_without_mixing_debits_or_receipts(self):
        a, va, _ = self.ready_task("alpha")
        b, vb, _ = self.ready_task("beta")
        ra = Supervisor(self.db, a, va).reserve(digest("same data"), Meter(2, 20, 200), now_ms=10)
        rb = Supervisor(self.db, b, vb).reserve(digest("same data"), Meter(3, 30, 300), now_ms=10)
        self.assertNotEqual(ra["request_id"], rb["request_id"])
        va = Supervisor(self.db, a, va).checkpoint("ack_lost", now_ms=11)
        self.reopen()
        first = Supervisor(self.db, a, va)
        second = Supervisor(self.db, b, vb)
        for obj, ref, expected, calls in ((first, ra, "NEEDS_INPUT", 2), (second, rb, "RUNNING", 3)):
            info = obj.inspect(now_ms=12)
            self.assertEqual(info["reference"], ref)
            self.assertEqual(info["state"], expected)
            self.assertEqual(info["reserved"]["tool_calls"], calls)
            self.assertEqual(info["deadline_ms"], 180000)
            self.assertFalse(info["acknowledged"])
        vb = second.reconcile({**rb, "result_digest": digest("beta-result")}, Meter(1, 5, 50),
                              now_ms=13, available=True, frozen=True, writers_stopped=True)
        self.assertEqual(Supervisor(self.db, b, vb).inspect(now_ms=14)["state"], "VERIFYING")
        self.assertEqual(first.inspect(now_ms=14)["state"], "NEEDS_INPUT")
        self.assertFalse(first.inspect(now_ms=14)["acknowledged"])
        with self.assertRaises(ConflictError):
            first.reserve(digest("same data"), Meter(2, 20, 200), now_ms=15)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)

    def test_verifier_and_export_holds_keep_one_ack_and_do_not_complete(self):
        owner, version, _ = self.ready_task("delta")
        ref = Supervisor(self.db, owner, version).reserve(digest("input"), Meter(3, 60, 180), now_ms=8)
        proof = {**ref, "result_digest": digest("result")}
        for at, fault in ((10, "verification_failed"), (12, "export_failed")):
            version = Supervisor(self.db, owner, version).reconcile(
                proof, Meter(1, 10, 90), now_ms=at, available=True, frozen=True, writers_stopped=True)
            verifying = Supervisor(self.db, owner, version)
            self.assertEqual(verifying.inspect(now_ms=at)["state"], "VERIFYING")
            version = verifying.checkpoint(fault, now_ms=at + 1)
            self.reopen()
            info = Supervisor(self.db, owner, version).inspect(now_ms=at + 1)
            self.assertEqual((info["state"], info["last_checkpoint"]), ("PAUSED", fault))
            self.assertTrue(info["acknowledged"])
            self.assertEqual(info["reference"], ref)
        events = [e.kind for e in task_journal.history(self.db, "delta")]
        self.assertEqual((events.count("R46_BOOKED"), events.count("R46_RECEIPT")), (1, 1))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 0)

    def test_pre_send_in_running_holds_without_dispatch_or_implicit_resume(self):
        # Characterize the safe stop. There is no positive recovery proof here.
        owner, version, binding = self.ready_task("echo")
        version = Supervisor(self.db, owner, version).checkpoint("pre_send", now_ms=6)
        self.reopen()
        paused = Supervisor(self.db, owner, version)
        info = paused.inspect(now_ms=7)
        self.assertEqual((info["state"], info["reference"]), ("PAUSED", None))
        with self.assertRaises(PolicyError):
            control(self.db, owner, version, "resume", now_ms=8)
        with self.assertRaises(PolicyError):
            paused.resume_preparation(binding, now_ms=9, available=True)
        with self.assertRaises(ConflictError):
            paused.reconcile(None, Meter(0, 0, 0), now_ms=10, available=True,
                             frozen=True, writers_stopped=True)
        self.assertEqual(paused.inspect(now_ms=11)["state"], "PAUSED")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
