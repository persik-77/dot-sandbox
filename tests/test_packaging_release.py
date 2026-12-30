"""J4-1: local evidence must remain private and tied to the original goal store."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time
import unittest

from autopilot import db_schema, task_journal, stage_attempts, task_ownership, state_location, workspace_tree, release
from autopilot.contracts import CheckStatus, State, canonical_json, digest
from autopilot.runtime import Meter, Supervisor
from autopilot.verification import Applied, Receipt, Snapshot, Verifier


def now():
    return time.time_ns() // 1_000_000


class ReleaseMerge(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        self.root = self.home / "state"
        self.goal = "Change the synthetic title in title.txt to Sun."
        self.tid = release.command("start", state_root=self.root, project="demo",
                                   goal=self.goal)["task_id"]
        self.path = state_location.state_path(self.root)
        self.db = self.enterContext(closing(db_schema.connect(self.path)))

    def test_public_names_are_exact_not_prefix_matches(self):
        kinds = ("LOCAL_GOAL_PINNED_NOTE", "STATE_CHANGED_123", "OWNER_RECONCILED_X")
        with task_journal.transaction(self.db):
            for kind in kinds:
                task_journal.append_event(self.db, self.tid, kind, {"note": "opaque-note"}, now())
        before = task_journal.history(self.db, self.tid)
        result = release.command("history", task_id=self.tid, state_root=self.root)
        self.assertEqual(task_journal.history(self.db, self.tid), before)
        self.assertEqual([e.kind for e in before[-3:]], list(kinds))
        self.assertEqual(result["events"][-3:], [
            {"seq": e.seq, "at_ms": e.at_ms, "kind": "EXTENSION"} for e in before[-3:]])
        self.assertIn("LOCAL_GOAL_PINNED", [e["kind"] for e in result["events"]])
        for private in (*kinds, self.goal, "opaque-note", str(self.root)):
            self.assertNotIn(private, json.dumps(result))

    def test_byte_identical_goal_symlink_revokes_only_local_review(self):
        db, tid, at = self.db, self.tid, now()
        with task_journal.transaction(db):
            fence = task_ownership.claim(db, tid, "fixture", "slot", "copy", at, 60_000)
        version = 0
        for state in (State.ANALYZING, State.PLANNING, State.PREPARING):
            proof = {"approval_required": False} if state == State.PREPARING else {}
            version = task_journal.transition(db, fence, version, state, proof, at)
        stage = dict(stage_id="title", goal=self.goal, dependencies=[],
                     allowed_paths=["title.txt"], expected_results=["a patch"],
                     required_checks=["title"], completion_criteria=["matches"],
                     approval_required=False, max_attempts=1)
        plan = digest(dict(version=1, task_id=tid, stages=[stage]))
        prep = dict(task_id=tid, stage_id="title", chat_key="slot", workspace_key="copy",
                    goal_digest=digest(self.goal), plan_digest=plan, stage_digest=digest(stage))
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "title", canonical_json(stage)))
            aid = stage_attempts.begin_attempt(db, tid, "title", prep, at)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": aid}, at)
        version, ref = Supervisor(db, fence, version).reserve_prepared(
            digest(prep), Meter(8, 4096, 4096), binding_digest=digest(dict(prep, attempt_id=aid)),
            now_ms=at, available=True)
        patch = (b"diff --git a/title.txt b/title.txt\n--- a/title.txt\n+++ b/title.txt\n"
                 b"@@ -1 +1 @@\n-Moon\n+Sun\n")
        receipt = dict(ref, result_digest=sha256(patch).hexdigest())
        version = Supervisor(db, fence, version).reconcile(
            receipt, Meter(1, len(patch), 32), now_ms=now(), available=True,
            writers_stopped=True, frozen=True)
        sup = Supervisor(db, fence, version)
        source = {"title.txt": (b"Moon\n", False)}
        protected = {"check.txt": (b"Sun\n", False)}
        work = workspace_tree.prepare_workspace(
            task_id=tid, stage_id="title", attempt_id=aid,
            source_commit="a"*40, expected_commit="a"*40,
            blobs=[("title.txt", *source["title.txt"])], workspace_bytes=4096,
            baseline_files={"title.txt": {"sha256": sha256(b"Moon\n").hexdigest(),
                                          "executable": False}}, editable=("title.txt",),
            policy=dict(mode="Standard", readable=["title.txt"], editable=["title.txt"],
                        creatable=[], protected=["check.txt"]))
        store = self.home / "artifacts"
        store.mkdir(mode=0o700)
        info = store.stat()
        snapshot = Snapshot(work.workspace_id, work.source_commit, source,
                            {"title.txt": (b"Sun\n", False)}, protected.copy(),
                            True, True, True, True, True, False, (info.st_dev, info.st_ino))

        def replay(req):
            self.assertEqual(req.baseline, (("title.txt", b"Moon\n", False),))
            self.assertEqual(req.patch, patch)
            value = req.patch.split(b"\n-Moon\n+", 1)[1]
            return Applied(req.request_id, req.binding_digest, True, {"title.txt": (value, False)})

        def runner(req):
            self.assertEqual(req.protected, (("check.txt", b"Sun\n", False),))
            self.assertEqual(req.files, (("title.txt", req.protected[0][1], False),))
            return Receipt(req.request_id, req.binding_digest, req.check_id,
                           0, 1, 0, (("match", CheckStatus.PASSED),))

        verifier = Verifier(executor_id="fixture", required={"title": ("match",)},
                            protected=protected, plan_digest=plan, image_id="sha256:" + "d"*64,
                            verifier_digest="e"*64, max_attempts=1, observe=lambda: snapshot,
                            replay=replay, runner=runner, feedback=lambda _: False)
        result = verifier.verify(work, executor_id="fixture", patch=patch)
        self.assertTrue(result.passed)
        export = verifier.export(store, binding=result.binding)

        def review():
            return release.review_attempt(sup, export, binding=result.binding, now_ms=now())

        self.assertEqual(review()["status"], "PASSED")
        before = task_journal.history(db, tid)
        goal = self.path.parent / "goals" / (tid + ".txt")
        original = goal.rename(goal.with_suffix(".original"))
        goal.symlink_to(original.name)
        self.assertEqual(goal.read_bytes(), self.goal.encode())
        self.assertEqual(release.validated_report(export, binding=result.binding)["status"], "PASSED")
        with self.assertRaises(release.ReleaseError) as err:
            review()
        self.assertEqual(err.exception.code, "conflict")
        self.assertNotIn(str(goal), str(err.exception))
        self.assertFalse(db.in_transaction)
        self.assertEqual(task_journal.history(db, tid), before)
        self.assertEqual(sup.inspect(now_ms=now())["state"], "VERIFYING")
