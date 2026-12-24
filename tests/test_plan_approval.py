"""A029 approval-gate tests against the actual A009–A011 contracts."""

from collections import UserDict
from copy import deepcopy
from dataclasses import FrozenInstanceError
import unittest

from autopilot.contracts import PolicyError, State, digest
from autopilot.state_guards import validate_context
from autopilot.transitions import validate_transition
from autopilot.plan_approval import (
    ApprovalConflict, ApprovalDenied, ApprovalError, ApprovalStatus,
    evaluate_plan_approval,
)


class PlanApprovalTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "goal": "Check release notes",
            "stages": [
                {"id": "review", "approval_required": False, "checks": ["read"]},
                {"stage_id": "edit", "approval_required": True, "depends_on": ["review"]},
            ],
        }
        self.context = {
            "task_id": "task-1",
            "revision": 1,
            "source_commit": "a" * 40,
            "policy_digest": "b" * 64,
            "policy_requires_approval": False,
            "approver_id": "owner",
        }

    def gate(self, *rows, **changes):
        context = {"plan": self.plan, "decisions": rows, **self.context, **changes}
        return evaluate_plan_approval(**context)

    def receipt(self, **changes):
        return {
            "kind": "PLAN_APPROVAL",
            "task_id": "task-1",
            "decision_id": "decision-1",
            "binding_digest": self.gate().binding_digest,
            "approver_id": "owner",
            "outcome": "APPROVED",
            **changes,
        }

    def test_pending_explicit_approval_and_state_guards(self):
        pending = self.gate()
        self.assertIs(pending.status, ApprovalStatus.PENDING)
        self.assertIs(pending.target, State.APPROVAL_REQUIRED)
        self.assertIsNone(pending.decision_id)
        self.assertEqual(pending.plan_digest, digest(self.plan))
        validate_transition(State.PLANNING, pending.target, pending.facts())
        with self.assertRaises(ApprovalDenied):
            pending.require_preparation()
        with self.assertRaises(PolicyError):
            validate_transition(pending.target, State.PREPARING, pending.facts())

        allowed = self.gate(self.receipt())
        self.assertIs(allowed.status, ApprovalStatus.APPROVED)
        self.assertEqual(allowed.decision_id, "decision-1")
        self.assertEqual(allowed.binding_digest, pending.binding_digest)
        self.assertIs(allowed.target, State.PREPARING)
        self.assertIsNone(allowed.require_preparation())
        validate_transition(pending.target, allowed.target, allowed.facts())
        validate_context(State.RUNNING, allowed.facts())

    def test_denial_is_terminal_and_cannot_turn_into_approval(self):
        denied = self.receipt(outcome="REJECTED")
        gate = self.gate(denied)
        self.assertIs(gate.status, ApprovalStatus.REJECTED)
        self.assertIs(gate.target, State.CANCELLED)
        self.assertEqual(gate, self.gate(denied, dict(denied)))
        validate_transition(State.APPROVAL_REQUIRED, gate.target, gate.facts())
        with self.assertRaises(ApprovalDenied):
            gate.require_preparation()
        with self.assertRaises(PolicyError):
            validate_context(State.PREPARING, gate.facts())
        for pair in ((denied, self.receipt()), (self.receipt(), denied)):
            with self.assertRaises(ApprovalConflict):
                self.gate(*pair)

    def test_exemption_is_not_approval(self):
        self.plan["stages"][1]["approval_required"] = False
        exempt = self.gate()
        self.assertIs(exempt.status, ApprovalStatus.NOT_REQUIRED)
        self.assertEqual(exempt.facts(), {"approval_required": False, "approved": False})
        exempt.require_preparation()
        validate_transition(State.PLANNING, exempt.target, exempt.facts())
        with self.assertRaises(PolicyError):
            validate_transition(State.APPROVAL_REQUIRED, exempt.target, exempt.facts())
        with self.assertRaises(ApprovalConflict):
            self.gate(self.receipt())

    def test_plan_and_stage_can_only_tighten_policy(self):
        self.plan.update(approved=True, approval_required=False, decision="APPROVED")
        self.assertIs(self.gate().status, ApprovalStatus.PENDING)
        self.plan["stages"][1]["approval_required"] = False
        self.assertIs(self.gate(policy_requires_approval=True).status, ApprovalStatus.PENDING)
        self.plan["approval_required"] = True
        self.assertIs(self.gate().status, ApprovalStatus.PENDING)

    def test_exact_replay_is_idempotent_but_second_decision_is_not(self):
        row = self.receipt()
        self.assertEqual(self.gate(row), self.gate(row, dict(reversed(row.items()))))
        with self.assertRaises(ApprovalConflict):
            self.gate(row, self.receipt(decision_id="decision-2"))

    def test_every_bound_input_invalidates_old_decisions(self):
        original = self.receipt()
        changed_check = deepcopy(self.plan)
        changed_check["stages"][0]["checks"].append("lint")
        for field, value in (
            ("revision", 2), ("task_id", "task-2"), ("source_commit", "c" * 64),
            ("policy_digest", "e" * 64), ("approver_id", "reviewer"),
            ("policy_requires_approval", True), ("plan", changed_check),
            ("plan", {**self.plan, "stages": self.plan["stages"][::-1]}),
            ("plan", {**self.plan, "goal": "Different"}),
        ):
            with self.subTest(field=field):
                self.assertNotEqual(self.gate(**{field: value}).binding_digest,
                                    original["binding_digest"])
                with self.assertRaises(ApprovalConflict):
                    self.gate(original, **{field: value})

    def test_wrong_approver_task_or_binding(self):
        with self.assertRaises(ApprovalDenied):
            self.gate(self.receipt(approver_id="agent"))
        for changes in ({"task_id": "other"}, {"binding_digest": "0" * 64}):
            with self.assertRaises(ApprovalConflict):
                self.gate(self.receipt(**changes))

    def test_context_metadata_must_match_exactly(self):
        for key, value in (
            ("task_id", "wrong"), ("source_commit", "b" * 40),
            ("policy_digest", "c" * 64), ("revision", True),
        ):
            with self.assertRaises(ApprovalConflict):
                self.gate(plan={**self.plan, key: value})

    def test_bad_context_rejected(self):
        for key, value in (
            ("task_id", ""), ("task_id", " leading"), ("approver_id", "x\x00"),
            ("approver_id", "\ud800"), ("policy_requires_approval", 0),
            ("policy_requires_approval", "false"), ("revision", True),
            ("revision", 0), ("revision", 2**63), ("source_commit", "abc"),
            ("source_commit", "A" * 40), ("policy_digest", "z" * 64),
        ):
            with self.subTest(field=key), self.assertRaises(ApprovalError):
                self.gate(**{key: value})

    def test_empty_incomplete_or_ambiguous_stages(self):
        stage = {"id": "stage", "approval_required": True}
        for plan in (
            None, {}, [], {"stages": []}, {"stages": "bad"}, {"stages": [None]},
            {"stages": [{}]}, {"stages": [{"id": "stage"}]},
            {"stages": [stage, stage]}, {"stages": [stage, {"id": "x"}]},
            {"stages": [{**stage, "stage_id": "other"}]},
            {"stages": [{**stage, "id": " "}]},
            {"stages": [{**stage, "approval_required": 1}]},
            {"stages": [stage], "approval_required": None},
            {"stages": [stage], "bad": 1.0},
        ):
            with self.subTest(plan=plan), self.assertRaises(ApprovalError):
                self.gate(plan=plan, policy_requires_approval=True)

    def test_malformed_receipts_are_not_truthy_approvals(self):
        good = self.receipt()
        for row in (
            True, "APPROVED", {}, None, {**good, "extra": True},
            {**good, "kind": "REVIEW"}, {**good, "outcome": True},
            {**good, "outcome": "approved"}, {**good, "decision_id": " "},
            {**good, "binding_digest": ""}, {**good, "approver_id": 1},
            *({k: v for k, v in good.items() if k != omit} for omit in good),
        ):
            with self.subTest(row=row), self.assertRaises(ApprovalError):
                self.gate(row)
        for records in (None, {}, "", good):
            with self.assertRaises(ApprovalError):
                self.gate(decisions=records)

    def test_detached_result_and_order_independent_mapping(self):
        row = self.receipt()
        plan_before, receipt_before = deepcopy(self.plan), dict(row)
        approved = self.gate(row)
        reordered = UserDict(dict(reversed(self.plan.items())))
        self.assertEqual(approved, self.gate(decisions=[row], plan=reordered))
        self.assertEqual((self.plan, row), (plan_before, receipt_before))
        self.plan.clear()
        row.clear()
        approved.facts()["approved"] = False
        self.assertTrue(approved.facts()["approved"])
        self.assertEqual(approved.plan_digest, digest(plan_before))
        with self.assertRaises(FrozenInstanceError):
            approved.decision_id = None

    def test_no_partial_data_or_mapping_diagnostics_leak(self):
        class Broken(UserDict):
            def items(self):
                raise ValueError("/private/internal/file")

        class Conflicting(UserDict):
            def __getitem__(self, key):
                if key == "outcome":
                    return "REJECTED"
                return super().__getitem__(key)

            def items(self):
                return self.data.items()

        cyclic = {}
        cyclic["loop"] = cyclic
        for changes in (
            {"plan": cyclic}, {"plan": Broken(self.plan)},
            {"decisions": [Conflicting(self.receipt())]},
        ):
            with self.assertRaises(ApprovalError) as error:
                self.gate(**changes)
            self.assertNotIn("/private", str(error.exception))


if __name__ == "__main__":
    unittest.main()
