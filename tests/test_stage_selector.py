"""Offline contract and refusal tests for the sequential scheduler."""

from dataclasses import FrozenInstanceError, replace
from itertools import product
import unittest

from autopilot.contracts import CheckStatus, State
from autopilot.transitions import validate_transition
from autopilot.stage_selector import (
    Action, Attempt, Decision, PlanError, SnapshotError, Stage, next_stage,
)


class SequentialSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.first = Stage("z", (), ("unit", "lint"), 2, False)
        self.second = Stage("a", ("z",), ("unit",), 1, False)
        self.plan = [self.first, self.second]
        self.empty = {"z": None, "a": None}
        self.passed = Attempt("z", "z1", 1, "SUCCEEDED", True, (
            ("unit", CheckStatus.PASSED), ("lint", CheckStatus.PASSED),
        ))
        self.done = Attempt("a", "a1", 1, "SUCCEEDED", True, (
            ("unit", CheckStatus.PASSED),
        ))
        self.failed = Attempt("z", "z1", 1, "FAILED")

    def decide(self, first, second=None, state=State.VERIFYING, **facts):
        return next_stage(self.plan, {"z": first, "a": second}, state=state, **facts)

    def test_explicit_order_and_repeat_without_side_effects(self):
        plan = [self.first, replace(self.second, dependencies=())]
        before = plan.copy()
        expected = Decision(Action.START, "READY", "z", 1)
        for snapshot in (self.empty, {"a": None, "z": None}, self.empty):
            self.assertEqual(next_stage(plan, snapshot, state=State.PLANNING), expected)
        self.assertEqual(plan, before)
        self.assertEqual(self.empty, {"z": None, "a": None})
        with self.assertRaises(FrozenInstanceError):
            expected.number = 2

    def test_start_then_single_open_attempt_then_verified_progress(self):
        self.assertEqual(self.decide(None, state=State.PLANNING).stage_id, "z")
        opened = Attempt("z", "z1", 1, "OPEN")
        self.assertEqual(self.decide(opened).action, Action.WAIT)
        self.assertEqual(self.decide(self.passed), Decision(Action.START, "READY", "a", 1))
        self.assertEqual(self.decide(self.passed, self.done).action, Action.ALL_VERIFIED)
        self.assertIsNone(self.decide(self.passed, self.done).number)

    def test_next_stage_matches_transition_guard(self):
        decision = self.decide(self.passed)
        validate_transition(State.VERIFYING, State.PREPARING, {
            "approval_required": False, "next_stage_ready": decision.action is Action.START,
        })

    def test_all_required_checks_must_pass(self):
        for left, right in product(CheckStatus, repeat=2):
            with self.subTest(left=left, right=right):
                attempt = replace(self.passed, results=(("lint", left), ("unit", right)))
                decision = self.decide(attempt)
                if left is right is CheckStatus.PASSED:
                    self.assertEqual(decision.action, Action.START)
                else:
                    self.assertEqual(decision.action, Action.WAIT)
                    self.assertIsNone(decision.number)

    def test_empty_missing_stale_or_inconclusive_proof_does_not_authorize_retry(self):
        for attempt in (
            replace(self.passed, results=()),
            replace(self.passed, results=(("unit", CheckStatus.PASSED),)),
            replace(self.passed, binding_current=False),
            replace(self.passed, results=(("lint", CheckStatus.FAILED),
                                          ("unit", CheckStatus.INCONCLUSIVE))),
        ):
            self.assertEqual(self.decide(attempt, retry_for="z1").action, Action.WAIT)

    def test_authorized_retry_uses_the_durable_high_water_number(self):
        failed_check = replace(self.passed, results=(
            ("unit", CheckStatus.PASSED), ("lint", CheckStatus.FAILED),
        ))
        for previous in (self.failed, failed_check):
            self.assertEqual(self.decide(previous).action, Action.WAIT)
            self.assertEqual(self.decide(previous, retry_for="older").action, Action.WAIT)
            expected = Decision(Action.RETRY, "RETRY_AUTHORIZED", "z", 2)
            for _ in range(2):
                self.assertEqual(self.decide(previous, retry_for="z1"), expected)
            exhausted = replace(previous, number=2, attempt_id="z2")
            self.assertEqual(self.decide(exhausted, retry_for="z2"),
                             Decision(Action.STOP, "ATTEMPTS_EXHAUSTED", "z"))

    def test_no_replay_after_unknown_open_or_cancelled_outcome(self):
        for status in ("UNKNOWN", "OPEN", "CANCELLED"):
            d = self.decide(replace(self.passed, status=status), retry_for="z1")
            self.assertEqual(d.action, Action.STOP if status == "CANCELLED" else Action.WAIT)
            self.assertIsNone(d.number)

    def test_approval_is_stage_specific_even_for_retries(self):
        self.plan[0] = replace(self.first, approval_required=True)
        for grant in (None, "a"):
            self.assertEqual(self.decide(None, state=State.PLANNING, approved_for=grant).action,
                             Action.WAIT)
            self.assertEqual(self.decide(self.failed, retry_for="z1", approved_for=grant).action,
                             Action.WAIT)
        self.assertEqual(self.decide(None, state=State.PLANNING, approved_for="z").action,
                         Action.START)
        self.assertEqual(self.decide(self.failed, retry_for="z1", approved_for="z").action,
                         Action.RETRY)

    def test_approval_and_review_holds_cannot_be_bypassed(self):
        self.assertEqual(self.decide(None, state=State.APPROVAL_REQUIRED).action, Action.WAIT)
        self.assertEqual(self.decide(None, state=State.APPROVAL_REQUIRED,
                                     approved_for="z").action, Action.START)
        for second in (None, self.done):
            self.assertEqual(self.decide(self.passed, second, State.REVIEW_REQUIRED).action,
                             Action.WAIT)
        self.assertEqual(self.decide(self.passed, state=State.REVIEW_REQUIRED,
                                     reviewed=True).action, Action.START)

    def test_held_or_terminal_task_never_advances(self):
        eligible = {State.PLANNING, State.APPROVAL_REQUIRED,
                    State.VERIFYING, State.REVIEW_REQUIRED}
        for state in set(State) - eligible:
            with self.subTest(state=state):
                for second in (None, self.done):
                    result = self.decide(self.passed, second, state, reviewed=True)
                    self.assertIn(result.action, (Action.STOP, Action.WAIT))
                    self.assertIsNone(result.number)

    def test_plan_must_be_complete_and_topologically_ordered(self):
        for plan in (
            [], None, {}, "z", [None], [self.first, self.first],
            [self.second, self.first],
            [self.first, replace(self.second, dependencies=("missing",))],
            [self.first, replace(self.second, dependencies=("a",))],
            [self.first, replace(self.second, dependencies=("z", "z"))],
            [replace(self.first, dependencies=("a",)), self.second],
        ):
            with self.assertRaises(PlanError):
                next_stage(plan, self.empty, state=State.PLANNING)

    def test_reject_unsafe_or_ambiguous_stage_fields(self):
        for fields in (
            {"stage_id": ""}, {"stage_id": " "}, {"stage_id": "\ud800"},
            {"dependencies": "z"}, {"required_checks": ()},
            {"required_checks": ("lint", "lint")}, {"required_checks": ([],)},
            {"approval_required": 1}, {"max_attempts": True}, {"max_attempts": 0},
            {"max_attempts": 2**63},
        ):
            with self.assertRaises(PlanError):
                next_stage([replace(self.first, **fields)], {}, state=State.PLANNING)

    def test_incomplete_or_contradictory_snapshots_are_not_empty_history(self):
        for latest in (
            None, {}, {"a": None}, {"a": None, "z": None, "extra": None},
            {"a": self.done, "z": None}, {"a": self.done, "z": self.failed},
            {"a": self.done, "z": replace(self.passed, status="OPEN")},
            {"a": replace(self.done, attempt_id="z1"), "z": self.passed},
            {"a": None, "z": self.done},
        ):
            with self.assertRaises(SnapshotError):
                next_stage(self.plan, latest, state=State.VERIFYING)
        with self.assertRaises(SnapshotError):
            self.decide(self.passed, state=State.PLANNING)
        with self.assertRaises(SnapshotError):
            self.decide(None, state=State.VERIFYING)

    def test_malformed_attempts_and_control_facts_do_not_grant_access(self):
        for fields in (
            {"status": "OK"}, {"attempt_id": " "}, {"number": False}, {"number": 0},
            {"number": 3}, {"binding_current": 1}, {"results": {}},
            {"results": (("unit", "PASSED"),)}, {"results": (("unit",),)},
            {"results": self.passed.results * 2},
        ):
            with self.assertRaises(SnapshotError):
                self.decide(replace(self.passed, **fields))
        for facts in ({"state": "VERIFYING"}, {"reviewed": 1}, {"approved_for": True},
                      {"retry_for": []}):
            with self.assertRaises(SnapshotError):
                self.decide(self.passed, **facts)

    def test_no_user_supplied_path_in_error(self):
        with self.assertRaises(SnapshotError) as caught:
            self.decide(replace(self.failed, status="/private/example"))
        self.assertNotIn("/private/example", str(caught.exception))

    def test_long_plan_does_not_require_recursion(self):
        plan = [Stage(str(i), (str(i - 1),) if i else (), ("check",), 1, False)
                for i in range(1500)]
        latest = {s.stage_id: None for s in reversed(plan)}
        self.assertEqual(next_stage(plan, latest, state=State.PLANNING).stage_id, "0")


if __name__ == "__main__":
    unittest.main()
