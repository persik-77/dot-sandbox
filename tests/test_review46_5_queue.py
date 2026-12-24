"""A096/A097: offline acceptance probes, independent of the product's tests.

Run in a disposable, offline checkout:
    python3 -B -S -m unittest discover -s tests -p test_review46_5_queue.py -v

Uses the real queue, workspace preparation, journal, reservations, owners and
SQLite implementation. In-memory database copies are not process-crash tests.
No CLI, network, container, account, persistent project or host writes.
"""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import unittest

from autopilot.contracts import CheckStatus, ConflictError, PolicyError, State
from autopilot.db_schema import connect, create_schema
from autopilot.task_journal import append_event, create_task, history, transaction, transition
from autopilot.stage_attempts import begin_attempt
from autopilot.action_reservations import acknowledge, lookup, reserve
from autopilot.task_ownership import assert_fence, claim, release, release_reconciled
from autopilot.workspace_tree import WorkspaceConflict, WorkspaceDenied, prepare_workspace
from autopilot.task_queue import (
    QueueConflict, QueueDenied, TaskQueue, advance_task, enqueue,
    reserve_next, select_next,
)


def prepared_queue():
    q = TaskQueue("notifier", "nightly")
    for task in ("first", "second", "third"):
        q = enqueue(q, task)
    return q


def running_queue():
    q = prepared_queue()
    q = reserve_next(q, select_next(q), allowed=True)
    for state in (State.PLANNING, State.PREPARING, State.RUNNING):
        q = advance_task(q, q.head, state, {"approval_required": False})
    return q


def completion():
    return dict(
        approval_required=False, review_required=False, cancelled=False,
        writers_stopped=True, frozen=True, binding_current=True,
        source_unchanged=True, scope_valid=True, protected_unchanged=True,
        suite_valid=True, replay_passed=True, artifacts_valid=True,
        all_stages_done=True, required_checks=["regression", "replay"],
        results={"regression": CheckStatus.PASSED, "replay": CheckStatus.PASSED},
    )


class QueueAcceptance(unittest.TestCase):
    def test_fifo_success_releases_only_one_successor(self):
        q = running_queue()
        self.assertIsNone(select_next(q))
        with self.assertRaises(QueueDenied):
            advance_task(q, q.head, State.COMPLETED, completion())
        q = advance_task(q, q.head, State.VERIFYING,
                         {"writers_stopped": True, "frozen": True})
        self.assertIsNone(select_next(q))
        q = advance_task(q, q.head, State.COMPLETED, completion())
        candidate = select_next(q)
        self.assertEqual(candidate.task_id, "second")
        self.assertEqual(candidate, select_next(q))
        active = reserve_next(q, candidate, allowed=True)
        self.assertEqual([e.state for e in active.entries],
                         [State.COMPLETED, State.ANALYZING, State.CREATED])
        self.assertIsNone(select_next(active))
        with self.assertRaises(QueueConflict):
            reserve_next(active, candidate, allowed=True)

    def test_approval_and_recovery_holds_do_not_leak_a_dispatch(self):
        q = prepared_queue()
        q = reserve_next(q, q.head, allowed=True)
        q = advance_task(q, q.head, State.PLANNING, {})
        q = advance_task(q, q.head, State.APPROVAL_REQUIRED, {})
        with self.assertRaises(QueueDenied):
            advance_task(q, q.head, State.PREPARING,
                         {"approval_required": True, "approved": False})
        self.assertIsNone(select_next(q))
        q = running_queue()
        for state in (State.NEEDS_INPUT, State.RECOVERING, State.PAUSED):
            q = advance_task(q, q.head, state, {})
            self.assertIs(q.head.recovery_origin, State.RUNNING)
            self.assertIsNone(select_next(q))
            with self.assertRaises(QueueDenied):
                reserve_next(q, q.entries[1], allowed=True)

    def test_stopped_writers_required_before_failure_or_cancel_handoff(self):
        for state in (State.FAILED, State.CANCELLED):
            with self.subTest(state=state):
                q = running_queue()
                with self.assertRaises(QueueDenied):
                    advance_task(q, q.head, state, {"writers_stopped": False})
                stopped = advance_task(q, q.head, state, {"writers_stopped": True})
                self.assertEqual(select_next(stopped).task_id, "second")
                with self.assertRaises(QueueConflict):
                    advance_task(stopped, stopped.entries[0], State.COMPLETED, completion())

    def test_drained_queue_stays_idle_and_rejects_reuse(self):
        q = prepared_queue()
        q = advance_task(q, q.entries[1], State.CANCELLED, {})
        self.assertEqual(select_next(q).task_id, "first")
        for task in ("first", "third"):
            self.assertEqual(q.head.task_id, task)
            q = advance_task(q, q.head, State.CANCELLED, {})
        for _ in range(10):
            self.assertIsNone(select_next(q))
        with self.assertRaises(QueueConflict):
            enqueue(q, "second")

    def test_distinct_queues_do_not_share_selections(self):
        q = prepared_queue()
        for project, queue in (("other", "nightly"), ("notifier", "day")):
            other = enqueue(TaskQueue(project, queue), "first")
            with self.assertRaises(QueueConflict):
                reserve_next(q, other.head, allowed=True)
            self.assertEqual(select_next(other).version, 0)
        with self.assertRaises(QueueDenied):
            reserve_next(q, select_next(q), allowed=False)
        self.assertIs(select_next(q), q.entries[0])

    def test_missing_or_unavailable_proof_keeps_second_task_pending(self):
        q = running_queue()
        q = advance_task(q, q.head, State.VERIFYING,
                         {"writers_stopped": True, "frozen": True})
        for result in (None, CheckStatus.FAILED, CheckStatus.NOT_RUN,
                       CheckStatus.UNAVAILABLE, CheckStatus.INCONCLUSIVE):
            with self.subTest(result=result):
                facts = completion()
                if result is None:
                    del facts["results"]["replay"]
                else:
                    facts["results"]["replay"] = result
                with self.assertRaises(QueueDenied):
                    advance_task(q, q.head, State.COMPLETED, facts)
                self.assertIsNone(select_next(q))


class StorageAcceptance(unittest.TestCase):
    """Actual SQLite logic, no operating-system restart or receipt provider."""

    def connection(self):
        return self.enterContext(closing(connect(Path(":memory:"))))

    def setUp(self):
        self.db = self.connection()
        with transaction(self.db):
            create_schema(self.db)
        for task, project in (("alpha", "north"), ("beta", "south")):
            create_task(self.db, task, project, {}, 1)
        with transaction(self.db):
            self.owner = claim(self.db, "alpha", "worker-a", "chat-a", "work-a", 2, 20)
            self.db.execute("INSERT INTO stages VALUES ('alpha', 'fix', '{}')")
            self.db.execute("INSERT INTO budgets VALUES ('alpha', 'calls', 8, 3)")
        for version, state in enumerate((State.ANALYZING, State.PLANNING, State.PREPARING)):
            transition(self.db, self.owner, version, state, {"approval_required": False},
                       3 + version)
        with transaction(self.db):
            self.attempt = begin_attempt(self.db, "alpha", "fix", {}, 6)
            append_event(self.db, "alpha", "ATTEMPT_OPENED", {"attempt_id": self.attempt}, 6)
        transition(self.db, self.owner, 3, State.RUNNING, {"approval_required": False}, 7)

    def reopen_snapshot(self):
        self.assertFalse(self.db.in_transaction)
        after = self.connection()
        self.db.backup(after)
        self.db.close()
        self.db = after
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_recovered_intent_cannot_grant_a_second_send_or_reset_budget(self):
        with transaction(self.db):
            request, allowed = reserve(self.db, self.attempt, "send", "a" * 64, 8)
            append_event(self.db, "alpha", "INTENT", {"request_id": request}, 8)
        self.assertTrue(allowed)
        self.reopen_snapshot()
        self.assertEqual(lookup(self.db, request)["status"], "INTENT")
        with transaction(self.db):
            self.assertEqual(reserve(self.db, self.attempt, "send", "a" * 64, 9),
                             (request, False))
            with self.assertRaises(ConflictError):
                reserve(self.db, self.attempt, "send", "b" * 64, 9)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        self.assertEqual(tuple(self.db.execute(
            "SELECT limit_value, used_value FROM budgets WHERE task_id='alpha'"
        ).fetchone()), (8, 3))
        self.assertEqual(history(self.db, "alpha")[-1].payload["request_id"], request)
        self.assertEqual([x.kind for x in history(self.db, "beta")], ["CREATED"])
        transition(self.db, self.owner, 4, State.NEEDS_INPUT, {}, 10)
        before = history(self.db, "alpha")
        with self.assertRaises(PolicyError):
            transition(self.db, self.owner, 5, State.RUNNING, {}, 11)
        self.assertEqual(history(self.db, "alpha"), before)

    def test_ack_and_journal_rollback_then_one_receipt(self):
        with transaction(self.db):
            rid, fresh = reserve(self.db, self.attempt, "send", "a" * 64, 8)
        self.assertTrue(fresh)
        with self.assertRaises(InterruptedError):
            with transaction(self.db):
                acknowledge(self.db, rid, "a" * 64, "c" * 64, 9)
                append_event(self.db, "alpha", "RECEIPT", {"request_id": rid}, 9)
                raise InterruptedError("synthetic transaction interruption")
        self.reopen_snapshot()
        self.assertEqual(lookup(self.db, rid)["status"], "INTENT")
        self.assertNotIn("RECEIPT", [e.kind for e in history(self.db, "alpha")])
        with transaction(self.db):
            acknowledge(self.db, rid, "a" * 64, "c" * 64, 10)
            append_event(self.db, "alpha", "RECEIPT", {"request_id": rid}, 10)
        self.reopen_snapshot()
        receipt = lookup(self.db, rid)
        self.assertEqual(receipt["status"], "ACKNOWLEDGED")
        self.assertEqual(receipt["result_digest"], "c" * 64)
        with transaction(self.db):
            acknowledge(self.db, rid, "a" * 64, "c" * 64, 11)
            self.assertEqual(reserve(self.db, self.attempt, "send", "a" * 64, 11),
                             (rid, False))
            with self.assertRaises(ConflictError):
                acknowledge(self.db, rid, "a" * 64, "d" * 64, 11)
        self.assertEqual(lookup(self.db, rid), receipt)
        self.assertEqual(sum(e.kind == "RECEIPT" for e in history(self.db, "alpha")), 1)

    def test_precommit_interruption_does_not_leave_reservation_or_event(self):
        before = history(self.db, "alpha")
        with self.assertRaises(InterruptedError):
            with transaction(self.db):
                rid, _ = reserve(self.db, self.attempt, "send", "f" * 64, 8)
                append_event(self.db, "alpha", "INTENT", {"request_id": rid}, 8)
                raise InterruptedError("before commit")
        self.reopen_snapshot()
        self.assertIsNone(lookup(self.db, rid))
        self.assertEqual(history(self.db, "alpha"), before)
        with transaction(self.db):
            _, fresh = reserve(self.db, self.attempt, "send", "f" * 64, 9)
            self.assertTrue(fresh)

    def test_expiry_needs_independent_proof_before_reassignment(self):
        self.reopen_snapshot()
        with self.assertRaises(ConflictError):
            assert_fence(self.db, self.owner, 22)
        with self.assertRaises(ConflictError), transaction(self.db):
            release(self.db, self.owner, 22)
        before = history(self.db, "alpha")
        with self.assertRaises(ConflictError), transaction(self.db):
            release_reconciled(self.db, self.owner, 22, observed_expiry_ms=22,
                               verify_stopped=lambda *_: False, append_event=append_event)
        self.assertEqual(history(self.db, "alpha"), before)
        for chat, work in (("chat-a", "work-b"), ("chat-b", "work-a")):
            with self.assertRaises(ConflictError), transaction(self.db):
                claim(self.db, "beta", "worker-b", chat, work, 22, 10)
        with transaction(self.db):
            release_reconciled(self.db, self.owner, 23, observed_expiry_ms=22,
                               verify_stopped=lambda fence, expiry:
                               (fence, expiry) == (self.owner, 22), append_event=append_event)
            new_owner = claim(self.db, "alpha", "worker-c", "chat-a", "work-a", 23, 10)
        self.assertEqual(new_owner.generation, self.owner.generation + 1)
        self.assertEqual(history(self.db, "alpha")[-1].kind, "OWNER_RECONCILED")
        with self.assertRaises(ConflictError):
            assert_fence(self.db, self.owner, 24)
        assert_fence(self.db, new_owner, 24)

    def test_checkpointed_verification_does_not_resume_dispatch(self):
        frozen = dict(writers_stopped=True, frozen=True)
        transition(self.db, self.owner, 4, State.VERIFYING, frozen, 8)
        transition(self.db, self.owner, 5, State.RECOVERING, {}, 9)
        self.reopen_snapshot()
        before = history(self.db, "alpha")
        with self.assertRaises(PolicyError):
            transition(self.db, self.owner, 6, State.VERIFYING, frozen, 10)
        self.assertEqual(history(self.db, "alpha"), before)
        self.assertEqual(transition(self.db, self.owner, 6, State.VERIFYING,
                                    {**frozen, "reconciled": True}, 11), 7)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
        self.assertEqual(history(self.db, "alpha")[-1].payload["to"], State.VERIFYING.value)


class WorkspaceAcceptance(unittest.TestCase):
    """A032 in-memory boundaries, not proof of OS-level isolation."""

    def prepare(self, task="alpha", attempt="first", **override):
        data = b"message = 'hello'\n"
        args = dict(
            task_id=task, stage_id="fix", attempt_id=attempt, source_commit="1" * 40,
            expected_commit="1" * 40, blobs=[("app.py", data, False)],
            baseline_files={"app.py": {"sha256": sha256(data).hexdigest(),
                                        "executable": False}},
            policy=dict(mode="Continuous", readable=["app.py", "checks.py"],
                        editable=["app.py"], creatable=[], protected=["checks.py"]),
            workspace_bytes=4096, editable=("app.py",),
        )
        return prepare_workspace(**(args | override))

    def test_detached_projects_attempts_and_source(self):
        a = self.prepare()
        b = self.prepare(task="beta")
        retry = self.prepare(attempt="second")
        self.assertEqual(len({a.workspace_id, b.workspace_id, retry.workspace_id}), 3)
        changed = a.contents()
        changed["app.py"] = b"temporary change"
        for original in (a, b, retry):
            self.assertEqual(original.contents(), {"app.py": b"message = 'hello'\n"})
            self.assertEqual(original.editable, ("app.py",))
            self.assertNotIn("checks.py", original.files)
        self.assertEqual(self.prepare(expected_workspace_id=a.workspace_id).workspace_id,
                         a.workspace_id)
        with self.assertRaises(WorkspaceConflict):
            self.prepare(task="beta", expected_workspace_id=a.workspace_id)

    def test_mismatched_pin_or_bytes_is_not_a_valid_copy(self):
        with self.assertRaises(WorkspaceConflict):
            self.prepare(source_commit="2" * 40)
        with self.assertRaises(WorkspaceConflict):
            self.prepare(blobs=[("app.py", b"different contents", False)])
        with self.assertRaises(WorkspaceDenied):
            self.prepare(workspace_bytes=1)

    def test_protected_check_excluded_even_if_readable(self):
        data = b"sample assertion"
        with self.assertRaises(WorkspaceDenied):
            self.prepare(blobs=[("checks.py", data, False)], editable=(),
                         baseline_files={"checks.py": {
                             "sha256": sha256(data).hexdigest(), "executable": False}})


if __name__ == "__main__":
    unittest.main()
