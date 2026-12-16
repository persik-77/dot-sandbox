"""Two synthetic local jobs, no daemon, Hermes, external sender or project checkout."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from autopilot import a012, a014, a015, a017, a020, a032, a035, release
from autopilot.a009 import CheckStatus, State, canonical_json, digest
from autopilot.runtime46 import Meter, Supervisor
from autopilot.verify46 import Applied, Receipt, Snapshot, Verifier, validate_export


def now():
    return time.time_ns() // 1_000_000


class LocalCycle(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, {"autopilot.hermes_tools": None, "hermes": None}))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.state = self.home / "state"
        self.path = a020.state_path(self.state)
        self.goals = {}
        self.queue = a035.TaskQueue("demo", "offline")
        for value in ("green", "blue"):
            goal = f"Set the synthetic color in color.txt to {value}."
            row = release.command("start", state_root=self.state, project="demo", goal=goal)
            self.assertEqual((row["state"], row["route"]), ("CREATED", "direct"))
            self.goals[row["task_id"]] = (goal, value)
            self.queue = a035.enqueue(self.queue, row["task_id"])
        self.db = self.enterContext(closing(a012.connect(self.path)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)

    def deliver(self, *, wrong_goal=False, legacy=False):
        selected = a035.select_next(self.queue)
        tid = self.tid = selected.task_id
        goal, value = self.goals[tid]
        self.goal_file = self.path.parent / "goals" / (tid + ".txt")
        self.assertEqual(self.goal_file.read_text(encoding="utf-8"), goal)
        stamp = now()
        with a014.transaction(self.db):
            owner = a017.claim(self.db, tid, "local-test", "chat", "copy", stamp, 60_000)
            version = a014.transition_locked(self.db, owner, 0, State.ANALYZING, {}, stamp)
        self.queue = a035.reserve_next(self.queue, selected, allowed=True)
        for target, facts in ((State.PLANNING, {}), (State.PREPARING, {"approval_required": False})):
            version = a014.transition(self.db, owner, version, target, facts, stamp)
            self.queue = a035.advance_task(self.queue, self.queue.head, target, facts)
        stage = dict(stage_id="set", goal=goal, dependencies=[], allowed_paths=["color.txt"],
                     expected_results=["changes.patch"], required_checks=["color"],
                     completion_criteria=["matches"], approval_required=False, max_attempts=1)
        plan = digest(dict(version=1, task_id=tid, stages=[stage]))
        prep = dict(task_id=tid, stage_id="set", chat_key="chat", workspace_key="copy",
                    goal_digest=digest("Different local goal." if wrong_goal else goal),
                    plan_digest=plan, stage_digest=digest(stage))
        if legacy:
            del prep["goal_digest"]  # A015 also supports preparation without this extra pin.
        with a014.transaction(self.db):
            self.db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "set", canonical_json(stage)))
            aid = a015.begin_attempt(self.db, tid, "set", prep, stamp)
            a014.append_event(self.db, tid, "ATTEMPT_OPENED", {"attempt_id": aid}, stamp)
        baseline = b"red\n"
        expected = (value + "\n").encode()
        work = a032.prepare_workspace(
            task_id=tid, stage_id="set", attempt_id=aid, source_commit="d"*40, expected_commit="d"*40,
            blobs=[("color.txt", baseline, False)], workspace_bytes=4096, editable=("color.txt",),
            baseline_files={"color.txt": {"sha256": sha256(baseline).hexdigest(), "executable": False}},
            policy=dict(mode="Standard", readable=["color.txt"], editable=["color.txt"],
                        creatable=[], protected=["check.txt"]))
        version, ref = Supervisor(self.db, owner, version).reserve_prepared(
            digest(prep), Meter(10, 8192, 4096), binding_digest=digest(dict(prep, attempt_id=aid)),
            now_ms=stamp, available=True)
        self.queue = a035.advance_task(self.queue, self.queue.head, State.RUNNING,
                                        {"approval_required": False})
        # Only inert bytes. The executor receipt is not a test result.
        body = (b"diff --git a/color.txt b/color.txt\n--- a/color.txt\n+++ b/color.txt\n"
                b"@@ -1 +1 @@\n-red\n+" + expected)
        ack = dict(ref, result_digest=sha256(body).hexdigest())
        stopped = dict(writers_stopped=True, frozen=True)
        version = Supervisor(self.db, owner, version).reconcile(
            ack, Meter(1, len(body), 32), now_ms=now(), available=True, **stopped)
        self.queue = a035.advance_task(self.queue, self.queue.head, State.VERIFYING, stopped)
        self.sup = Supervisor(self.db, owner, version)
        self.assertEqual(version, self.queue.head.version)
        self.assertIsNone(a035.select_next(self.queue))
        store = self.home / tid
        store.mkdir(mode=0o700)
        info = store.stat()
        protected = {"check.txt": (expected, False)}
        snap = Snapshot(work.workspace_id, work.source_commit, {"color.txt": (baseline, False)},
                        {"color.txt": (expected, False)}, protected.copy(), True, True, True,
                        True, True, False, (info.st_dev, info.st_ino))
        phases = []

        def replay(req):
            self.assertEqual(req.baseline, (("color.txt", baseline, False),))
            self.assertEqual(req.patch, body)
            rebuilt = req.patch.split(b"\n-red\n+", 1)[1]
            return Applied(req.request_id, req.binding_digest, True, {"color.txt": (rebuilt, False)})

        def runner(req):
            phases.append(req.phase)
            match = (req.protected == (("check.txt", expected, False),) and
                     req.files == (("color.txt", expected, False),))
            status = CheckStatus.PASSED if match else CheckStatus.FAILED
            return Receipt(req.request_id, req.binding_digest, req.check_id,
                           int(not match), 1, 0, (("matches", status),))

        verifier = Verifier(executor_id="fixture", required={"color": ("matches",)},
                            protected=protected, plan_digest=plan, image_id="sha256:" + "a"*64,
                            verifier_digest="e"*64, max_attempts=1, observe=lambda: snap,
                            replay=replay, runner=runner, feedback=lambda _: False)
        result = verifier.verify(work, executor_id="fixture", patch=body)
        self.assertTrue(result.passed)
        self.assertEqual(phases, ["candidate", "replay"])
        self.binding = result.binding
        self.output = verifier.export(store, binding=result.binding)

    def review(self):
        return release.review_attempt(self.sup, self.output, binding=self.binding, now_ms=now())

    def no_handoff(self):
        before = a014.history(self.db, self.tid)
        self.assertEqual(release.validated_report(self.output, binding=self.binding)["status"], "PASSED")
        with self.assertRaises(release.ReleaseError) as err:
            self.review()
        self.assertEqual(err.exception.code, "conflict")
        self.assertNotIn(str(self.home), str(err.exception))
        self.assertEqual(a014.history(self.db, self.tid), before)
        self.assertIsNone(a035.select_next(self.queue))
        self.assertEqual([row["state"] for row in release.command("status", state_root=self.state)["tasks"]],
                         ["VERIFYING", "CREATED"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)

    def test_changed_goal_blocks_review_and_successor(self):
        self.deliver()
        self.goal_file.write_text("Set color.txt to purple.", encoding="utf-8")
        with self.assertRaises(release.ReleaseError):
            release.command("inspect", state_root=self.state, task_id=self.tid)
        self.no_handoff()

    def test_missing_goal_blocks_review_and_successor(self):
        self.deliver()
        self.goal_file.unlink()
        self.no_handoff()

    def test_nonprivate_goal_blocks_review_and_successor(self):
        self.deliver()
        self.goal_file.chmod(0o644)
        self.no_handoff()

    def test_mismatched_preparation_goal_blocks_review_and_successor(self):
        self.deliver(wrong_goal=True)
        self.no_handoff()

    def test_direct_cycle_requires_verified_handoff_before_second_task(self):
        completed = []
        while a035.select_next(self.queue) is not None:
            self.deliver(legacy=bool(completed))
            result = self.review()
            self.assertEqual((result["status"], result["task_id"]), ("PASSED", self.tid))
            self.assertEqual(self.sup.inspect(now_ms=now())["state"], "VERIFYING")
            self.assertIsNone(a035.select_next(self.queue))
            # The test is the trusted coordinator of exactly one synthetic stage.
            # review_attempt is read-only. Commit the fenced transition separately.
            record = validate_export(self.output, binding=self.binding)
            facts = dict(approval_required=False, review_required=False, cancelled=False,
                         writers_stopped=True, frozen=True, binding_current=True,
                         source_unchanged=True, scope_valid=record["changed_paths"] == ["color.txt"],
                         protected_unchanged=True, suite_valid=record["test_count_per_pass"] == 1,
                         replay_passed=record["replay_passed"], artifacts_valid=True,
                         all_stages_done=True, required_checks=["color"],
                         results={k: CheckStatus(v) for k, v in record["results"].items()})
            queued = a035.advance_task(self.queue, self.queue.head, State.COMPLETED, facts)
            with a014.transaction(self.db):
                stamp = now()
                version = a014.transition_locked(self.db, self.sup.fence, self.sup.version,
                                                  State.COMPLETED, facts, stamp)
                a015.finish_attempt(self.db, self.binding.attempt_id, "SUCCEEDED", stamp)
                a017.release(self.db, self.sup.fence, stamp)
            self.assertEqual(version, queued.entries[len(completed)].version)
            self.queue = queued
            completed.append(self.tid)
            with self.assertRaises(release.ReleaseError):
                self.review()
        self.assertEqual(completed, list(self.goals))
        self.assertEqual([row["state"] for row in release.command("status", state_root=self.state)["tasks"]],
                         ["COMPLETED", "COMPLETED"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)
        self.assertIsNone(self.queue.head)
