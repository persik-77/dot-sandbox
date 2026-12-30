"""Independent offline gate for the two release.py changes, not a live check.

Run from a disposable checkout. The registration, ledger, verifier and export
are real local implementations. The one-line patch, ACK, replay and checks are
inert fixtures. No transport, external executable or service is involved.
"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time
import unittest

from autopilot import db_schema, task_journal, stage_attempts, task_ownership, state_location, goal_parser, workspace_tree, release
from autopilot.contracts import CheckStatus, State, canonical_json, digest
from autopilot.runtime import Meter, Supervisor, control
from autopilot.verification import Applied, Receipt, Snapshot, Verifier


GOAL = "Set the fixture count in count.txt to seven."
OTHER = "Set the fixture count in count.txt to eight."
PATCH = (b"diff --git a/count.txt b/count.txt\n"
         b"--- a/count.txt\n+++ b/count.txt\n@@ -1 +1 @@\n-6\n+7\n")
CHECKS = {"count": ("exact_value",)}
REFERENCE = {"checks/wanted.txt": (b"7\n", False)}


def now():
    return time.time_ns() // 1_000_000


class ReleaseComposition(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd()))
        self.home = Path(root)
        self.state = self.home / "state"
        start = release.command("start", state_root=self.state, project="count", goal=GOAL)
        self.assertEqual(start["state"], "CREATED")
        self.tid = start["task_id"]
        path = state_location.state_path(self.state)
        self.db = self.enterContext(closing(db_schema.connect(path)))
        self.saved_goal = path.parent / "goals" / (self.tid + ".txt")
        self.assertEqual(self.saved_goal.read_bytes(), GOAL.encode())

    def call(self, operation):
        return release.command(operation, state_root=self.state, task_id=self.tid)

    def test_only_standard_history_events_keep_their_names(self):
        before = self.call("history")["events"]
        self.assertEqual(before[0]["kind"], "CREATED")
        self.assertIn("LOCAL_GOAL_PINNED", [e["kind"] for e in before])
        kinds = ("LOCAL_GOAL_PINNED_CUSTOM", "DEMO_COLOR", "R46_SHARED_LABEL")
        with task_journal.transaction(self.db):
            saved = [task_journal.append_event(self.db, self.tid, name,
                                       {"annotation": "opaque fixture"}, now()) for name in kinds]
        after = self.call("history")["events"]
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(after[len(before):], [
            {"seq": e.seq, "at_ms": e.at_ms, "kind": "EXTENSION"} for e in saved])
        self.assertEqual(list(task_journal.history(self.db, self.tid))[-len(saved):], saved)
        self.assertNotIn("opaque fixture", json.dumps(after))

    def export(self, *, prepared_goal=None):
        db, tid, at = self.db, self.tid, now()
        with task_journal.transaction(db):
            owner = task_ownership.claim(db, tid, "review", "fixture", "copy", at, 60_000)
        version = 0
        for state in (State.ANALYZING, State.PLANNING, State.PREPARING):
            proof = {"approval_required": False} if state == State.PREPARING else {}
            version = task_journal.transition(db, owner, version, state, proof, at)
        stage = {"stage_id": "count", "goal": GOAL, "dependencies": [],
                 "allowed_paths": ["count.txt"], "expected_results": ["one patch"],
                 "required_checks": list(CHECKS), "completion_criteria": ["seven"],
                 "approval_required": False, "max_attempts": 2}
        plan = digest({"version": 1, "task_id": tid, "stages": [stage]})
        prep = dict(task_id=tid, stage_id="count", chat_key="fixture", workspace_key="copy",
                    plan_digest=plan, stage_digest=digest(stage))
        if prepared_goal is not None:
            prep["goal_digest"] = goal_parser.parse_goal(prepared_goal).goal_digest
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "count", canonical_json(stage)))
            self.aid = stage_attempts.begin_attempt(db, tid, "count", prep, at)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": self.aid}, at)
        version = task_journal.transition(db, owner, version, State.RUNNING, {"approval_required": False}, at)
        supervisor = Supervisor(db, owner, version)
        ref = supervisor.reserve(digest(prep), Meter(5, 4096, 4096), now_ms=at)
        ack = dict(ref, result_digest=sha256(PATCH).hexdigest())
        version = supervisor.reconcile(ack, Meter(1, len(PATCH), 64), now_ms=at,
                                       available=True, writers_stopped=True, frozen=True)
        self.sup = Supervisor(db, owner, version)
        self.assertEqual(self.sup.inspect(now_ms=now())["state"], "VERIFYING")
        source = {"count.txt": (b"6\n", False)}
        work = workspace_tree.prepare_workspace(
            task_id=tid, stage_id="count", attempt_id=self.aid, source_commit="a"*40,
            expected_commit="a"*40, blobs=[("count.txt", b"6\n", False)], workspace_bytes=4096,
            baseline_files={"count.txt": {"sha256": sha256(b"6\n").hexdigest(),
                                          "executable": False}}, editable=("count.txt",),
            policy={"mode": "Standard", "readable": tuple(source), "editable": ["count.txt"],
                    "creatable": [], "protected": list(REFERENCE)})
        dest = self.home / "proof"
        dest.mkdir(mode=0o700)
        st = dest.stat()
        snap = Snapshot(work.workspace_id, work.source_commit, source,
                        {"count.txt": (b"7\n", False)}, dict(REFERENCE),
                        True, True, True, True, True, False, (st.st_dev, st.st_ino))
        phases = []

        def replay(request):
            self.assertEqual(request.patch, PATCH)
            self.assertEqual(request.baseline, (("count.txt", b"6\n", False),))
            result = str(int(request.baseline[0][1]) + 1).encode() + b"\n"
            return Applied(request.request_id, request.binding_digest, True,
                           {"count.txt": (result, False)})

        def runner(request):
            phases.append(request.phase)
            valid = (request.protected == (("checks/wanted.txt", b"7\n", False),)
                     and request.files == (("count.txt", request.protected[0][1], False),))
            status = CheckStatus.PASSED if valid else CheckStatus.FAILED
            return Receipt(request.request_id, request.binding_digest, request.check_id,
                           int(not valid), 1, 0, (("exact_value", status),))

        verifier = Verifier(executor_id="fixture", required=CHECKS, protected=REFERENCE,
                            plan_digest=plan, image_id="sha256:" + "a"*64, verifier_digest="b"*64,
                            max_attempts=2, observe=lambda: snap, replay=replay,
                            runner=runner, feedback=lambda _: False)
        result = verifier.verify(work, executor_id="fixture", patch=PATCH)
        self.assertTrue(result.passed)
        self.assertEqual(phases, ["candidate", "replay"])
        self.binding = result.binding
        self.directory = verifier.export(dest, binding=result.binding)
        self.assertEqual(self.standalone()["status"], "PASSED")

    def standalone(self):
        return release.validated_report(self.directory, binding=self.binding)

    def review(self):
        return release.review_attempt(self.sup, self.directory, binding=self.binding, now_ms=now())

    def expect_refusal(self):
        before = task_journal.history(self.db, self.tid)
        self.assertEqual(self.standalone()["status"], "PASSED")
        with self.assertRaises(release.ReleaseError) as err:
            self.review()
        self.assertIn(err.exception.code, ("conflict", "unavailable"))
        self.assertNotIn(str(self.home), str(err.exception))
        self.assertEqual(task_journal.history(self.db, self.tid), before)
        self.assertFalse(self.db.in_transaction)
        self.assertNotEqual(self.call("report")["report"]["status"], "PASSED")

    def test_current_explicit_pin_is_valid_until_cancellation(self):
        self.export(prepared_goal=GOAL)
        self.assertEqual(self.review(), self.standalone())
        self.assertEqual(self.call("report")["report"]["status"], "UNAVAILABLE")
        control(self.db, self.sup.fence, self.sup.version, "cancel", now_ms=now())
        self.expect_refusal()

    def test_minimal_preparation_retains_the_registration(self):
        self.export()
        self.assertEqual(self.review(), self.standalone())
        self.assertEqual(self.call("inspect")["state"], "VERIFYING")

    def test_other_prepared_goal_is_not_a_current_export(self):
        self.export(prepared_goal=OTHER)
        self.expect_refusal()

    def test_changed_goal_after_export_requires_new_evidence(self):
        self.export(prepared_goal=GOAL)
        self.assertEqual(self.review(), self.standalone())
        self.saved_goal.write_bytes(OTHER.encode())
        with self.assertRaises(release.ReleaseError):
            self.call("inspect")
        self.expect_refusal()

    def test_missing_goal_after_export_fails_closed(self):
        self.export()
        self.assertEqual(self.review(), self.standalone())
        self.saved_goal.unlink()  # only this disposable fixture, never a project input
        self.expect_refusal()


if __name__ == "__main__":
    unittest.main()
