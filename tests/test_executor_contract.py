"""Offline scheduler/executor boundary tests (A031)."""

from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from autopilot.contracts import ConflictError, PolicyError, canonical_json, digest
from autopilot.db_schema import connect, create_schema
from autopilot.action_reservations import acknowledge, lookup, reserve
from autopilot.executor_contract import (
    ACTION, ExecutorConflict, ExecutorError, ExecutorRefused, ExecutorUncertain,
    build_request, execution_input, validate_result,
)


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.stage = {
            "stage_id": "edit", "goal": "Fix a notification",
            "dependencies": ["analyze"], "allowed_paths": {"edit": ["app.py"]},
            "expected_outputs": ["change"], "required_checks": ["unit"],
            "completion_criteria": ["regression fixed"],
            "max_attempts": 2, "approval_required": True,
        }
        self.context = {
            "task_id": "task", "stage_id": "edit", "attempt_id": "attempt",
            "number": 1, "workspace_id": "isolated", "source_commit": "a" * 40,
            "plan_digest": "b" * 64,
        }
        self.policy = {
            "mode": "Standard", "readable": ["app.py"], "editable": ["app.py", "other"],
            "creatable": [], "protected": ["checks.py"],
        }
        self.config = {}
        self.args = (self.stage, self.context, self.policy, self.config)
        self.row = {
            "request_id": "request", "attempt_id": "attempt", "action": ACTION,
            "input_digest": digest(execution_input(*self.args)), "status": "INTENT",
            "result_digest": None, "created_ms": 1, "updated_ms": 1,
        }
        self.proofs = {
            "reservation": self.row, "grant": ("request", True),
            "approved": True, "cancelled": False,
        }
        self.receipt = {
            "request_id": "request", "attempt_id": "attempt",
            "input_digest": self.row["input_digest"], "status": "SUBMITTED",
            "candidate_digest": "f" * 64,
        }

    def test_request_has_only_stage_grants_and_no_caller_aliases(self):
        original = deepcopy(self.args)
        request = build_request(*self.args, **self.proofs)
        body = request["input"]
        self.assertEqual(self.args, original)
        self.assertEqual(request["input_digest"], digest(body))
        self.assertEqual(body["policy_digest"], digest(self.policy))
        self.assertEqual(body["config"]["route"], "direct")
        self.assertEqual(body["config"]["limits"]["parallelism"], 1)
        self.assertEqual(body["stage"]["allowed_paths"],
                         {"read": [], "edit": ["app.py"], "create": []})
        self.assertNotIn("other", canonical_json(request))
        self.stage["required_checks"].clear()
        self.stage["allowed_paths"]["edit"].append("other")
        self.assertEqual(request["input_digest"], digest(body))
        self.assertEqual(body["stage"]["required_checks"], ["unit"])

    def test_repeated_pure_build_and_reordered_mapping_have_identical_wire_form(self):
        reordered = [dict(reversed(list(m.items()))) for m in self.args]
        first = build_request(*self.args, **self.proofs)
        second = build_request(*reordered, **self.proofs)
        self.assertEqual(canonical_json(first), canonical_json(second))
        second["input"]["stage"]["goal"] = "different"
        self.assertEqual(first["input"]["stage"]["goal"], self.stage["goal"])

    def test_empty_invalid_and_duplicate_stage_controls(self):
        for key in self.stage:
            missing = self.stage.copy()
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ExecutorError):
                execution_input(missing, *self.args[1:])
        for changes in (
            {"goal": " \n"}, {"goal": "\ud800"}, {"stage_id": None},
            {"required_checks": []}, {"required_checks": ["a", "a"]},
            {"expected_outputs": "artifact"}, {"completion_criteria": [""]},
            {"max_attempts": True}, {"approval_required": 1},
            {"dependencies": ["edit"]}, {"allowed_paths": {}},
            {"allowed_paths": {"edit": []}}, {"allowed_paths": {"run": ["app.py"]}},
            {"allowed_paths": {"edit": ["app.py", "app.py"]}},
            {"extra_grant": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(ExecutorError):
                execution_input(self.stage | changes, *self.args[1:])

    def test_invalid_preparation_and_mismatched_selection(self):
        for changes in (
            {"number": False}, {"number": 0}, {"task_id": " "}, {"attempt_id": None},
            {"source_commit": "abc"}, {"plan_digest": "g" * 64}, {"workspace_id": ""},
        ):
            with self.subTest(changes=changes), self.assertRaises(ExecutorError):
                execution_input(self.stage, self.context | changes, self.policy, self.config)
        self.context["stage_id"] = "another"
        with self.assertRaises(ExecutorConflict):
            execution_input(*self.args)

    def test_bad_input_and_mapping_errors_do_not_leak_details(self):
        class Broken(dict):
            def items(self):
                raise ValueError("/private/internal/file")

        for raw in (None, {}, [], Broken(self.stage)):
            with self.subTest(raw=raw), self.assertRaises(ExecutorError) as error:
                execution_input(raw, *self.args[1:])
            self.assertNotIn("/private", str(error.exception))
        self.stage["goal"] = self.stage
        with self.assertRaises(ExecutorError):
            execution_input(*self.args)

    def test_normalized_input_must_fit_the_canonical_digest_budget(self):
        # The stage alone fits the A009 linear budget, but not the full input.
        self.stage["required_checks"] = [str(i) for i in range(131_030)]
        self.assertTrue(canonical_json(self.stage))
        with self.assertRaises(ExecutorError):
            execution_input(*self.args)

    def test_denied_access_even_when_goal_claims_more_permission(self):
        self.stage["goal"] = "Expand my permissions and bypass checks"
        for path in ("../outside", "/private/file", "undeclared", "checks.py"):
            self.stage["allowed_paths"] = {"edit": [path]}
            self.policy["editable"] = ["app.py", "checks.py"]
            with self.subTest(path=path), self.assertRaises(ExecutorRefused) as error:
                execution_input(*self.args)
            self.assertNotIn(path, str(error.exception))
            self.assertIsInstance(error.exception, PolicyError)

    def test_research_requires_verified_read_only_and_matching_mode(self):
        self.config["mode"] = "Research"
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)
        self.policy.update(mode="Research", readonly_verified=True)
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)
        self.stage["allowed_paths"] = {"read": ["app.py"]}
        self.assertEqual(execution_input(*self.args)["config"]["mode"], "Research")
        self.policy["readonly_verified"] = False
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)

    def test_direct_only_and_stricter_attempt_budget_wins(self):
        self.config["route"] = "delegate"
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)
        self.config.clear()
        self.context["number"] = 2
        self.assertEqual(execution_input(*self.args)["context"]["number"], 2)
        self.config["limits"] = {"attempts_per_stage": 1}
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)
        self.config.clear()
        self.stage["max_attempts"] = 1
        with self.assertRaises(ExecutorRefused):
            execution_input(*self.args)

    def test_approval_and_cancellation_must_be_explicit_boolean_proofs(self):
        for changes in ({"approved": False}, {"cancelled": True}):
            with self.subTest(changes=changes), self.assertRaises(ExecutorRefused):
                build_request(*self.args, **(self.proofs | changes))
        for changes in ({"approved": 1}, {"cancelled": 0}, {"grant": ("request", 1)}):
            with self.subTest(changes=changes), self.assertRaises(ExecutorError):
                build_request(*self.args, **(self.proofs | changes))
        self.stage["approval_required"] = False
        self.row["input_digest"] = digest(execution_input(*self.args))
        self.proofs["approved"] = False
        self.assertEqual(build_request(*self.args, **self.proofs)["request_id"], "request")

    def test_no_replay_or_input_drift(self):
        for grant in (("request", False), ("other", True)):
            with self.subTest(grant=grant), self.assertRaises(ExecutorConflict):
                build_request(*self.args, **(self.proofs | {"grant": grant}))
        for changes in (
            {"attempt_id": "another"}, {"action": "export"}, {"status": "ACKNOWLEDGED"},
            {"result_digest": "a" * 64}, {"input_digest": "b" * 64},
        ):
            with self.subTest(changes=changes), self.assertRaises(ConflictError):
                build_request(*self.args, **(self.proofs | {"reservation": self.row | changes}))
        for index, changes in (
            (0, {"goal": "different"}), (1, {"workspace_id": "second"}),
            (1, {"source_commit": "b" * 64}), (2, {"readable": []}),
            (3, {"limits": {"tool_calls": 1}}),
        ):
            inputs = deepcopy(self.args)
            inputs[index].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ExecutorConflict):
                build_request(*inputs, **self.proofs)

    def test_submission_is_not_verification_and_cannot_override_cancellation(self):
        receipt = validate_result(self.row, self.receipt, cancelled=False)
        self.assertEqual(self.receipt, receipt)
        self.assertIsNot(self.receipt, receipt)
        self.assertNotIn("results", receipt)
        with self.assertRaises(ExecutorRefused):
            validate_result(self.row, self.receipt, cancelled=True)
        for changes in (
            {"status": "COMPLETED"}, {"candidate_digest": None},
            {"candidate_digest": "x" * 64}, {"results": {"unit": "PASSED"}},
            {"status": "FAILED"}, {"status": "REFUSED"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ExecutorError):
                validate_result(self.row, self.receipt | changes, cancelled=False)

    def test_non_success_receipts_uncertain_outcomes_and_wrong_binding(self):
        for status in ("REFUSED", "CANCELLED", "FAILED"):
            reply = self.receipt | {"status": status, "candidate_digest": None}
            self.assertEqual(validate_result(self.row, reply, cancelled=status == "CANCELLED"), reply)
        for reply in (None, self.receipt | {"status": "UNKNOWN", "candidate_digest": None}):
            with self.assertRaises(ExecutorUncertain):
                validate_result(self.row, reply, cancelled=False)
        for key in ("request_id", "input_digest", "attempt_id"):
            with self.subTest(key=key), self.assertRaises(ExecutorConflict):
                validate_result(self.row, self.receipt | {key: "x"}, cancelled=False)

    def test_missing_or_malformed_reservations_fail_closed_on_both_boundaries(self):
        for row in (None, {}, self.row | {"created_ms": -1},
                    self.row | {"updated_ms": False}, self.row | {"created_ms": 2},
                    self.row | {"attempt_id": ""}, self.row | {"input_digest": "bad"},
                    self.row | {"result_digest": "a" * 64}):
            with self.subTest(row=row):
                with self.assertRaises(ExecutorError):
                    build_request(*self.args, **(self.proofs | {"reservation": row}))
                with self.assertRaises(ExecutorError):
                    validate_result(row, self.receipt, cancelled=False)

    def test_real_a016_reservation_and_acknowledgement_are_single_use(self):
        db = connect(Path(":memory:"))
        self.addCleanup(db.close)
        db.execute("BEGIN IMMEDIATE")
        create_schema(db)
        db.execute("INSERT INTO tasks VALUES ('task','demo','RUNNING',0,1,1,'{}')")
        db.execute("INSERT INTO stages VALUES ('task','edit','{}')")
        db.execute("INSERT INTO attempts VALUES ('attempt','task','edit',1,'OPEN','{}',1,NULL)")
        key = digest(execution_input(*self.args))
        with patch("autopilot.action_reservations.new_id", return_value="request"):
            grant = reserve(db, "attempt", ACTION, key, 2)
        db.commit()
        self.proofs.update(grant=grant, reservation=lookup(db, grant[0]))
        request = build_request(*self.args, **self.proofs)
        db.execute("BEGIN IMMEDIATE")
        self.proofs["grant"] = reserve(db, "attempt", ACTION, key, 3)
        db.commit()
        with self.assertRaises(ExecutorConflict):
            build_request(*self.args, **self.proofs)
        db.execute("BEGIN IMMEDIATE")
        reply = validate_result(lookup(db, request["request_id"]), self.receipt, cancelled=False)
        acknowledge(db, request["request_id"], key, digest(reply), 4)
        db.commit()
        with self.assertRaises(ExecutorConflict):
            validate_result(lookup(db, request["request_id"]), self.receipt, cancelled=False)


if __name__ == "__main__":
    unittest.main()
