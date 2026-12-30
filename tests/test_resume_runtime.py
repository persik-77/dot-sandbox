"""Offline gates for the A021/A036 and A059/A064 boundaries.

Uses the unmodified release fixtures for setup only. No launcher, transport,
live execution, external project or untrusted code is run.
"""

from hashlib import sha256
import sqlite3
import unittest

from autopilot import task_journal, stage_attempts, action_reservations
from autopilot.contracts import CheckStatus, ConflictError, PolicyError, State, canonical_json, digest
from autopilot.goal_parser import parse_goal
from autopilot.sequential_run import ScenarioError, run_sequential
from autopilot.runtime import Meter, control
from autopilot.verification import Applied, Run, validate_export
import test_sequential_run as engine
import test_runtime as runtime
import test_regression_runtime as accounting
import test_regression_release as release_fixture
import test_verify as verification


class GoalBoundary(unittest.TestCase):
    def test_raw_and_parsed_ambiguity_stop_before_any_port(self):
        for text in ("fix it", "Исправь", "Goal: Fix sums\nConstraints:"):
            for goal in (text, parse_goal(text)):
                with self.subTest(text=text, raw=type(goal) is str):
                    ports = engine.Local()
                    run = engine.scenario(ports, goal=goal)
                    status = run_sequential(run)
                    self.assertIs(status["state"], State.NEEDS_INPUT)
                    self.assertEqual(status["reason"], "goal_needs_input")
                    self.assertEqual((ports.calls, ports.guard_calls), ([], []))

    def test_raw_inputs_use_the_same_a021_boundaries(self):
        for text in ("change\u202e target", "x" * 16385):
            with self.subTest(length=len(text)), self.assertRaises(ScenarioError):
                engine.scenario(engine.Local(), goal=text)

    def test_equivalent_goals_bind_the_same_normalized_request(self):
        text = "  Correct sums in the demo.\r\nConstraints: Do not rename the function.  "
        requests = []
        for goal in (text, parse_goal(text)):
            ports = engine.Local()
            status = run_sequential(engine.scenario(ports, goal=goal))
            self.assertIs(status["state"], State.COMPLETED)
            requests.append(ports.requests("prepare")[0])
        self.assertEqual(requests[0], requests[1])

    def test_repair_must_not_recycle_a_previously_failed_tree(self):
        ports = engine.Local()
        freeze, verify = ports.freeze, ports.verify
        trees = iter(map(digest, ("A", "B", "A")))

        def frozen(request):
            return freeze(request) | {"candidate_digest": next(trees)}

        def checked(request):
            row = verify(request)
            if len(ports.requests("verify")) < 3:
                row["results"]["unit"] = CheckStatus.FAILED
            return row

        ports.freeze, ports.verify = frozen, checked
        job = engine.scenario(ports, [engine.stage(attempts=3)], config={"profile": "Extended"})
        status = run_sequential(job)
        self.assertIs(status["state"], State.FAILED)
        self.assertEqual(status["reason"], "repair_unchanged")
        self.assertEqual(len(ports.requests("verify")), 2)
        self.assertFalse(ports.requests("export"))


class DurableBoundary(unittest.TestCase):
    def begin(self, *, preparing=True, **options):
        local = runtime.RuntimeTests()
        self.addCleanup(local.doCleanups)
        local.active(preparing=preparing, disk=True, **options)
        self.case = local
        self.pin = digest(local.binding)
        return local

    def book(self, **changes):
        kw = {"binding_digest": self.pin, "now_ms": 8, "available": True} | changes
        return self.case.runtime.reserve_prepared(runtime.INPUT, runtime.LIMIT, **kw)

    def close(self, **changes):
        opts = {"no_submission": True, "writers_stopped": True, "now_ms": 10} | changes
        return self.case.runtime.cancel_unsubmitted(self.pin, **opts)

    def unsent(self):
        local = self.begin(preparing=False)
        local.version = local.runtime.checkpoint("pre_send", now_ms=6)
        local.restart()
        return local

    def assert_empty(self, state):
        local = self.case
        self.assertEqual(local.state, state)
        for table in ("requests", "budgets"):
            self.assertEqual(local.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertIsNone(local.runtime.inspect(now_ms=12)["reference"])
        self.assertFalse(local.db.in_transaction)

    def test_existing_recovery_edges_cannot_restart_a_running_hold(self):
        local = self.unsent()
        with self.assertRaises(PolicyError):
            local.manage("resume", 7)
        with self.assertRaises(PolicyError):
            local.runtime.resume_preparation(self.pin, now_ms=8, available=True)
        with self.assertRaises(ConflictError):
            local.runtime.reconcile(None, Meter(0, 0, 0), now_ms=9, **runtime.READY)
        local.enter(State.RECOVERING, 10)
        with self.assertRaises(PolicyError):
            local.enter(State.RUNNING, 11, reconciled=True, approval_required=False)
        self.assert_empty("RECOVERING")

    def test_prepared_booking_is_atomic_even_when_last_write_fails(self):
        local = self.begin()
        before = task_journal.history(local.db, runtime.TASK)
        local.db.execute("""CREATE TEMP TRIGGER fail_booking BEFORE INSERT ON events
            WHEN NEW.kind = 'R46_BOOKED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.book()
        local.restart()
        self.assertEqual(task_journal.history(local.db, runtime.TASK), before)
        self.assert_empty("PREPARING")
        local.version = local.runtime.checkpoint("pre_send", now_ms=13)
        local.restart()
        local.version = local.runtime.resume_preparation(self.pin, now_ms=14, available=True)
        local.version, ref = self.book(now_ms=15)
        local.restart()
        self.assertEqual(ref["attempt_id"], local.binding["attempt_id"])
        self.assertEqual(local.runtime.inspect(now_ms=16)["reference"], ref)
        self.assertEqual(len(stage_attempts.attempt_history(local.db, runtime.TASK, "fix")), 1)

    def test_atomic_booking_rejects_bad_proof_deadline_and_over_budget(self):
        local = self.begin(approval=True, time_s=1, tool_calls=2)
        plan = self.case.binding["plan_digest"]
        for kwargs in ({"binding_digest": runtime.INPUT}, {"available": 1}, {"available": False},
                       {"approved_plan_digest": runtime.RESULT}, {"now_ms": 1000}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PolicyError):
                self.book(**({"approved_plan_digest": plan} | kwargs))
            self.assert_empty("PREPARING")

        with self.assertRaises(PolicyError):
            local.runtime.reserve_prepared(runtime.INPUT, Meter(3, 10, 20),
                                           binding_digest=self.pin, now_ms=12,
                                           available=True, approved_plan_digest=plan)
        self.assert_empty("PREPARING")

    def test_approval_required_by_a_later_stage_gates_the_entire_plan(self):
        local = accounting.RestartAccounting()
        self.addCleanup(local.doCleanups)
        local.setUp()
        local.move(State.ANALYZING, 1)
        local.move(State.PLANNING, 2)
        stages = [accounting.FIRST, accounting.SECOND | {"approval_required": True}]
        local.plan = digest({"version": 1, "task_id": accounting.TASK, "stages": stages})
        for row in stages:
            local.db.execute("INSERT INTO stages VALUES(?,?,?)",
                             (accounting.TASK, row["stage_id"], canonical_json(row)))
        local.move(State.PREPARING, 3, approval_required=True, approved=True)
        local.begin(stages[0], 4)
        args = dict(binding_digest=local.prepared_digest, now_ms=5, available=True)
        with self.assertRaises(PolicyError):
            local.runtime.reserve_prepared(runtime.INPUT, runtime.LIMIT, **args)
        self.assertEqual(local.runtime.inspect(now_ms=5)["state"], "PREPARING")
        local.version, ref = local.runtime.reserve_prepared(
            runtime.INPUT, runtime.LIMIT, approved_plan_digest=local.plan, **args)
        self.assertEqual(ref["attempt_id"], local.aid)

    def test_approval_is_rechecked_and_a_lost_ack_never_grants_a_second_booking(self):
        local = self.begin(approval=True)
        old = local.runtime
        with self.assertRaises(PolicyError):
            self.book()
        self.assert_empty("PREPARING")
        local.version, ref = self.book(approved_plan_digest=local.binding["plan_digest"])
        with self.assertRaises(ConflictError):
            old.reserve_prepared(runtime.INPUT, runtime.LIMIT, binding_digest=self.pin,
                                 now_ms=9, available=True)
        local.restart()
        with self.assertRaises(ConflictError):
            local.runtime.reserve(runtime.INPUT, runtime.LIMIT, now_ms=10)
        local.version = local.runtime.checkpoint("ack_lost", now_ms=11)
        local.restart()
        with self.assertRaises(PolicyError):
            self.close(now_ms=12)
        receipt = ref | {"result_digest": runtime.RESULT}
        local.version = local.runtime.reconcile(receipt, runtime.ACTUAL, now_ms=13, **runtime.READY)
        self.assertEqual(local.state, "VERIFYING")
        self.assertEqual(action_reservations.lookup(local.db, ref["request_id"])["status"], "ACKNOWLEDGED")
        self.assertEqual(local.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        self.assertEqual(local.runtime.inspect(now_ms=14)["reserved"]["tool_calls"], 2)

    def test_explicit_cancellation_closes_only_the_exact_unsubmitted_attempt(self):
        local = self.unsent()
        for change in ({"writers_stopped": 1}, {"no_submission": False}, {"no_submission": None}):
            with self.subTest(change=change), self.assertRaises(PolicyError):
                self.close(**change)
        with self.assertRaises(PolicyError):
            local.runtime.cancel_unsubmitted(runtime.RESULT, now_ms=10, writers_stopped=True,
                                             no_submission=True)
        self.assert_empty("PAUSED")
        local.version = self.close()
        local.restart()
        self.assertEqual(local.state, "CANCELLED")
        row, = stage_attempts.attempt_history(local.db, runtime.TASK, "fix")
        self.assertEqual((row["status"], row["ended_ms"]), ("CANCELLED", 10))
        self.assertEqual(row["attempt_id"], local.binding["attempt_id"])
        self.assertEqual(local.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
        with self.assertRaises(PolicyError):
            control(local.db, local.fence, local.version, "resume", now_ms=11)

    def test_lost_pause_edge_but_durable_pre_send_hold_can_be_closed(self):
        local = self.begin(preparing=False)
        with self.assertRaises(PolicyError):
            self.close()
        local.db.execute("""CREATE TEMP TRIGGER fail_pause BEFORE INSERT ON events
            WHEN NEW.kind = 'STATE_CHANGED' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            local.runtime.checkpoint("pre_send", now_ms=6)
        local.restart()
        self.assert_empty("RUNNING")
        with self.assertRaises(PolicyError):
            local.runtime.reserve(runtime.INPUT, runtime.LIMIT, now_ms=9)
        local.version = self.close()
        self.assertEqual(local.state, "CANCELLED")

    def test_locked_edge_requires_a_transaction_and_retains_graph_checks(self):
        local = self.begin()
        args = (local.db, local.fence, local.version, State.COMPLETED, {}, 5)
        with self.assertRaises(ConflictError):
            task_journal.transition_locked(*args)
        with self.assertRaises(PolicyError), task_journal.transaction(local.db):
            task_journal.transition_locked(*args)
        self.assert_empty("PREPARING")

    def test_interrupted_cancellation_keeps_hold_and_open_attempt(self):
        local = self.unsent()
        local.db.execute("""CREATE TEMP TRIGGER stop_cancel BEFORE UPDATE ON attempts
            BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.close()
        local.restart()
        self.assert_empty("PAUSED")
        self.assertEqual(local.runtime.inspect(now_ms=11)["last_checkpoint"], "pre_send")
        self.assertEqual(stage_attempts.attempt_history(local.db, runtime.TASK, "fix")[0]["status"], "OPEN")


class EvidenceBoundary(unittest.TestCase):
    def test_same_check_detects_the_unrepaired_preimage(self):
        before = tuple((path, *pair) for path, pair in verification.BASE.items())
        checks = tuple((path, *pair) for path, pair in verification.PROTECTED.items())
        observation = Run("baseline", digest("preimage"), "baseline", "unit",
                          "offline", digest("check"), before, checks)
        receipt = release_fixture.check_files(observation)
        self.assertEqual((receipt.test_count, receipt.skipped_count), (2, 0))
        self.assertEqual(receipt.exit_code, 1)
        self.assertIs(dict(receipt.cases)["case1"], CheckStatus.FAILED)
        self.assertIs(dict(receipt.cases)["case2"], CheckStatus.PASSED)

    def test_patch_replayed_from_preimage_only_and_export_revalidated(self):
        fixture = verification.Verify46()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        observed = []

        def replay(request):
            # Independent, deliberately narrow replay for one single-line text edit.
            files = {path: (body, mode) for path, body, mode in request.baseline}
            header, old, new, hunk, removed, added = request.patch.splitlines(keepends=True)
            self.assertEqual(header, b"diff --git a/src/value.txt b/src/value.txt\n")
            self.assertEqual(old, b"--- a/src/value.txt\n")
            self.assertEqual(new, b"+++ b/src/value.txt\n")
            self.assertEqual(hunk, b"@@ -1 +1 @@\n")
            self.assertEqual((removed[:1], added[:1]), (b"-", b"+"))
            self.assertEqual(files["src/value.txt"], (removed[1:], False))
            files["src/value.txt"] = (added[1:], False)
            return Applied(request.request_id, request.binding_digest, True, files)

        def runner(request):
            observed.append((request.phase, request.check_id))
            return release_fixture.check_files(request)

        verifier = fixture.make(replay=replay, runner=runner)
        proof = fixture.verify(verifier)
        self.assertTrue(proof.passed)
        self.assertEqual(observed, [(phase, name) for phase in ("candidate", "replay")
                                    for name in sorted(verification.SUITES)])
        target = verifier.export(fixture.store, binding=proof.binding)
        report = validate_export(target, binding=proof.binding)
        self.assertEqual(report["changed_paths"], ["src/value.txt"])
        self.assertEqual(report["test_count_per_pass"], 3)
        self.assertEqual(report["artifacts"]["tests.log"], proof.tests_digest)
        self.assertEqual(report["artifacts"]["changes.patch"],
                         sha256(verification.PATCH).hexdigest())
        result_hash = sha256((target / "result.json").read_bytes()).hexdigest()
        self.assertEqual(target.name, "result-" + result_hash)
