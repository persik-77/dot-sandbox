"""R2 integration: a valid standalone export is not proof of this reservation."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time
import unittest

from autopilot import db_schema, task_journal, stage_attempts, action_reservations, task_ownership, state_location, workspace_tree, release
from autopilot.contracts import CheckStatus, ConflictError, State, canonical_json, digest
from autopilot.runtime46 import Meter, Supervisor, control
from autopilot.verify46 import Receipt, Snapshot, Verifier
import test_verify46 as fixture


ROOT = Path(__file__).resolve().parents[1]
GOAL = "Fix the synthetic value without changing the reference."


def check_files(request):
    """Local check port: inspect both supplied snapshots, never execute a file."""
    files = {path: (data, mode) for path, data, mode in request.files}
    protected = {path: (data, mode) for path, data, mode in request.protected}
    assertions = {
        "case1": files.get("src/value.txt") == (b"after\n", False),
        "case2": files.get("ref.txt") == fixture.BASE["ref.txt"],
        "case3": protected == fixture.PROTECTED,
    }
    cases = tuple((name, CheckStatus.PASSED if assertions[name] else CheckStatus.FAILED)
                  for name in fixture.SUITES[request.check_id])
    failed = any(status is CheckStatus.FAILED for _, status in cases)
    return Receipt(request.request_id, request.binding_digest, request.check_id,
                   int(failed), len(cases), 0, cases)


class ReleaseReview(unittest.TestCase):
    def begin(self, *, mode="Standard", pins=None, workspace=4096, lost=False,
              patch=fixture.PATCH, acknowledged=None, stage_limit=2):
        # The real local queue, journal and meter. No transport or agent.
        home = self.enterContext(tempfile.TemporaryDirectory(dir=ROOT))
        self.state = Path(home) / "state"
        task = release.command("start", state_root=self.state, project="demo", goal=GOAL, mode=mode)
        tid = self.tid = task["task_id"]
        path = state_location.state_path(self.state)
        db = self.enterContext(closing(db_schema.connect(path)))
        at = self.at = time.time_ns() // 1_000_000
        with task_journal.transaction(db):
            owner = task_ownership.claim(db, tid, "coordinator", "chat", "copy", at, 60_000)
        version = task_journal.transition(db, owner, 0, State.ANALYZING, {}, at)
        version = task_journal.transition(db, owner, version, State.PLANNING, {}, at)
        version = task_journal.transition(db, owner, version, State.PREPARING,
                                  {"approval_required": False}, at)
        stage = {"stage_id": "fix", "goal": "Check the selected fixture", "dependencies": [],
                 "allowed_paths": ["src/value.txt"], "expected_results": ["a patch"],
                 "required_checks": list(fixture.SUITES), "completion_criteria": ["passes"],
                 "approval_required": False, "max_attempts": stage_limit}
        self.plan = digest({"version": 1, "task_id": tid, "stages": [stage]})
        prep = {"task_id": tid, "stage_id": "fix", "chat_key": "chat", "workspace_key": "copy",
                "plan_digest": self.plan, "stage_digest": digest(stage), **(pins or {})}
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "fix", canonical_json(stage)))
            self.aid = stage_attempts.begin_attempt(db, tid, "fix", prep, at)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": self.aid}, at)
        version = task_journal.transition(db, owner, version, State.RUNNING, {"approval_required": False}, at)
        sup = Supervisor(db, owner, version)
        cap = Meter(10, 8192, workspace)
        ref = sup.reserve(digest(prep), cap, now_ms=at)
        self.patch = patch
        self.receipt = {**ref, "result_digest": sha256(acknowledged or patch).hexdigest()}
        if lost:
            # Unknown delivery: persist the intent, drop the connection and
            # recover the same reference. A second reservation is forbidden.
            version = sup.reconcile(None, Meter(1, 0, 0), now_ms=at, available=False,
                                    writers_stopped=False, frozen=False)
            db.close()
            db = self.enterContext(closing(db_schema.connect(path)))
            sup = Supervisor(db, owner, version)
            job = sup.inspect(now_ms=at)
            self.assertEqual((job["state"], job["reference"]), ("NEEDS_INPUT", ref))
            self.assertFalse(job["acknowledged"])
            with self.assertRaises(ConflictError):
                sup.reserve(digest(prep), cap, now_ms=at)
        self.db = db
        self.reconcile(sup)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        self.assertEqual(action_reservations.lookup(db, ref["request_id"])["status"], "ACKNOWLEDGED")

    def reconcile(self, sup):
        version = sup.reconcile(self.receipt, Meter(2, len(self.patch), 64), now_ms=self.at,
                                available=True, writers_stopped=True, frozen=True)
        self.sup = Supervisor(self.db, sup.fence, version)
        self.assertEqual(self.sup.inspect(now_ms=self.at)["state"], "VERIFYING")

    def export(self):
        # The independent verifier sees a wider workspace than the approved
        # stage. Only its changed paths, never the whole workspace, may pass.
        base = fixture.BASE
        work = workspace_tree.prepare_workspace(
            task_id=self.tid, stage_id="fix", attempt_id=self.aid,
            source_commit="a"*40, expected_commit="a"*40,
            blobs=[(p, b, x) for p, (b, x) in base.items()],
            baseline_files={p: {"sha256": sha256(b).hexdigest(), "executable": x}
                            for p, (b, x) in base.items()},
            workspace_bytes=4096, editable=("src/value.txt",), creatable=("new.txt",),
            policy={"mode": "Standard", "readable": tuple(base), "editable": ["src/value.txt"],
                    "creatable": ["new.txt"], "protected": list(fixture.PROTECTED)})
        output = self.state.parent / "verified"
        output.mkdir(mode=0o700)
        info = output.stat()
        candidate = fixture.tree()
        if self.patch == fixture.PATCH + fixture.ADD:
            candidate["new.txt"] = (b"new", False)
        snap = Snapshot(work.workspace_id, work.source_commit, base.copy(), candidate,
                        fixture.PROTECTED.copy(), True, True, True, True, True, False,
                        (info.st_dev, info.st_ino))
        verifier = Verifier(executor_id="writer", required=fixture.SUITES, protected=fixture.PROTECTED,
                            plan_digest=self.plan, image_id="sha256:" + "d"*64, verifier_digest="e"*64,
                            max_attempts=2, observe=lambda: snap, replay=fixture.replay,
                            runner=check_files, feedback=lambda _: False)
        result = verifier.verify(work, executor_id="writer", patch=self.patch)
        self.assertTrue(result.passed)
        self.binding = result.binding
        self.directory = verifier.export(output, binding=self.binding)
        verified = release.validated_report(self.directory, binding=self.binding)
        self.assertEqual(verified["status"], "PASSED")

    def review(self):
        return release.review_attempt(self.sup, self.directory, binding=self.binding, now_ms=self.at)

    def rejected(self):
        before = task_journal.history(self.db, self.tid)
        with self.assertRaises(release.ReleaseError) as error:
            self.review()
        self.assertEqual(error.exception.code, "conflict")
        self.assertNotIn(str(self.directory), str(error.exception))
        self.assertEqual(task_journal.history(self.db, self.tid), before)
        self.assertFalse(self.db.in_transaction)

    def test_ack_loss_restart_review_and_cancel_no_success_or_resend(self):
        self.begin(lost=True, pins={"source_commit": "a"*40})
        self.export()
        self.assertEqual(self.review(), {"task_id": self.tid, "stage_id": "fix",
                                         "attempt_id": self.aid, "status": "PASSED"})
        summary = release.command("report", state_root=self.state, task_id=self.tid)
        self.assertEqual((summary["state"], summary["report"]["status"]), ("VERIFYING", "UNAVAILABLE"))
        control(self.db, self.sup.fence, self.sup.version, "cancel", now_ms=self.at)
        self.rejected()
        self.assertEqual(release.command("inspect", state_root=self.state,
                                         task_id=self.tid)["state"], "CANCELLED")

    def test_valid_export_for_other_acknowledged_patch_is_not_current(self):
        self.begin(acknowledged=fixture.FIX)
        self.export()
        self.rejected()

    def test_one_extra_file_is_outside_stage_even_if_workspace_allows_it(self):
        self.begin(patch=fixture.PATCH + fixture.ADD)
        self.export()
        self.rejected()

    def test_a_writable_workspace_cannot_turn_research_into_an_edit(self):
        self.begin(mode="Research")
        self.export()
        self.rejected()

    def test_prepared_pins_are_not_overridden_by_a_valid_standalone_export(self):
        for field in ("source_commit", "baseline_digest", "policy_digest", "checks_digest"):
            with self.subTest(field=field):
                self.begin(pins={field: "b" * (40 if field == "source_commit" else 64)})
                self.export()
                self.rejected()

    def test_project_drift_after_booking_does_not_relabel_a_valid_export(self):
        self.begin()
        self.export()
        with task_journal.transaction(self.db):
            self.db.execute("UPDATE tasks SET project='another' WHERE task_id=?", (self.tid,))
        self.rejected()

    def test_workspace_must_fit_the_current_action_reservation(self):
        self.begin(workspace=1024)
        self.export()
        self.rejected()

    def test_verifier_cannot_claim_more_attempts_than_the_stage(self):
        self.begin(stage_limit=1)
        self.export()
        self.rejected()

    def test_export_from_before_interrupted_verification_is_stale_on_recovery(self):
        self.begin()
        self.export()
        self.assertEqual(self.review()["status"], "PASSED")
        record = json.loads((self.directory / "result.json").read_bytes())
        self.at = record["metadata"]["verified_at_ms"] + 1
        paused = self.sup.checkpoint("export_failed", now_ms=self.at)
        self.reconcile(Supervisor(self.db, self.sup.fence, paused))
        self.rejected()
