"""Offline engine regressions. Real contracts, SQLite in memory, no live adapters."""

import json
import unittest
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from autopilot import db_schema, task_journal, stage_attempts, action_reservations, task_ownership, direct_config, goal_parser, source_pin, plan_format, stage_gates
from autopilot import stage_graph, plan_approval, stage_selector, executor_contract, stage_results, task_queue, sequential_run, chat_guard, reply_correlation, direct_handoff
from autopilot.contracts import Binding, CheckStatus as Check, State, canonical_json, digest


COMMIT, TREE = "a" * 40, "b" * 40
FILE, BASE = "answer.txt", b"4\n"
PATCH = b"--- a/answer.txt\n+++ b/answer.txt\n@@ -1 +1 @@\n-4\n+"
REFERENCE = ("task_id", "stage_id", "attempt_id", "request_id", "input_digest")


def sha(raw):
    return sha256(raw).hexdigest()


def git_read(project, *args):
    """Only these four observations exist in the fixture; no Git process."""
    return {
        ("demo", "show-ref", "--verify", "--hash", "--", "refs/heads/main"): COMMIT + "\n",
        ("demo", "cat-file", "-t", COMMIT): "commit\n",
        ("demo", "rev-parse", "--verify", "--end-of-options", COMMIT + "^{tree}"): TREE + "\n",
        ("demo", "cat-file", "-t", TREE): "tree\n",
    }[(project, *args)].encode()


def manifest(reference, patch):
    return dict(reference, status="SUCCEEDED", artifacts=[{
        "name": "patch", "path": "changes.patch", "size_bytes": len(patch),
        "digest": sha(patch),
    }])


def collect(reference, evidence, patch, **extra):
    return stage_results.collect_result(
        reference, evidence, expected_artifacts={"patch": "changes.patch"},
        artifacts={"changes.patch": patch}, max_bytes=1024, cancelled=False,
        writers_stopped=True, frozen=True, **extra,
    )


class OfflineFiles:
    """A single immutable candidate. A claimed success still needs a real check."""

    def __init__(self, answer, approval, stale):
        self.stale = stale
        self.answer = answer
        self.approval = approval
        self.calls = []
        self.exported = {}

    def ports(self):
        return sequential_run.Ports(self.guard, self.prepare, self.execute, self.lookup,
                          self.freeze, self.verify, self.export)

    def guard(self, request):
        return (request.task_id == self.approval.task_id and request.data["route"] == "direct"
                and self.approval.facts()["approved"])

    def prepare(self, request):
        self.calls.append("prepare")
        data = request.data
        return dict(request.reference(), source_commit=COMMIT, baseline_digest=sha(BASE),
                    parent_digest=sha(BASE), workspace_id=digest(request.reference()),
                    isolated=True, scope_valid=data["stage"]["grants"]["editable"] == (FILE,))

    def execute(self, request):
        self.calls.append("execute")
        self.stage = request.data["stage"]
        self.reference = request.reference()
        self.patch = PATCH + self.answer
        self.evidence = manifest(self.reference, self.patch)
        return dict(self.reference, next_state=State.VERIFYING, result_digest=digest(self.evidence))

    def lookup(self, request):
        self.calls.append("lookup")
        return None

    def freeze(self, request):
        self.calls.append("freeze")
        self.snapshot = self.answer
        return dict(request.reference(), writers_stopped=True, frozen=True,
                    candidate_digest=sha(self.snapshot), patch_digest=sha(self.patch))

    def verify(self, request):
        self.calls.append("verify")
        data = request.data
        self.result = collect(self.reference, self.evidence, self.patch)
        self.binding = Binding(**data["binding"])
        stage = data["stages"][-1]
        # Independent oracle: the same predicate must fail on the original bytes.
        expected = f"{2 + 3}\n".encode()
        check = Check.PASSED if BASE != expected == self.snapshot else Check.FAILED
        self.log = f"sum: {check.value}\n".encode()
        observed = replace(
            self.binding, attempt_id="stale" if self.stale else self.result.attempt_id,
            candidate_digest=sha(self.snapshot), patch_digest=self.result.artifacts[0].digest,
        )
        self.evaluation = stage_gates.evaluate_stage_criteria(
            stage, current_binding=self.binding, evidence_binding=observed,
            results={"sum": check}, outcomes={"patch": Check.PASSED},
            criteria={"The sum is five": check},
            approved=self.approval.facts()["approved"], cancelled=False,
        )
        current = (self.binding == observed
                   and data["result_digest"] == self.result.result_digest
                   and self.result.attempt_id == self.binding.attempt_id
                   and self.result.next_state == State.VERIFYING.value)
        return dict(
            request.reference(), binding_digest=self.evaluation.binding_digest,
            results=dict(self.evaluation.results), tests_digest=sha(self.log), test_count=1,
            skipped_count=0, criteria_met=self.evaluation.passed, binding_current=current,
            source_unchanged=self.binding.source_commit == COMMIT, protected_unchanged=True,
            scope_valid=stage["allowed_paths"] == (FILE,), suite_valid=True,
            replay_passed=self.patch.startswith(PATCH) and self.patch[len(PATCH):] == self.snapshot,
        )

    def export(self, request):
        self.calls.append("export")
        summary = canonical_json(asdict(self.result)).encode()
        self.exported = {"changes.patch": self.patch, "tests.log": self.log, "result.json": summary}
        return dict(request.reference(), binding_digest=self.evaluation.binding_digest,
                    binding_current=request.data["binding"] == asdict(self.binding),
                    artifacts_valid=self.evaluation.passed,
                    artifacts={name: sha(raw) for name, raw in self.exported.items()})


class EngineJoint(unittest.TestCase):
    def setUp(self):
        self.goal = goal_parser.parse_goal(
            "Goal: Correct 2 + 3 in answer.txt\nAcceptance: The sum is five")
        self.assertIs(self.goal.next_state, State.PLANNING)
        self.source = source_pin.snapshot_source("demo", "main", git=git_read)
        self.policy = {"mode": "Standard", "readable": [FILE], "editable": [FILE, "other.txt"],
                       "creatable": [], "protected": ["checks.py"]}
        self.config = direct_config.validate_config({"route": "direct", "limits": {"attempts_per_stage": 1}})
        self.plan = plan_format.validate_plan({
            "version": 1, "task_id": "job", "stages": [{
                "stage_id": "fix", "goal": self.goal.objective, "dependencies": [],
                "allowed_paths": [FILE], "expected_results": ["patch"], "required_checks": ["sum"],
                "completion_criteria": self.goal.acceptance_criteria, "max_attempts": 1,
                "approval_required": True,
            }],
        })
        self.stage, = self.plan["stages"]
        self.order = stage_graph.validate_dependencies(
            [(s["stage_id"], s["dependencies"]) for s in self.plan["stages"]])
        self.assertEqual(self.order, ("fix",))
        self.schedule = [stage_selector.Stage(
            self.stage["stage_id"], tuple(self.stage["dependencies"]),
            tuple(self.stage["required_checks"]), self.stage["max_attempts"],
            self.stage["approval_required"],
        )]
        self.pending = self.approval()
        self.assertIs(self.pending.target, State.APPROVAL_REQUIRED)
        self.assertEqual(self.pending.plan_digest, plan_format.plan_digest(self.plan))

    def approval(self, outcome=None):
        decisions = [] if outcome is None else [{
            "task_id": "job", "decision_id": "d1", "kind": "PLAN_APPROVAL",
            "binding_digest": self.pending.binding_digest, "approver_id": "owner",
            "outcome": outcome,
        }]
        return plan_approval.evaluate_plan_approval(
            "job", self.plan, revision=1, source_commit=self.source.source_commit,
            policy_digest=digest(self.policy), policy_requires_approval=False,
            approver_id="owner", decisions=decisions,
        )

    def run_goal(self, answer, outcome="APPROVED", *, stale=False):
        queue = task_queue.enqueue(task_queue.TaskQueue("demo", "queue"), self.plan["task_id"])
        queue = task_queue.reserve_next(queue, task_queue.select_next(queue), allowed=True)
        queue = task_queue.advance_task(queue, queue.head, self.goal.next_state, {})
        queue = task_queue.advance_task(queue, queue.head, self.pending.target, self.pending.facts())
        progress = dict.fromkeys(self.order)
        waiting = stage_selector.next_stage(self.schedule, progress, state=queue.head.state)
        self.assertIs(waiting.action, stage_selector.Action.WAIT)
        self.assertEqual(waiting.reason, "APPROVAL_REQUIRED")
        decision = self.approval(outcome)
        local = OfflineFiles(answer, decision, stale)
        run = sequential_run.Scenario(
            queue.head.task_id, self.goal.text, self.plan["stages"], local.ports(),
            source_commit=self.source.source_commit, baseline_digest=sha(BASE), image_id="local",
            verifier_digest=digest("exact-sum"), policy=self.policy, check_catalog=["sum"],
            config=self.config, approval_required=False, review_required=False,
        )
        pending = sequential_run.run_sequential(run)
        self.assertIs(pending["state"], queue.head.state)
        self.assertEqual(local.calls, [])
        if outcome == "APPROVED":
            decision.require_preparation()
            ready = stage_selector.next_stage(self.schedule, progress, state=queue.head.state,
                                    approved_for=waiting.stage_id)
            self.assertEqual((ready.action, ready.stage_id, ready.number),
                             (stage_selector.Action.START, "fix", 1))
        else:
            with self.assertRaises(plan_approval.ApprovalDenied):
                decision.require_preparation()
        result = sequential_run.run_sequential(
            run, decision=sequential_run.Decision(pending["challenge"], decision.facts()["approved"]))
        self.assertEqual(sequential_run.run_sequential(run), result)
        return result, local

    def test_goal_to_verified_artifact_digests(self):
        result, local = self.run_goal(b"5\n")
        self.assertIs(result["state"], State.COMPLETED, result["reason"])
        self.assertEqual(result["completed_stages"], self.order)
        self.assertEqual(local.calls, ["prepare", "execute", "freeze", "verify", "export"])
        self.assertEqual(local.stage["goal"], "Correct 2 + 3 in answer.txt")
        self.assertEqual(local.stage["expected_results"], ("patch",))
        self.assertEqual(local.binding.plan_digest, result["plan_digest"])
        self.assertEqual(local.binding.checks_digest, digest(["sum"]))
        self.assertEqual(local.evaluation.blockers, ())
        self.assertEqual(result["artifacts"], {
            "changes.patch": sha(PATCH + b"5\n"), "tests.log": sha(b"sum: PASSED\n"),
            "result.json": sha(canonical_json(asdict(local.result)).encode()),
        })
        ack, = [e for e in result["events"]
                if e["kind"] == "ACKNOWLEDGED" and e["action"] == "execute"]
        self.assertEqual(ack["result_digest"], local.result.result_digest)
        self.assertEqual(ack["request_id"], local.result.request_id)
        verified, = [e for e in result["events"] if e["kind"] == "STAGE_VERIFIED"]
        self.assertEqual(verified["binding_digest"], local.evaluation.binding_digest)

    def test_validly_hashed_wrong_answer_is_not_success(self):
        result, local = self.run_goal(b"6\n")
        self.assertEqual(local.result.status, "SUCCEEDED")
        self.assertEqual(local.evaluation.blockers, ("required_checks", "completion_criteria"))
        self.assertIs(result["state"], State.FAILED)
        self.assertEqual(result["reason"], "attempts_exhausted")
        self.assertEqual(result["completed_stages"], ())
        self.assertEqual(local.calls, ["prepare", "execute", "freeze", "verify"])
        self.assertEqual(result["artifacts"], {})
        self.assertEqual(local.exported, {})

    def test_correct_answer_from_a_stale_attempt_cannot_be_exported(self):
        result, local = self.run_goal(b"5\n", stale=True)
        self.assertIn("stale_evidence", local.evaluation.blockers)
        self.assertEqual(local.evaluation.results, (("sum", Check.NOT_RUN),))
        self.assertIs(result["state"], State.FAILED)
        self.assertEqual(result["reason"], "verification_invalid")
        self.assertEqual(result["artifacts"], {})
        self.assertEqual(local.calls, ["prepare", "execute", "freeze", "verify"])

    def test_rejected_plan_never_dispatches(self):
        result, local = self.run_goal(b"5\n", "REJECTED")
        self.assertIs(result["state"], State.CANCELLED)
        self.assertEqual(result["reason"], "decision_refused")
        self.assertEqual(local.calls, [])
        self.assertEqual(result["artifacts"], {})

    def prepared_attempt(self):
        """Use the journal, lease and allocator, not a pre-populated attempt row."""
        db = db_schema.connect(Path(":memory:"))
        self.addCleanup(db.close)
        with task_journal.transaction(db):
            db_schema.create_schema(db)
        task_journal.create_task(db, "job", "demo", self.config, 0)
        with task_journal.transaction(db):
            fence = task_ownership.claim(db, "job", "owner", "chat", "work", 0, 100)
            db.execute("INSERT INTO stages VALUES (?, ?, ?)",
                       ("job", "fix", canonical_json(self.stage)))
        approval = self.approval("APPROVED")
        approval.require_preparation()
        version = 0
        for state in (State.ANALYZING, self.goal.next_state, self.pending.target, approval.target):
            version = task_journal.transition(db, fence, version, state, approval.facts(), version + 1)
        self.target = dict(profile_id="profile", origin="https://example.invalid", window_id="win",
                           chat_key="chat", plugin_id="plugin", session_id="session",
                           address="https://example.invalid/chat")
        binding = dict(task_id="job", stage_id="fix", source_commit=self.source.source_commit,
                       plan_digest=approval.plan_digest, stage_digest=digest(self.stage),
                       policy_digest=digest(self.policy), chat_key="chat", workspace_key="work",
                       direct_target_digest=digest(self.target))
        with task_journal.transaction(db):
            attempt = stage_attempts.begin_attempt(db, "job", "fix", binding, 4)
            task_journal.append_event(db, "job", "ATTEMPT_OPENED", {"attempt_id": attempt}, 4)
        version = task_journal.transition(db, fence, version, State.RUNNING, approval.facts(), 5)
        row, = stage_attempts.attempt_history(db, "job", "fix")
        self.assertEqual(json.loads(row["binding_json"]), dict(binding, attempt_id=attempt))
        return db, fence, version, row

    def test_canonical_stage_binds_to_executor_without_grant_expansion(self):
        db, _, _, row = self.prepared_attempt()
        context = dict(task_id="job", stage_id="fix", attempt_id=row["attempt_id"],
                       number=row["number"], workspace_id="work", source_commit=COMMIT,
                       plan_digest=plan_format.plan_digest(self.plan))
        # Deliberately pass A025's exact output. A test-side rename of expected_results
        # or conversion of allowed_paths would conceal the integration regression.
        args = (self.stage, context, self.policy, self.config)
        body = executor_contract.execution_input(*args)
        self.assertEqual(body["stage"]["allowed_paths"],
                         {"read": [FILE], "edit": [FILE], "create": []})
        self.assertNotIn("other.txt", canonical_json(body))
        with task_journal.transaction(db):
            grant = action_reservations.reserve(db, row["attempt_id"], executor_contract.ACTION, digest(body), 6)
        reservation = action_reservations.lookup(db, grant[0])
        request = executor_contract.build_request(*args, reservation=reservation, grant=grant,
                                     approved=True, cancelled=False)
        self.assertEqual(request["input_digest"], digest(request["input"]))
        receipt = dict(request_id=request["request_id"], attempt_id=row["attempt_id"],
                       input_digest=request["input_digest"], status="SUBMITTED",
                       candidate_digest=sha(b"5\n"))
        self.assertEqual(executor_contract.validate_result(reservation, receipt, cancelled=False), receipt)
        with self.assertRaises(executor_contract.ExecutorConflict):
            executor_contract.validate_result(reservation, dict(receipt, input_digest="0" * 64), cancelled=False)

    def direct(self, draft):
        db, fence, version, row = self.prepared_attempt()
        binding = json.loads(row["binding_json"])
        proofs = dict(binding_digest=digest(binding), approved_plan_digest=binding["plan_digest"],
                      approval_required=True, cancelled=False, budget_available=True,
                      workspace_verified=True, scope_verified=True, dependencies_verified=True)
        offers, lookups, observations, denials = [], [], [], []
        signed = set()
        chat = {key: value for key, value in self.target.items() if key != "session_id"}

        def observe(target, challenge):
            sample = chat_guard.ChatObservation(
                challenge.request_id, target, 6, True, True, False, True, False,
                chat_guard.DraftStamp("rev1", len(draft), sha(draft)))
            observations.append(sample)
            signed.add(chat_guard.observation_message(challenge, sample))
            return sample, b"fixture"

        def verify(message, signature):
            return signature == b"fixture" and message in signed

        authority = SimpleNamespace(
            approved=lambda b: b.fence == fence and asdict(b.target) == chat,
            verify_observation=verify, verify_ownership=lambda *_: False,
        )
        guard = chat_guard.ChatGuard(db, observer=SimpleNamespace(observe=observe),
                              authority=authority, clock_ms=lambda: 6)

        def preflight(owner, target, key, fingerprint, *, deadline_ms):
            pin = chat_guard.ChatBinding(owner, chat_guard.ChatTarget(**target), key, fingerprint)
            try:
                return guard.check(pin, deadline_ms=deadline_ms).state == "EMPTY"
            except chat_guard.ChatDenied as exc:
                denials.append(str(exc))
                raise

        def offer(target, packet, *, deadline_ms):
            offers.append(packet)
            reference = {key: packet[key] for key in REFERENCE}
            body = dict(reference, kind="dot.direct.receipt.v1", route="direct",
                        target_digest=digest(target), status="ACCEPTED", sent_message_id="m1")
            signed.add(canonical_json(body).encode())
            return dict(body, signature=b"fixture")

        port = SimpleNamespace(offer=offer, lookup=lambda *args, **kw: lookups.append(args))
        kwargs = dict(expected_version=version, stage_id="fix", attempt_id=row["attempt_id"],
                      request_id="r1", policy=self.policy, proofs=proofs, target=self.target,
                      approved_target_digest=digest(self.target), port=port, guard=preflight,
                      verify=verify, clock_ms=lambda: 6, deadline_ms=50)
        first = direct_handoff.handoff_direct(db, fence, **kwargs)
        self.assertEqual(direct_handoff.handoff_direct(db, fence, **kwargs), first)
        self.assertEqual(len(observations), 1)
        self.assertEqual(denials, ["foreign or unproven draft; preserve it"] if draft else [])
        self.assertEqual(lookups, [])
        self.assertEqual(db.execute("SELECT state FROM tasks").fetchone()[0], "RUNNING")
        return first, offers, action_reservations.lookup(db, "r1")

    def test_foreign_draft_blocks_even_the_first_offer(self):
        result, offers, row = self.direct(b" ")
        self.assertEqual(result["status"], "NEEDS_INPUT")
        self.assertIsNone(result["sent_message_id"])
        self.assertIsNone(result["receipt_digest"])
        self.assertEqual(offers, [])
        self.assertEqual(row["status"], "INTENT")

    def test_direct_receipt_then_correlated_result_is_only_ready_to_verify(self):
        accepted, offers, row = self.direct(b"")
        self.assertEqual(accepted["status"], "ACCEPTED")
        self.assertEqual(row["status"], "ACKNOWLEDGED")
        self.assertEqual(row["result_digest"], accepted["receipt_digest"])
        packet, = offers
        self.assertEqual(packet["stage"], self.stage)
        self.assertEqual(packet["access"], {FILE: ["read", "edit"]})
        reference = {key: packet[key] for key in REFERENCE}
        self.assertEqual(reference, {key: accepted[key] for key in REFERENCE})
        route = {key: value for key, value in self.target.items() if key != "origin"}
        patch = PATCH + b"5\n"
        raw = canonical_json(manifest(reference, patch)).encode()
        response = dict(reference, **route, reply_to=accepted["sent_message_id"], message_id="m2",
                        role="assistant", final=True, status="SUCCEEDED", body_digest=sha(raw))
        signed = b"autopilot.a041.response.v1\0" + canonical_json(response).encode()
        proof = reply_correlation.correlate_response(
            reference, dict(response, signature=b"fixture"), body=raw,
            target=dict(route, sent_message_id=accepted["sent_message_id"]),
            verify=lambda message, sig: message == signed and sig == b"fixture",
            now_ms=7, deadline_ms=50, max_bytes=1024, authorized=True,
            draft_clear=True, cancelled=False,
        )
        self.assertEqual((proof.next_action, proof.body_digest), ("COLLECT", sha(raw)))
        result = collect(reference, json.loads(raw), patch)
        self.assertIs(State(result.next_state), State.VERIFYING)
        self.assertEqual(result.artifacts[0].digest, sha(patch))
        self.assertEqual(len({accepted["receipt_digest"], proof.receipt_digest,
                              result.result_digest}), 3)
        replay = collect(reference, json.loads(raw), patch,
                         previous_result_digest=result.result_digest)
        self.assertTrue(replay.replayed)
        self.assertIsNone(replay.next_state)
        with self.assertRaises(stage_results.ResultConflict):
            collect(reference, json.loads(raw), PATCH + b"6\n")

    # Keep Core imports local to the tests that require them. An incomplete
    # installation must fail visibly without suppressing the other regressions.
    def test_inventory_and_dependency_snapshot_pin_the_same_bytes(self):
        from autopilot import project_inventory, project_dependencies, workspace_tree

        blobs = [(FILE, BASE, False)]
        inventory = project_inventory.inventory_project(blobs, policy=self.policy)
        metadata = inventory["files"][FILE]
        pinned = {FILE: {key: metadata[key] for key in ("sha256", "executable")}}
        self.assertEqual(pinned[FILE]["sha256"], sha(BASE))
        dependencies = project_dependencies.analyze_dependencies({FILE: BASE}, expected_dependencies={})
        self.assertEqual(dependencies["snapshot_sha256"], digest({FILE: metadata["sha256"]}))
        kwargs = dict(task_id="job", stage_id="fix", attempt_id="trial",
                      source_commit=self.source.source_commit, expected_commit=COMMIT,
                      baseline_files=pinned, policy=self.policy, workspace_bytes=1024,
                      editable=self.stage["allowed_paths"])
        workspace = workspace_tree.prepare_workspace(blobs=blobs, **kwargs)
        self.assertEqual(workspace.baseline_digest, digest(pinned))
        self.assertEqual(workspace.contents(), {FILE: BASE})
        with self.assertRaises(workspace_tree.WorkspaceConflict):
            workspace_tree.prepare_workspace(blobs=[(FILE, b"6\n", False)], **kwargs)
        context = dict(task_id=workspace.task_id, stage_id=workspace.stage_id,
                       attempt_id=workspace.attempt_id, number=1,
                       workspace_id=workspace.workspace_id,
                       source_commit=workspace.source_commit, plan_digest=self.pending.plan_digest)
        execution = executor_contract.execution_input(self.stage, context, self.policy, self.config)
        self.assertEqual(execution["context"], context)
        self.assertEqual(execution["policy_digest"], workspace.policy_digest)
        self.assertEqual(execution["stage"]["allowed_paths"]["edit"], list(workspace.editable))

    def test_path_guard_and_workspace_limit_mcp_scope(self):
        from autopilot import target_paths, workspace_tree, mcp_adapter

        # A027 inspects the test's own existing regular file, never a checkout.
        path = Path(__file__).resolve()
        rules = dict(self.policy, readable=[path.name], editable=[])
        selected = target_paths.validate_paths(path.parent, "read", [path.name], rules)
        self.assertEqual(selected, (path.name,))
        with self.assertRaises(target_paths.PathDeniedError):
            target_paths.validate_path(path.parent, "edit", path.name, rules)
        source = path.read_bytes()
        workspace = workspace_tree.prepare_workspace(
            task_id="job", stage_id="fix", attempt_id="trial",
            source_commit=self.source.source_commit,
            expected_commit=COMMIT, blobs=[(selected[0], source, False)], policy=rules,
            baseline_files={path.name: {"sha256": sha(source), "executable": False}},
            workspace_bytes=len(source),
        )
        intents, calls = [], []

        def replayed_grant(client, intent):
            intents.append(intent)
            return "previous", False

        client = SimpleNamespace(send=lambda *args: calls.append(args))
        guard = SimpleNamespace(reserve=replayed_grant, acknowledge=self.fail)
        options = dict(guard=guard, workspace=workspace, policy=rules, max_bytes=1024)
        adapter = mcp_adapter.MCPAdapter(client, allowed_paths=selected, **options)
        with self.assertRaises(mcp_adapter.MCPConflict):
            adapter.discover("inventory")
        intent, = intents
        self.assertEqual(intent.workspace_id, workspace.workspace_id)
        self.assertEqual(intent.attempt_id, workspace.attempt_id)
        self.assertEqual(calls, [])
        with self.assertRaises(mcp_adapter.MCPDenied):
            mcp_adapter.MCPAdapter(client, allowed_paths=[path.name, "checks.py"], **options)


if __name__ == "__main__":
    unittest.main()
