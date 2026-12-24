"""A036 offline contract tests; the only adapters here are in-memory fakes."""

from copy import deepcopy
from dataclasses import replace
import unittest

from autopilot.contracts import CheckStatus as Check, State, digest
from autopilot.sequential_run import (
    Decision, DecisionError, Ports, Scenario, ScenarioError, run_sequential,
)


def stage(name="fix", *, deps=(), paths=("src/notify.py",), checks=("unit",), attempts=1):
    return {
        "stage_id": name, "goal": "Preserve the public interface",
        "dependencies": deps, "allowed_paths": paths,
        "expected_results": ["Notification delivered"], "required_checks": checks,
        "completion_criteria": ["No missed notification"], "max_attempts": attempts,
        "approval_required": False,
    }


def policy():
    return {
        "mode": "Standard", "readable": ["README.md"], "editable": ["src/notify.py"],
        "creatable": ["tests/test_notify.py"], "protected": ["protected/check.py"],
    }


class Local:
    """No clock, filesystem, commands or transport. Never interprets a goal."""

    def __init__(self):
        self.calls = []
        self.saved = {}
        self.guard_calls = []

    def ports(self):
        return Ports(self.guard, self.prepare, self.execute, self.lookup,
                     self.freeze, self.verify, self.export)

    def guard(self, request):
        self.guard_calls.append(request.action)
        return True

    def reply(self, request, **fields):
        self.calls.append(request)
        return {**request.reference(), **fields}

    def prepare(self, request):
        data = request.data
        return self.reply(
            request, source_commit=data["source_commit"], baseline_digest=data["baseline_digest"],
            parent_digest=data["parent_digest"], workspace_id="w" + request.attempt_id,
            isolated=True, scope_valid=True,
        )

    def execute(self, request):
        receipt = self.reply(request, next_state=State.VERIFYING,
                             result_digest=digest(["collected", request.input_digest]))
        self.saved[request.request_id] = deepcopy(receipt)
        return receipt

    def lookup(self, request):
        self.calls.append(replace(request, action="lookup"))
        return self.saved.get(request.request_id)

    def freeze(self, request):
        data = request.data
        writable = data["stage"]["grants"]["editable"] or data["stage"]["grants"]["creatable"]
        candidate = digest(["tree", request.attempt_id]) if writable else data["parent_digest"]
        return self.reply(request, writers_stopped=True, frozen=True,
                          candidate_digest=candidate, patch_digest=digest(["patch", candidate]))

    def verify(self, request):
        data = request.data
        checks = data["required_checks"]
        return self.reply(
            request, binding_digest=data["binding_digest"], binding_current=True,
            results={key: Check.PASSED for key in reversed(checks)},
            test_count=len(checks), skipped_count=0,
            tests_digest=digest(["log", request.input_digest]),
            criteria_met=True, source_unchanged=True, scope_valid=True,
            protected_unchanged=True, suite_valid=True, replay_passed=True,
        )

    def export(self, request):
        data = request.data
        return self.reply(
            request, binding_digest=data["binding_digest"], binding_current=True,
            artifacts_valid=True, artifacts={
                "changes.patch": data["binding"]["patch_digest"],
                "tests.log": data["proof"]["tests_digest"],
                "result.json": digest(["summary", request.input_digest]),
            },
        )

    def actions(self):
        return [r.action for r in self.calls]

    def requests(self, action):
        return [r for r in self.calls if r.action == action]


def scenario(fake, stages=None, **overrides):
    options = {
        "task_id": "job1", "goal": "Fix skipped notifications",
        "stages": [stage()] if stages is None else stages,
        "source_commit": "a" * 40, "baseline_digest": digest("initial"),
        "image_id": "offline", "verifier_digest": digest("verifier"),
        "policy": policy(), "config": {}, "check_catalog": ["unit", "regression"],
        "approval_required": False, "review_required": False, "ports": fake.ports(),
    }
    return Scenario(**(options | overrides))


def change(fake, action, **updates):
    original = getattr(fake, action)

    def altered(request):
        return original(request) | updates

    setattr(fake, action, altered)


def crash(_request):
    raise RuntimeError("internal detail: /private/test/never-log")


class SequentialTests(unittest.TestCase):
    def test_end_to_end_dependency_chain_rechecks_earlier_requirements(self):
        fake = Local()
        plan = [
            stage("fix", deps=["test"]),
            stage("test", paths=["tests/test_notify.py"], checks=["regression"]),
        ]
        run = scenario(fake, plan)
        result = run_sequential(run)
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(result["completed_stages"], ("test", "fix"))
        self.assertEqual(fake.actions(),
                         ["prepare", "execute", "freeze", "verify"] * 2 + ["export"])
        self.assertEqual([e["state"] for e in result["events"] if e["kind"] == "TRANSITION"], [
            State.ANALYZING, State.PLANNING, State.PREPARING, State.RUNNING, State.VERIFYING,
            State.PREPARING, State.RUNNING, State.VERIFYING, State.COMPLETED,
        ])
        first, final = fake.requests("verify")
        self.assertEqual(first.data["required_checks"], ("regression",))
        self.assertEqual(final.data["required_checks"], ("regression", "unit"))
        self.assertEqual(first.data["binding"]["candidate_digest"],
                         fake.requests("prepare")[1].data["parent_digest"])
        self.assertEqual(final.data["binding"]["source_commit"], "a" * 40)
        self.assertEqual(final.data["binding"]["checks_digest"], digest(["regression", "unit"]))
        self.assertEqual(result["artifacts"]["changes.patch"],
                         final.data["binding"]["patch_digest"])
        self.assertEqual(set(result["artifacts"]), {"tests.log", "changes.patch", "result.json"})
        self.assertEqual({r.data["route"] for r in fake.calls}, {"direct"})
        intents = [e for e in result["events"] if e["kind"] == "INTENT"]
        acks = [e for e in result["events"] if e["kind"] == "ACKNOWLEDGED"]
        self.assertEqual(len(intents), 9)
        self.assertEqual(len({e["request_id"] for e in intents}), 9)
        for intent, ack in zip(intents, acks, strict=True):
            self.assertLess(intent["seq"], ack["seq"])
            self.assertEqual(intent["request_id"], ack["request_id"])
            self.assertEqual(intent["input_digest"], ack["input_digest"])

    def test_independent_regression_oracle_before_and_after(self):
        # A tiny data-only notification model. The same check must reproduce
        # the defect on the base, pass on the fix, and pass on a clean replay.
        initial = {"queue": ["notice"], "skip_first": True}
        frozen = {}
        observations = []

        def notifications(tree):
            return tree["queue"][int(tree["skip_first"]):]

        def freeze(request):
            fixed = dict(initial, skip_first=False)
            frozen[request.attempt_id] = fixed
            return fake.reply(request, writers_stopped=True, frozen=True,
                              candidate_digest=digest(fixed),
                              patch_digest=digest({"skip_first": False}))

        def verify(request):
            candidate = frozen[request.attempt_id]
            replay = dict(deepcopy(initial), skip_first=False)
            observations.extend(map(notifications, (initial, candidate, replay)))
            reply = Local.verify(fake, request)
            reply["binding_current"] = (
                digest(candidate) == request.data["binding"]["candidate_digest"]
            )
            reply["replay_passed"] = replay == candidate and notifications(replay) == ["notice"]
            reply["results"]["unit"] = Check.PASSED if notifications(candidate) else Check.FAILED
            return reply

        fake = Local()
        fake.freeze, fake.verify = freeze, verify
        result = run_sequential(scenario(fake, baseline_digest=digest(initial)))
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(observations, [[], ["notice"], ["notice"]])
        self.assertTrue(initial["skip_first"])

    def test_stable_order_detached_inputs_and_repeated_result(self):
        plan = [stage("z"), stage("a")]
        fake = Local()
        run = scenario(fake, plan)
        plan[0]["required_checks"] = []
        result = run_sequential(run)
        self.assertEqual(result["completed_stages"], ("a", "z"))
        fresh = run_sequential(scenario(Local(), [
            dict(reversed(list(stage(key).items()))) for key in ("a", "z")
        ]))
        self.assertEqual(result, fresh)
        result["artifacts"].clear()
        result["events"][0]["kind"] = "forged"
        self.assertEqual(run_sequential(run), fresh)
        self.assertEqual(len(fake.calls), 9)
        other = Local()
        run_sequential(scenario(other, [stage("a"), stage("z")], task_id="other"))
        self.assertNotEqual(fake.requests("execute")[0].request_id,
                            other.requests("execute")[0].request_id)

    def test_invalid_inputs_and_empty_plan_never_reach_ports(self):
        for bad in (
            {"stages": []}, {"stages": [stage(), stage()]}, {"stages": "stage"},
            {"stages": [stage("a"), stage("b", deps=["missing"])]},
            {"stages": [stage("a", deps=["b"]), stage("b", deps=["a"])]},
            {"stages": [stage("a", deps=["a"])]}, {"stages": [stage(attempts=True)]},
            {"stages": [stage(attempts=3)]}, {"stages": [stage(checks=[])]},
            {"stages": [stage(checks=["unit", "unit"])]}, {"stages": [stage(checks=["foreign"])]},
            {"stages": [stage() | {"approval_required": 0}]},
            {"stages": [stage() | {"completion_criteria": []}]},
            {"stages": [stage() | {"expected_results": []}]},
            {"stages": [stage() | {"route": "other"}]},
            {"goal": "   "}, {"goal": "\ud800"}, {"task_id": "../private"},
            {"source_commit": "abc"}, {"baseline_digest": "X" * 64},
            {"approval_required": 1}, {"review_required": None}, {"check_catalog": []},
            {"config": {"route": "other"}}, {"config": {"limits": {"parallelism": 2}}},
            {"stages": [stage("a"), stage("b")], "config": {"limits": {"stages": 1}}},
        ):
            fake = Local()
            with self.subTest(bad=bad), self.assertRaises(ScenarioError):
                scenario(fake, **bad)
            self.assertFalse(fake.calls)
            self.assertFalse(fake.guard_calls)

    def test_untrusted_path_cannot_grant_access(self):
        for path in ("../escape", "/outside", "src/*.py", "src/./file", "protected/check.py"):
            rules = policy()
            rules["editable"].append(path)
            with self.subTest(path=path), self.assertRaises(ScenarioError):
                scenario(Local(), [stage(paths=[path])], policy=rules)
        with self.assertRaises(ScenarioError):
            scenario(Local(), [stage(paths=["new.py"])])
        with self.assertRaises(ScenarioError):
            scenario(Local(), [stage(paths=["README.md"])], config={"mode": "Research"},
                     policy=policy() | {"mode": "Research"})

    def test_read_only_is_not_a_wildcard(self):
        fake = Local()
        self.assertIs(run_sequential(scenario(fake, [stage(paths=[])]))["state"], State.COMPLETED)
        self.assertFalse(any(fake.requests("execute")[0].data["stage"]["grants"].values()))
        fake = Local()
        change(fake, "freeze", candidate_digest=digest("modified"))
        result = run_sequential(scenario(fake, [stage(paths=[])]))
        self.assertIs(result["state"], State.FAILED)
        self.assertNotIn("verify", fake.actions())

    def test_approval_and_review_bind_distinct_decisions_and_do_not_redispatch(self):
        fake = Local()
        run = scenario(fake, [stage() | {"approval_required": True}], review_required=True)
        waiting = run_sequential(run)
        self.assertIs(waiting["state"], State.APPROVAL_REQUIRED)
        self.assertEqual(waiting, run_sequential(run))
        for bad in (Decision("wrong", True), Decision(waiting["challenge"], 1), True):
            with self.assertRaises(DecisionError):
                run_sequential(run, decision=bad)
        self.assertFalse(fake.calls)
        grant = Decision(waiting["challenge"], True)
        review = run_sequential(run, decision=grant)
        self.assertIs(review["state"], State.REVIEW_REQUIRED)
        self.assertEqual(review, run_sequential(run))
        with self.assertRaises(DecisionError):
            run_sequential(run, decision=grant)
        self.assertNotIn("export", fake.actions())
        result = run_sequential(run, decision=Decision(review["challenge"], True))
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(len(fake.requests("execute")), 1)
        self.assertEqual(len(fake.requests("export")), 1)

    def test_refusal_cancellation_and_no_success_after_cancel(self):
        for gate in ("approval_required", "review_required"):
            fake = Local()
            run = scenario(fake, **{gate: True})
            pending = run_sequential(run)
            denied = run_sequential(run, decision=Decision(pending["challenge"], False))
            self.assertIs(denied["state"], State.CANCELLED)
            self.assertNotIn("export", fake.actions())
            self.assertEqual(len(fake.calls), 0 if gate == "approval_required" else 4)
            self.assertEqual(denied, run_sequential(run))
        fake = Local()
        run = scenario(fake)
        self.assertIs(run_sequential(run, cancel=True)["state"], State.CANCELLED)
        self.assertIs(run_sequential(run)["state"], State.CANCELLED)
        self.assertFalse(fake.calls)

    def test_guard_unmeasurable_or_refused_never_grants_operation(self):
        for refused in (False, None, 1, "True"):
            fake = Local()
            fake.guard = lambda request: refused if request.action == "execute" else True
            run = scenario(fake)
            self.assertIs(run_sequential(run)["state"], State.PAUSED)
            self.assertIs(run_sequential(run)["state"], State.PAUSED)
            self.assertEqual(fake.actions(), ["prepare"])
            self.assertIs(run_sequential(run, cancel=True)["state"], State.CANCELLED)
        fake = Local()
        fake.guard = crash
        self.assertIs(run_sequential(scenario(fake))["state"], State.PAUSED)
        self.assertFalse(fake.calls)

    def test_prepare_and_freeze_must_supply_bound_proofs(self):
        for phase, updates in (
            ("prepare", {"isolated": False}), ("prepare", {"scope_valid": False}),
            ("prepare", {"source_commit": "b" * 40}),
            ("prepare", {"parent_digest": digest("wrong")}),
            ("prepare", {"baseline_digest": digest("wrong")}),
            ("prepare", {"workspace_id": "/private"}),
            ("freeze", {"writers_stopped": 1}), ("freeze", {"writers_stopped": False}),
            ("freeze", {"frozen": False}), ("freeze", {"candidate_digest": "bad"}),
        ):
            with self.subTest(phase=phase, updates=updates):
                fake = Local()
                change(fake, phase, **updates)
                result = run_sequential(scenario(fake))
                self.assertIs(result["state"], State.FAILED)
                self.assertNotIn("verify", fake.actions())
                if phase == "prepare":
                    self.assertNotIn("execute", fake.actions())
        fake = Local()
        change(fake, "prepare", workspace_id="reused")
        result = run_sequential(scenario(fake, [stage("a"), stage("b")]))
        self.assertIs(result["state"], State.FAILED)
        self.assertEqual(len(fake.requests("execute")), 1)

    def test_lost_receipt_lookup_reconciles_exactly_once(self):
        fake = Local()
        seen = []

        def lost(request):
            seen.append(run.snapshot()["events"][-1])
            Local.execute(fake, request)
            request.data["stage"]["allowed_paths"] = ("foreign",)
            raise ConnectionError("lost")

        fake.execute = lost
        run = scenario(fake)
        result = run_sequential(run)
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(seen[0]["kind"], "INTENT")
        self.assertEqual(fake.actions(),
                         ["prepare", "execute", "lookup", "freeze", "verify", "export"])
        lookup = fake.requests("lookup")[0]
        self.assertEqual(lookup.request_id, seen[0]["request_id"])
        self.assertEqual(lookup.input_digest, seen[0]["input_digest"])
        self.assertEqual(lookup.data["stage"]["allowed_paths"], ("src/notify.py",))
        self.assertEqual(run_sequential(run), result)
        self.assertEqual(len(fake.requests("execute")), 1)

    def test_missing_receipt_fences_and_stops_without_a_duplicate(self):
        fake = Local()

        def lost(request):
            fake.calls.append(request)
            return None

        fake.execute = lost
        run = scenario(fake, [stage(attempts=2)])
        result = run_sequential(run)
        self.assertIs(result["state"], State.NEEDS_INPUT)
        self.assertEqual(run_sequential(run), result)
        self.assertEqual(fake.actions(), ["prepare", "execute", "lookup", "freeze"])
        self.assertEqual(result["completed_stages"], ())
        self.assertEqual(fake.requests("execute")[0].data["reserved_actions"],
                         ("execute", "lookup", "freeze"))
        fake = Local()
        fake.execute, fake.freeze = lost, crash
        result = run_sequential(scenario(fake))
        self.assertIs(result["state"], State.NEEDS_INPUT)
        self.assertEqual(result["reason"], "dispatch_and_freeze_unconfirmed")

    def test_execution_cannot_grant_completion_or_supply_another_attempt(self):
        bad = [{"next_state": v} for v in (State.COMPLETED, "VERIFYING", None)]
        bad += [{k: "foreign"} for k in (
            "task_id", "stage_id", "request_id", "attempt_id", "input_digest", "result_digest",
        )]
        bad.append({"approval_required": False})
        for updates in bad:
            with self.subTest(updates=updates):
                fake = Local()
                change(fake, "execute", **updates)
                result = run_sequential(scenario(fake))
                self.assertIs(result["state"], State.NEEDS_INPUT)
                self.assertEqual(fake.actions(), ["prepare", "execute", "freeze"])
        for state in (State.FAILED, State.CANCELLED, State.NEEDS_INPUT):
            fake = Local()
            change(fake, "execute", next_state=state)
            result = run_sequential(scenario(fake, [stage(attempts=2)]))
            self.assertIs(result["state"], state)
            self.assertEqual(fake.actions(), ["prepare", "execute", "freeze"])

    def test_all_mandatory_checks_and_proofs_are_required(self):
        invalid = [{name: False} for name in (
            "source_unchanged", "scope_valid", "protected_unchanged", "suite_valid",
            "replay_passed", "binding_current", "criteria_met",
        )]
        invalid += [{"results": {"unit": status}} for status in Check if status is not Check.PASSED]
        invalid += [
            {"results": {}}, {"results": {"unit": "PASSED"}},
            {"results": {"unit": Check.PASSED, "unknown": Check.PASSED}},
            {"binding_digest": digest("stale")}, {"test_count": True}, {"test_count": 0},
            {"skipped_count": 1}, {"criteria_met": 1}, {"tests_digest": "wrong"},
        ]
        for updates in invalid:
            with self.subTest(updates=updates):
                fake = Local()
                change(fake, "verify", **updates)
                run = scenario(fake, [stage("a"), stage("b", deps=["a"])])
                result = run_sequential(run)
                self.assertIs(result["state"], State.FAILED)
                self.assertEqual(result["completed_stages"], ())
                self.assertEqual(fake.actions(), ["prepare", "execute", "freeze", "verify"])
                self.assertFalse(result["artifacts"])
                self.assertEqual(run_sequential(run), result)

    def test_later_candidate_can_invalidate_an_earlier_check(self):
        fake = Local()

        def regression(request):
            reply = Local.verify(fake, request)
            if request.stage_id == "b":
                reply["results"]["unit"] = Check.FAILED
            return reply

        fake.verify = regression
        result = run_sequential(scenario(fake, [stage("a"), stage("b", checks=["regression"])]))
        self.assertIs(result["state"], State.FAILED)
        self.assertNotIn("export", fake.actions())

    def test_bounded_repair_requires_fresh_proof_and_same_local_executor(self):
        fake = Local()

        def flaky(request):
            reply = Local.verify(fake, request)
            if len(fake.requests("verify")) == 1:
                reply["results"]["unit"] = Check.FAILED
                reply["replay_passed"] = False
            return reply

        fake.verify = flaky
        result = run_sequential(scenario(fake, [stage(attempts=2)]))
        self.assertIs(result["state"], State.COMPLETED)
        first, retry = fake.requests("execute")
        self.assertNotEqual(first.attempt_id, retry.attempt_id)
        self.assertNotEqual(first.request_id, retry.request_id)
        self.assertEqual(retry.data["repair"]["failed_checks"], ("unit",))
        self.assertEqual(len(fake.requests("verify")), 2)
        proofs = [e for e in result["events"] if e["kind"] == "CHECKS"]
        self.assertNotEqual(proofs[0]["binding_digest"], proofs[1]["binding_digest"])
        self.assertEqual(retry.data["repair"]["tests_digest"], proofs[0]["tests_digest"])

    def test_exhaustion_no_progress_and_stale_receipt(self):
        for cause in ("exhausted", "unchanged", "stale"):
            fake = Local()
            saved = []

            def fail(request):
                reply = Local.verify(fake, request)
                if cause == "stale" and saved:
                    return saved[0]
                reply["results"]["unit"] = Check.FAILED
                saved.append(reply)
                return reply

            fake.verify = fail
            if cause == "unchanged":
                change(fake, "freeze", candidate_digest=digest("unchanged"))
            result = run_sequential(scenario(fake, [stage(attempts=2)]))
            self.assertIs(result["state"], State.FAILED)
            self.assertEqual(len(fake.requests("execute")), 2)
            self.assertEqual(len(fake.requests("verify")), 1 if cause == "unchanged" else 2)
            self.assertNotIn("export", fake.actions())

    def test_verification_interruption_and_export_failure_do_not_leak_or_retry(self):
        for phase in ("prepare", "freeze", "verify", "export"):
            with self.subTest(phase=phase):
                fake = Local()
                setattr(fake, phase, crash)
                run = scenario(fake)
                result = run_sequential(run)
                self.assertIs(result["state"], State.FAILED)
                self.assertFalse(result["artifacts"])
                self.assertNotIn("/private", repr(result))
                count = len(fake.calls)
                self.assertEqual(run_sequential(run), result)
                self.assertEqual(count, len(fake.calls))

    def test_export_after_review_must_still_match_verified_candidate(self):
        for updates in (
            {"artifacts_valid": False}, {"binding_current": False},
            {"binding_digest": digest("other")}, {"artifacts": {}},
            {"artifacts": {name: digest("stale") for name in
                           ("changes.patch", "tests.log", "result.json")}},
        ):
            fake = Local()
            change(fake, "export", **updates)
            run = scenario(fake, review_required=True)
            pending = run_sequential(run)
            result = run_sequential(run, decision=Decision(pending["challenge"], True))
            self.assertIs(result["state"], State.FAILED)
            self.assertFalse(result["artifacts"])

    def test_invalid_port_or_reentrant_run(self):
        fake = Local()
        with self.assertRaises(ScenarioError):
            scenario(fake, ports=replace(fake.ports(), verify=fake.execute))
        with self.assertRaises(ScenarioError):
            scenario(fake, ports=replace(fake.ports(), guard=None))
        seen = []

        def nested(request):
            try:
                run_sequential(run)
            except ScenarioError:
                seen.append("refused")
            return Local.execute(fake, request)

        fake.execute = nested
        run = scenario(fake)
        self.assertIs(run_sequential(run)["state"], State.COMPLETED)
        self.assertEqual(seen, ["refused"])
        self.assertEqual(len(fake.requests("execute")), 1)


if __name__ == "__main__":
    unittest.main()
