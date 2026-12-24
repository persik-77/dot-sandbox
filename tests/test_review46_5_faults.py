"""A096/A097: offline fault injection against the real A036 orchestrator.

Port replies are explicitly synthetic. These tests are neither a live queue nor
a process-restart, network, isolation or export integration test. The tests do
not use any of the candidate's existing test helpers.
"""

import unittest

from autopilot.contracts import CheckStatus, State
from autopilot.sequential_run import Decision, Ports, Scenario, run_sequential


class StopVerification(BaseException):
    """Interrupt one local test callback, never a real process."""


class FixturePorts:
    """Synthetic component boundaries with observable order and request IDs."""

    def __init__(self, fault=None):
        self.fault = fault
        self.calls = []
        self.refs = []
        self.guards = []
        self.workspaces = []

    def as_ports(self):
        return Ports(self.guard, self.prepare, self.execute, self.lookup,
                     self.freeze, self.verify, self.export)

    def guard(self, request):
        self.guards.append(request.action)
        return not (self.fault == "budget" and request.action == "execute")

    def record(self, action, request, **fields):
        self.calls.append(action)
        self.refs.append(request.reference())
        return request.reference() | fields

    def prepare(self, request):
        workspace = "fixture-" + request.attempt_id
        self.workspaces.append(workspace)
        return self.record(
            "prepare", request, workspace_id=workspace, isolated=self.fault != "not_isolated",
            source_commit=request.data["source_commit"],
            baseline_digest=request.data["baseline_digest"],
            parent_digest=request.data["parent_digest"], scope_valid=True,
        )

    def execute(self, request):
        state = State.CANCELLED if self.fault == "cancel" else State.VERIFYING
        result = self.record("execute", request, next_state=state, result_digest="e" * 64)
        if self.fault in ("lost_unknown", "lost_found", "lookup_unavailable"):
            raise TimeoutError("synthetic: after simulated send, before receipt")
        return result

    def lookup(self, request):
        result = self.record("lookup", request, next_state=State.VERIFYING,
                             result_digest="e" * 64)
        if self.fault == "lookup_unavailable":
            raise TimeoutError("synthetic: no lookup service")
        return result if self.fault == "lost_found" else None

    def freeze(self, request):
        return self.record("freeze", request, writers_stopped=self.fault != "still_writing",
                           frozen=True, candidate_digest="c" * 64, patch_digest="d" * 64)

    def verify(self, request):
        proof = self.record(
            "verify", request, binding_digest=request.data["binding_digest"],
            results={"unit": CheckStatus.PASSED}, tests_digest="f" * 64,
            test_count=1, skipped_count=0, criteria_met=True, binding_current=True,
            source_unchanged=True, scope_valid=True, protected_unchanged=True,
            suite_valid=True, replay_passed=True,
        )
        if self.fault == "interrupt_verify":
            raise StopVerification()
        if self.fault == "verify_timeout":
            raise TimeoutError("synthetic verifier timeout")
        if self.fault == "zero_tests":
            proof["test_count"] = 0
        if self.fault == "skipped":
            proof["skipped_count"] = 1
        if self.fault in ("binding_current", "source_unchanged", "scope_valid",
                          "protected_unchanged", "suite_valid", "replay_passed"):
            proof[self.fault] = False
        return proof

    def export(self, request):
        proof = self.record(
            "export", request, binding_digest=request.data["binding_digest"],
            binding_current=True, artifacts_valid=True,
            artifacts={"changes.patch": "d" * 64, "tests.log": "f" * 64,
                       "result.json": "7" * 64},
        )
        if self.fault == "export_error":
            raise OSError("synthetic export failure")
        if self.fault == "partial":
            del proof["artifacts"]["tests.log"]
        if self.fault == "stale_export":
            proof["artifacts"]["changes.patch"] = "9" * 64
        return proof


def scenario(ports, *, approval=False, review=False, name="first"):
    stage = dict(stage_id="fix", goal="Correct a fixture", dependencies=[],
                 allowed_paths=["app.py"], expected_results=["edit"],
                 required_checks=["unit"], completion_criteria=["fixture matches"],
                 max_attempts=1, approval_required=approval)
    policy = dict(mode="Continuous", readable=["app.py"], editable=["app.py"],
                  creatable=[], protected=["checks.py"])
    return Scenario(
        name, "Check the offline fixture", [stage], ports.as_ports(),
        source_commit="1" * 40, baseline_digest="a" * 64,
        image_id="fixture", verifier_digest="b" * 64, policy=policy,
        check_catalog=["unit"], config={"mode": "Continuous"},
        approval_required=approval, review_required=review,
    )


class OfflineFailures(unittest.TestCase):
    def assert_quiet(self, job, ports, state):
        before = (list(ports.calls), list(ports.guards), list(ports.refs))
        for _ in range(3):
            result = run_sequential(job)
            self.assertIs(result["state"], state)
            if state is not State.COMPLETED:
                self.assertEqual(result["artifacts"], {})
        self.assertEqual((ports.calls, ports.guards, ports.refs), before)

    def test_idle_reads_do_not_dispatch_after_success(self):
        ports = FixturePorts()
        job = scenario(ports)
        result = run_sequential(job)
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(ports.calls, ["prepare", "execute", "freeze", "verify", "export"])
        self.assertEqual(set(result["artifacts"]), {"changes.patch", "tests.log", "result.json"})
        self.assert_quiet(job, ports, State.COMPLETED)

    def test_unknown_receipt_holds_work_without_duplicate_or_fake_success(self):
        for fault in ("lost_unknown", "lookup_unavailable"):
            with self.subTest(fault=fault):
                ports = FixturePorts(fault)
                job = scenario(ports)
                result = run_sequential(job)
                self.assertIs(result["state"], State.NEEDS_INPUT)
                self.assertEqual(ports.calls, ["prepare", "execute", "lookup", "freeze"])
                self.assertEqual(ports.refs[1], ports.refs[2])
                dispatch = [e for e in result["events"] if e.get("action") == "execute"]
                self.assertEqual([e["kind"] for e in dispatch], ["INTENT"])
                self.assertEqual(dispatch[0]["request_id"], ports.refs[1]["request_id"])
                self.assert_quiet(job, ports, State.NEEDS_INPUT)

    def test_correlated_lookup_continues_without_resending(self):
        ports = FixturePorts("lost_found")
        job = scenario(ports)
        result = run_sequential(job)
        self.assertIs(result["state"], State.COMPLETED)
        self.assertEqual(ports.calls, ["prepare", "execute", "lookup", "freeze", "verify", "export"])
        self.assertEqual(ports.refs[1], ports.refs[2])
        dispatch = [e for e in result["events"] if e.get("action") == "execute"]
        self.assertEqual([e["kind"] for e in dispatch], ["INTENT", "ACKNOWLEDGED"])
        self.assertEqual({e["request_id"] for e in dispatch}, {ports.refs[1]["request_id"]})
        self.assert_quiet(job, ports, State.COMPLETED)

    def test_verifier_interruption_does_not_restart_the_attempt(self):
        ports = FixturePorts("interrupt_verify")
        job = scenario(ports)
        with self.assertRaises(StopVerification):
            run_sequential(job)
        self.assertIs(job.snapshot()["state"], State.FAILED)
        self.assertEqual(ports.calls, ["prepare", "execute", "freeze", "verify"])
        self.assert_quiet(job, ports, State.FAILED)

    def test_invalid_or_incomplete_verification_cannot_export(self):
        for fault in ("verify_timeout", "zero_tests", "skipped", "source_unchanged",
                      "protected_unchanged", "binding_current", "scope_valid",
                      "suite_valid", "replay_passed"):
            with self.subTest(fault=fault):
                ports = FixturePorts(fault)
                job = scenario(ports)
                result = run_sequential(job)
                self.assertIs(result["state"], State.FAILED)
                self.assertEqual(ports.calls, ["prepare", "execute", "freeze", "verify"])
                self.assert_quiet(job, ports, State.FAILED)

    def test_failed_or_incomplete_export_never_publishes_success(self):
        for fault in ("export_error", "partial", "stale_export"):
            with self.subTest(fault=fault):
                ports = FixturePorts(fault)
                job = scenario(ports)
                result = run_sequential(job)
                self.assertIs(result["state"], State.FAILED)
                self.assertEqual(ports.calls, ["prepare", "execute", "freeze", "verify", "export"])
                self.assertNotIn(State.COMPLETED, [e["state"] for e in result["events"]])
                self.assert_quiet(job, ports, State.FAILED)

    def test_preconditions_stop_before_effects_and_cancel_stops_writers(self):
        for fault, steps, expected in (
            ("not_isolated", ["prepare"], State.FAILED),
            ("budget", ["prepare"], State.PAUSED),
            ("still_writing", ["prepare", "execute", "freeze"], State.FAILED),
            ("cancel", ["prepare", "execute", "freeze"], State.CANCELLED),
        ):
            with self.subTest(fault=fault):
                ports = FixturePorts(fault)
                job = scenario(ports)
                self.assertIs(run_sequential(job)["state"], expected)
                self.assertEqual(ports.calls, steps)
                self.assert_quiet(job, ports, expected)

    def test_continuous_mode_respects_both_decisions(self):
        ports = FixturePorts()
        job = scenario(ports, approval=True, review=True)
        planned = run_sequential(job)
        self.assertIs(planned["state"], State.APPROVAL_REQUIRED)
        self.assertEqual(ports.calls, [])
        self.assert_quiet(job, ports, State.APPROVAL_REQUIRED)
        verified = run_sequential(job, decision=Decision(planned["challenge"], True))
        self.assertIs(verified["state"], State.REVIEW_REQUIRED)
        self.assertEqual(ports.calls, ["prepare", "execute", "freeze", "verify"])
        self.assert_quiet(job, ports, State.REVIEW_REQUIRED)
        stopped = run_sequential(job, decision=Decision(verified["challenge"], False))
        self.assertIs(stopped["state"], State.CANCELLED)
        self.assertNotIn("export", ports.calls)
        self.assert_quiet(job, ports, State.CANCELLED)

    def test_two_independent_scenarios_never_reuse_request_or_attempt_ids(self):
        # The harness explicitly drives each instance. This is not a daemon test.
        pairs = []
        for name in ("first", "second"):
            ports = FixturePorts()
            result = run_sequential(scenario(ports, name=name))
            self.assertIs(result["state"], State.COMPLETED)
            self.assertEqual({r["task_id"] for r in ports.refs}, {name})
            pairs.append(ports)
        a, b = pairs
        for key in ("request_id", "attempt_id"):
            self.assertTrue({r[key] for r in a.refs}.isdisjoint(r[key] for r in b.refs))
        self.assertTrue(set(a.workspaces).isdisjoint(b.workspaces))


if __name__ == "__main__":
    unittest.main()
