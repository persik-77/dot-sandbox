"""Offline A035 tests with the real W2 state graph and check guards."""

from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import sys
import unittest

# Standalone delivery has out/files/ and an adjacent read-only base/.
# An integrated checkout imports its own dependencies with no fallback.
_ROOT = Path(__file__).resolve().parents[1]
_SPLIT = (
    _ROOT.name == "files" and _ROOT.parent.name == "out"
    and not (_ROOT / "autopilot" / "contracts.py").exists()
)
if _SPLIT:
    _BASE = _ROOT.parents[1] / "base"
    if _BASE.resolve() != _BASE:
        raise ImportError("expected a local base directory")
    sys.path.insert(1, str(_BASE))
try:
    from autopilot.contracts import CheckStatus, ConflictError, PolicyError, State as S
    from autopilot.task_queue import (
        QueueConflict, QueueDenied, QueueEntry, QueueError, TaskQueue,
        advance_task, enqueue, reserve_next, select_next,
    )
finally:
    if _SPLIT:
        sys.path.remove(str(_BASE))


def _pair():
    return enqueue(enqueue(TaskQueue("demo", "main"), "z"), "a")


def _reserved():
    queue = _pair()
    return reserve_next(queue, select_next(queue), allowed=True)


def _running():
    queue = _reserved()
    queue = advance_task(queue, queue.head, S.PLANNING, {})
    for target in (S.PREPARING, S.RUNNING):
        queue = advance_task(queue, queue.head, target, {"approval_required": False})
    return queue


def _verified():
    queue = _running()
    return advance_task(queue, queue.head, S.VERIFYING,
                        {"writers_stopped": True, "frozen": True})


def _proof():
    return dict(
        approval_required=False, review_required=False, cancelled=False,
        frozen=True, writers_stopped=True, binding_current=True,
        source_unchanged=True, scope_valid=True, protected_unchanged=True,
        suite_valid=True, replay_passed=True, artifacts_valid=True,
        all_stages_done=True, required_checks=("regression", "replay"),
        results={"regression": CheckStatus.PASSED, "replay": CheckStatus.PASSED},
    )


class QueueTests(unittest.TestCase):
    def test_idle_then_enqueue_is_pure(self):
        empty = TaskQueue("demo", "main")
        self.assertIsNone(empty.head)
        self.assertIsNone(select_next(empty))
        self.assertIsNone(select_next(empty))
        queue = enqueue(empty, "z")
        self.assertEqual(empty.entries, ())
        self.assertEqual(select_next(queue), QueueEntry("demo", "main", "z"))
        with self.assertRaises(FrozenInstanceError):
            queue.entries = ()
        with self.assertRaises(FrozenInstanceError):
            queue.head.version = 2

    def test_fifo_two_tasks_and_reuse_after_drain(self):
        queue = _verified()
        self.assertEqual(queue.head.task_id, "z")
        self.assertIsNone(select_next(queue))
        queue = advance_task(queue, queue.head, S.COMPLETED, _proof())
        second = select_next(queue)
        self.assertEqual(second, QueueEntry("demo", "main", "a"))
        queue = reserve_next(queue, second, allowed=True)
        self.assertEqual(queue.head.state, S.ANALYZING)
        self.assertEqual(queue.head.version, 1)
        self.assertIsNone(select_next(queue))
        queue = advance_task(queue, queue.head, S.FAILED, {"writers_stopped": True})
        self.assertIsNone(queue.head)
        self.assertIsNone(select_next(queue))
        self.assertEqual(select_next(enqueue(queue, "third")).task_id, "third")

    def test_invalid_identifiers_and_shapes_are_not_echoed(self):
        class Alias(str):
            pass

        for bad in (None, 42, False, "", " ", "ta\nsk", "/private/source",
                    "a" * 129, "\ud800", Alias("name")):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(QueueError) as error:
                    enqueue(_pair(), bad)
                self.assertNotIn("/private", str(error.exception))
                with self.assertRaises(QueueError):
                    TaskQueue("demo", bad)
        for bad_project in ("A", "-demo", "x" * 49, None):
            with self.assertRaises(QueueError):
                TaskQueue(bad_project, "main")
        for bad in (None, {}, [], "main"):
            with self.assertRaises(QueueError):
                select_next(bad)
            with self.assertRaises(QueueError):
                TaskQueue("demo", "main", bad)
            with self.assertRaises(QueueError):
                reserve_next(_pair(), bad, allowed=True)

    def test_invalid_states_versions_and_origins(self):
        entry = _pair().head
        for changes in (
            {"state": "CREATED"}, {"version": 1}, {"version": False},
            {"state": S.RUNNING}, {"state": S.RUNNING, "version": -1},
            {"state": S.RUNNING, "version": 2**63},
            {"state": S.PAUSED, "version": 2},
            {"recovery_origin": S.PLANNING},
            {"state": S.NEEDS_INPUT, "version": 2, "recovery_origin": "PLANNING"},
        ):
            with self.subTest(changes=changes), self.assertRaises(QueueError):
                replace(entry, **changes)
        queue = replace(_reserved(), entries=(replace(_reserved().head, version=2**63 - 1),))
        with self.assertRaises(QueueConflict):
            advance_task(queue, queue.head, S.PLANNING, {})

    def test_duplicate_and_terminal_ids_remain_reserved(self):
        for queue in (_pair(), _reserved(), _verified()):
            with self.assertRaises(QueueConflict):
                enqueue(queue, "z")
        queue = _verified()
        done = advance_task(queue, queue.head, S.COMPLETED, _proof())
        with self.assertRaises(ConflictError):
            enqueue(done, "z")
        with self.assertRaises(QueueConflict):
            advance_task(done, queue.head, S.COMPLETED, _proof())
        with self.assertRaises(QueueConflict):
            advance_task(done, done.entries[0], S.ANALYZING, {})

    def test_snapshot_rejects_non_fifo_and_multiple_active_entries(self):
        queue = _reserved()
        first, pending = queue.entries
        second = replace(first, task_id=pending.task_id)
        for entries in ((first, first), (first, second), (pending, first),
                        (replace(first, project="other"),), ("not-an-entry",)):
            with self.subTest(entries=entries), self.assertRaises(QueueError):
                replace(queue, entries=entries)

    def test_foreign_selections_are_not_interchangeable(self):
        original = _pair()
        for project, queue_id in (("elsewhere", "main"), ("demo", "other")):
            other = enqueue(TaskQueue(project, queue_id), "z")
            with self.assertRaises(QueueConflict):
                reserve_next(original, other.head, allowed=True)
            with self.assertRaises(QueueConflict):
                advance_task(original, other.head, S.CANCELLED, {})
            self.assertEqual(select_next(other), other.head)
        self.assertEqual(original, _pair())

    def test_policy_denial_and_out_of_order_selection(self):
        queue = _pair()
        first, second = queue.entries
        with self.assertRaises(PolicyError):
            reserve_next(queue, first, allowed=False)
        for invalid in (1, 0, "yes", None, []):
            with self.assertRaises(QueueError):
                reserve_next(queue, first, allowed=invalid)
        with self.assertRaises(QueueDenied):
            reserve_next(queue, second, allowed=True)
        with self.assertRaises(QueueDenied):
            advance_task(queue, first, S.ANALYZING, {})
        with self.assertRaises(QueueDenied):
            advance_task(queue, second, S.RECOVERING, {})
        self.assertEqual(queue, _pair())

    def test_repeated_selection_is_not_a_second_reservation(self):
        queue = _pair()
        first = select_next(queue)
        again = select_next(queue)
        self.assertEqual(first, again)
        active = reserve_next(queue, first, allowed=True)
        with self.assertRaises(QueueConflict):
            reserve_next(active, again, allowed=True)
        with self.assertRaises(QueueDenied):
            reserve_next(active, active.entries[1], allowed=True)
        extended = enqueue(active, "later")
        self.assertIsNone(select_next(extended))
        self.assertEqual(extended.head, active.head)
        self.assertEqual(len(active.entries), 2)

    def test_pending_cancel_skips_only_that_task(self):
        queue = enqueue(_reserved(), "last")
        pending = queue.entries[1]
        queue = advance_task(queue, pending, S.CANCELLED, {})
        self.assertEqual(queue.head.state, S.ANALYZING)
        self.assertIsNone(select_next(queue))
        with self.assertRaises(QueueConflict):
            advance_task(queue, pending, S.CANCELLED, {})
        with self.assertRaises(QueueConflict):
            enqueue(queue, pending.task_id)
        queue = advance_task(queue, queue.head, S.FAILED, {"writers_stopped": True})
        self.assertEqual(select_next(queue).task_id, "last")

    def test_active_failure_or_cancel_requires_writer_stop(self):
        queue = _running()
        for target in (S.CANCELLED, S.FAILED):
            for facts in ({}, {"writers_stopped": False}, {"writers_stopped": 1}):
                with self.assertRaises(QueueDenied):
                    advance_task(queue, queue.head, target, facts)
            stopped = advance_task(queue, queue.head, target, {"writers_stopped": True})
            self.assertEqual(select_next(stopped).task_id, "a")
            with self.assertRaises(QueueConflict):
                advance_task(stopped, stopped.entries[0], S.COMPLETED, _proof())

    def test_approval_and_review_never_auto_resume(self):
        queue = _reserved()
        queue = advance_task(queue, queue.head, S.PLANNING, {})
        approval = advance_task(queue, queue.head, S.APPROVAL_REQUIRED, {})
        self.assertIsNone(select_next(approval))
        with self.assertRaises(QueueDenied):
            advance_task(approval, approval.head, S.PREPARING,
                         {"approval_required": True, "approved": False})
        preparing = advance_task(approval, approval.head, S.PREPARING,
                                 {"approval_required": True, "approved": True})
        self.assertEqual(preparing.head.task_id, "z")
        queue = _verified()
        review = advance_task(queue, queue.head, S.REVIEW_REQUIRED, {})
        self.assertIsNone(select_next(review))
        with self.assertRaises(QueueDenied):
            advance_task(review, review.head, S.COMPLETED, _proof())
        evidence = dict(_proof(), review_required=True, reviewed=True)
        done = advance_task(review, review.head, S.COMPLETED, evidence)
        self.assertEqual(select_next(done).task_id, "a")

    def test_verification_cannot_be_skipped_or_weakened(self):
        running = _running()
        with self.assertRaises(QueueDenied):
            advance_task(running, running.head, S.COMPLETED, _proof())
        queue = _verified()
        for changes in (
            {"required_checks": []}, {"cancelled": True}, {"binding_current": False},
            {"results": {"regression": CheckStatus.PASSED}},
            {"results": {"regression": "PASSED", "replay": "PASSED"}},
            {"results": {"regression": CheckStatus.FAILED, "replay": CheckStatus.PASSED}},
        ):
            with self.subTest(changes=changes), self.assertRaises(QueueError):
                advance_task(queue, queue.head, S.COMPLETED, dict(_proof(), **changes))
        self.assertIsNone(select_next(queue))

    def test_recovery_keeps_origin_and_never_redispatches(self):
        queue = _reserved()
        first = queue.head
        for state in (S.PAUSED, S.RECOVERING, S.NEEDS_INPUT, S.RECOVERING):
            queue = advance_task(queue, queue.head, state, {})
            self.assertIsNone(select_next(queue))
            self.assertIs(queue.head.recovery_origin, S.ANALYZING)
        with self.assertRaises(QueueDenied):
            advance_task(queue, queue.head, S.ANALYZING, {})
        with self.assertRaises(QueueDenied):
            advance_task(queue, queue.head, S.PLANNING,
                         {"reconciled": True, "recovery_origin": S.PLANNING})
        facts = {"reconciled": True}
        resumed = advance_task(queue, queue.head, S.ANALYZING, facts)
        self.assertEqual(facts, {"reconciled": True})
        self.assertIsNone(resumed.head.recovery_origin)
        self.assertIsNone(select_next(resumed))
        self.assertGreater(resumed.head.version, first.version)
        with self.assertRaises(QueueConflict):
            advance_task(resumed, first, S.PLANNING, {})

    def test_bad_facts_and_target_return_local_errors(self):
        queue = _reserved()
        for target, facts in (("PLANNING", {}), (S.PLANNING, None),
                              (S.PLANNING, {1: False}),
                              (S.PLANNING, {"/private/path": 1})):
            with self.assertRaises(QueueError) as error:
                advance_task(queue, queue.head, target, facts)
            self.assertNotIn("/private", str(error.exception))

    def test_determinism_of_restored_snapshot_and_fact_order(self):
        queue = _verified()
        restored = TaskQueue("demo", "main", queue.entries)
        proof = _proof()
        reordered = dict(reversed(list(proof.items())))
        reordered["results"] = dict(reversed(list(proof["results"].items())))
        left = advance_task(queue, queue.head, S.COMPLETED, proof)
        right = advance_task(restored, restored.head, S.COMPLETED, reordered)
        self.assertEqual(left, right)
        self.assertEqual(select_next(left), select_next(right))
        self.assertIs(queue.head.state, S.VERIFYING)


if __name__ == "__main__":
    unittest.main()
