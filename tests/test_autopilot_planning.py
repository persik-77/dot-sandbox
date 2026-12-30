"""Offline contract and refusal controls for stage criteria."""

from dataclasses import FrozenInstanceError, asdict, fields, replace
import unittest

from autopilot.contracts import Binding, CheckStatus, ContractError, PolicyError, digest
from autopilot.state_guards import completion_allowed
from autopilot.stage_gates import (
    StageCriteriaDenied, StageCriteriaError, StageEvaluation,
    evaluate_stage_criteria, require_stage_criteria, validate_stage_criteria,
)


def stage():
    return {
        "stage_id": "repair-1",
        "goal": "Repair a regression",
        "dependencies": [],
        "allowed_paths": ["service.py"],
        "expected_results": ["test report", "changes.patch"],
        "required_checks": ["unit:regression", "scope"],
        "completion_criteria": ["No API changes", "Defect reproduced before fix"],
        "max_attempts": 2,
        "approval_required": True,
    }


def batch():
    binding = Binding(
        task_id="task", stage_id="repair-1", attempt_id="attempt-1",
        source_commit="commit", baseline="original", image_id="image",
        plan_digest="plan", policy_digest="policy", checks_digest="checks",
        verifier_digest="verifier", candidate_digest="candidate", patch_digest="patch",
    )
    return {
        "current_binding": binding,
        "evidence_binding": replace(binding),
        "results": dict.fromkeys(stage()["required_checks"], CheckStatus.PASSED),
        "outcomes": dict.fromkeys(stage()["expected_results"], CheckStatus.PASSED),
        "criteria": dict.fromkeys(stage()["completion_criteria"], CheckStatus.PASSED),
        "approved": True,
        "cancelled": False,
    }


class PlanningTests(unittest.TestCase):
    def test_projection_is_detached_and_reusable(self):
        plan = stage()
        rules = validate_stage_criteria(plan)
        self.assertEqual(rules, {
            "stage_id": "repair-1",
            "expected_results": ("changes.patch", "test report"),
            "required_checks": ("scope", "unit:regression"),
            "completion_criteria": ("Defect reproduced before fix", "No API changes"),
            "approval_required": True,
        })
        self.assertEqual(rules, validate_stage_criteria(rules))
        self.assertEqual(plan, stage())
        plan["required_checks"].clear()
        self.assertTrue(require_stage_criteria(rules, **batch()).passed)

    def test_missing_fields_and_invalid_stage(self):
        for bad in (None, [], (), "", {}, False):
            with self.subTest(bad=bad), self.assertRaises(StageCriteriaError):
                validate_stage_criteria(bad)
        for key in validate_stage_criteria(stage()):
            plan = stage()
            del plan[key]
            with self.subTest(missing=key), self.assertRaises(StageCriteriaError):
                validate_stage_criteria(plan)
        for bad in (0, 1, None, "false", []):
            with self.subTest(approval=bad), self.assertRaises(StageCriteriaError):
                validate_stage_criteria(stage() | {"approval_required": bad})

    def test_empty_duplicate_and_malformed_labels_fail_closed(self):
        for key in ("expected_results", "required_checks", "completion_criteria"):
            for bad in ([], (), None, "unit", {"unit"}, {}, ["x", "x"], [False],
                        [1], [""], [" "], ["\n\t"], ["x\r"], ["a\x00b"], ["\ud800"]):
                with self.subTest(key=key, bad=bad), self.assertRaises(StageCriteriaError):
                    validate_stage_criteria(stage() | {key: bad})

    def test_identifier_grammar_and_boundary(self):
        for name in ("Z", "0a9_.:-", "a" * 128):
            plan = stage() | {"stage_id": name, "required_checks": [name]}
            self.assertEqual(validate_stage_criteria(plan)["required_checks"], (name,))
        for bad in (1, "", "_a", "-a", ".id", "a/b", "a b", "a\n", "a" * 129, "α"):
            for updates in ({"stage_id": bad}, {"required_checks": [bad]}):
                with self.subTest(updates=updates), self.assertRaises(StageCriteriaError):
                    validate_stage_criteria(stage() | updates)

    def test_description_whitespace_is_preserved_and_comparison_is_exact(self):
        label = "  Proof:\n\t✓  "
        plan = stage() | {"expected_results": [label], "completion_criteria": [label]}
        evidence = batch() | {
            "outcomes": {label: CheckStatus.PASSED},
            "criteria": {label: CheckStatus.PASSED},
        }
        decision = require_stage_criteria(plan, **evidence)
        self.assertEqual(decision.outcomes, ((label, CheckStatus.PASSED),))
        evidence["criteria"] = {label.strip(): CheckStatus.PASSED}
        with self.assertRaises(StageCriteriaError):
            evaluate_stage_criteria(plan, **evidence)

    def test_labels_are_data_and_namespaces_do_not_substitute_for_each_other(self):
        plan = stage() | {
            "expected_results": ["scope"],
            "completion_criteria": ["scope", "Проверка: echo 'PASSED'"],
        }
        evidence = batch()
        evidence["outcomes"] = {"scope": CheckStatus.PASSED}
        evidence["criteria"] = {"Проверка: echo 'PASSED'": CheckStatus.PASSED}
        decision = evaluate_stage_criteria(plan, **evidence)
        self.assertEqual(decision.blockers, ("completion_criteria",))
        self.assertIs(dict(decision.criteria)["scope"], CheckStatus.NOT_RUN)
        evidence["criteria"]["scope"] = CheckStatus.PASSED
        self.assertTrue(require_stage_criteria(plan, **evidence))


class EvaluationTests(unittest.TestCase):
    def test_success_and_compatibility_with_task_guard(self):
        proof = batch()
        decision = require_stage_criteria(stage(), **proof)
        self.assertIsInstance(decision, StageEvaluation)
        self.assertTrue(decision.passed)
        self.assertEqual(decision.blockers, ())
        self.assertEqual(decision.stage_id, "repair-1")
        self.assertEqual(decision.binding_digest, digest(asdict(proof["current_binding"])))
        self.assertEqual(dict(decision.results), proof["results"])
        # A passing stage is not by itself a completed task.
        facts = {"required_checks": stage()["required_checks"], "results": dict(decision.results)}
        self.assertFalse(completion_allowed(facts))
        facts.update(
            cancelled=False, approval_required=True, approved=True, review_required=False,
            writers_stopped=True, frozen=True, binding_current=True, source_unchanged=True,
            scope_valid=True, protected_unchanged=True, suite_valid=True, replay_passed=True,
            artifacts_valid=True, all_stages_done=True,
        )
        self.assertTrue(completion_allowed(facts))

    def test_every_nonpassing_status_blocks_every_group(self):
        for group, blocker in (("results", "required_checks"), ("outcomes", "expected_results"),
                               ("criteria", "completion_criteria")):
            for status in (CheckStatus.FAILED, CheckStatus.UNAVAILABLE,
                           CheckStatus.INCONCLUSIVE, CheckStatus.NOT_RUN):
                proof = batch()
                name = next(iter(proof[group]))
                proof[group][name] = status
                with self.subTest(group=group, status=status):
                    decision = evaluate_stage_criteria(stage(), **proof)
                    self.assertFalse(decision)
                    self.assertIs(dict(getattr(decision, group))[name], status)
                    self.assertEqual(decision.blockers, (blocker,))
                    with self.assertRaises(StageCriteriaDenied):
                        require_stage_criteria(stage(), **proof)

    def test_empty_or_incomplete_evidence_is_not_a_pass(self):
        proof = batch()
        for group in ("results", "outcomes", "criteria"):
            partial = batch()
            name, _ = partial[group].popitem()
            decision = evaluate_stage_criteria(stage(), **partial)
            self.assertFalse(decision.passed)
            self.assertIs(dict(getattr(decision, group))[name], CheckStatus.NOT_RUN)
            proof[group].clear()
        decision = evaluate_stage_criteria(stage(), **proof)
        self.assertEqual(decision.blockers,
                         ("required_checks", "expected_results", "completion_criteria"))
        for rows in (decision.results, decision.outcomes, decision.criteria):
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(status is CheckStatus.NOT_RUN for _, status in rows))

    def test_refusal_cancellation_and_untrusted_plan_fields(self):
        plan = stage() | {"approved": True, "cancelled": False, "passed": True}
        denied = batch() | {"approved": False}
        self.assertEqual(evaluate_stage_criteria(plan, **denied).blockers, ("approval_required",))
        optional = plan | {"approval_required": False}
        self.assertTrue(require_stage_criteria(optional, **denied))
        for value in (True, False):
            proof = batch() | {"cancelled": True, "approved": value}
            with self.assertRaises(StageCriteriaDenied):
                require_stage_criteria(optional, **proof)
        proof = denied | {"cancelled": True}
        self.assertEqual(evaluate_stage_criteria(plan, **proof).blockers,
                         ("cancelled", "approval_required"))

    def test_every_binding_field_matters_even_if_checks_pass(self):
        for field in fields(Binding):
            proof = batch()
            proof["evidence_binding"] = replace(proof["evidence_binding"], **{field.name: "old"})
            with self.subTest(field=field.name):
                decision = evaluate_stage_criteria(stage(), **proof)
                self.assertIn("stale_evidence", decision.blockers)
                for rows in (decision.results, decision.outcomes, decision.criteria):
                    self.assertTrue(all(status is CheckStatus.NOT_RUN for _, status in rows))
                with self.assertRaises(StageCriteriaDenied):
                    require_stage_criteria(stage(), **proof)

    def test_retry_and_correction_require_new_evidence(self):
        proof = batch()
        original = require_stage_criteria(stage(), **proof)
        for change in ({"attempt_id": "attempt-2"}, {"candidate_digest": "corrected"}):
            proof["current_binding"] = replace(proof["current_binding"], **change)
            with self.assertRaises(StageCriteriaDenied):
                require_stage_criteria(stage(), **proof)
            proof["evidence_binding"] = replace(proof["current_binding"])
            accepted = require_stage_criteria(stage(), **proof)
            self.assertNotEqual(accepted.binding_digest, original.binding_digest)

    def test_repeat_order_and_detachment(self):
        plan = stage()
        proof = batch()
        proof["results"]["scope"] = CheckStatus.FAILED
        first = evaluate_stage_criteria(plan, **proof)
        self.assertEqual(evaluate_stage_criteria(plan, **proof), first)
        self.assertEqual(plan, stage())
        for group in ("criteria", "results", "outcomes"):
            proof[group] = dict(reversed(list(proof[group].items())))
        self.assertEqual(evaluate_stage_criteria(dict(reversed(list(plan.items()))), **proof), first)
        proof["results"]["scope"] = CheckStatus.PASSED
        self.assertTrue(require_stage_criteria(plan, **proof))
        self.assertIs(dict(first.results)["scope"], CheckStatus.FAILED)
        with self.assertRaises(FrozenInstanceError):
            first.blockers = ()


class InvalidEvidenceTests(unittest.TestCase):
    def test_wrong_binding_and_flags(self):
        self.assertTrue(issubclass(StageCriteriaError, ContractError))
        self.assertTrue(issubclass(StageCriteriaDenied, PolicyError))
        for key in ("current_binding", "evidence_binding"):
            for bad in ({}, None, "current", replace(batch()[key], patch_digest=" ")):
                with self.subTest(key=key, bad=bad), self.assertRaises(StageCriteriaError):
                    require_stage_criteria(stage(), **(batch() | {key: bad}))
        with self.assertRaises(StageCriteriaError):
            evaluate_stage_criteria(stage() | {"stage_id": "different"}, **batch())
        for key in ("approved", "cancelled"):
            for bad in (None, 0, 1, "True", []):
                with self.subTest(key=key, bad=bad), self.assertRaises(StageCriteriaError):
                    evaluate_stage_criteria(stage(), **(batch() | {key: bad}))

    def test_no_untyped_status_or_unknown_labels(self):
        for group in ("results", "outcomes", "criteria"):
            for bad in (None, [], False, "PASSED", True, 1, object()):
                proof = batch()
                proof[group][next(iter(proof[group]))] = bad
                with self.subTest(group=group, bad=bad), self.assertRaises(StageCriteriaError):
                    evaluate_stage_criteria(stage(), **proof)
            for bad in (None, [], (), {"unknown": CheckStatus.PASSED}, {1: CheckStatus.PASSED}):
                with self.subTest(group=group, bad=bad), self.assertRaises(StageCriteriaError):
                    require_stage_criteria(stage(), **(batch() | {group: bad}))

    def test_custom_values_and_mappings_cannot_spoof_success(self):
        class Pretend(str):
            def __eq__(self, other):
                raise AssertionError("no custom comparison")

            __hash__ = str.__hash__

        class Split(dict):
            def items(self):
                raise AssertionError("no custom view")

        with self.assertRaises(StageCriteriaError):
            validate_stage_criteria(Split(stage()))
        with self.assertRaises(StageCriteriaError):
            validate_stage_criteria(stage() | {"required_checks": [Pretend("scope")]})
        for bad in (Split(batch()["results"]), {Pretend("scope"): CheckStatus.PASSED}):
            with self.assertRaises(StageCriteriaError):
                evaluate_stage_criteria(stage(), **(batch() | {"results": bad}))

    def test_errors_do_not_echo_inputs(self):
        private = "/private/example/hidden"
        with self.assertRaises(StageCriteriaError) as malformed:
            require_stage_criteria(stage(), **(batch() | {"results": {private: CheckStatus.PASSED}}))
        self.assertNotIn(private, str(malformed.exception))
        with self.assertRaises(StageCriteriaDenied) as refused:
            require_stage_criteria(stage() | {"expected_results": [private]},
                                   **(batch() | {"outcomes": {private: CheckStatus.FAILED}}))
        self.assertNotIn(private, str(refused.exception))


if __name__ == "__main__":
    unittest.main()
