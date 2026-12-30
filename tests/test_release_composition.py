"""Independent release-composition gates. Run only on a disposable merged root."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from autopilot import db_schema, db_migrations, task_journal, stage_attempts, task_ownership, direct_config, state_location, workspace_tree, release
from autopilot.contracts import State, canonical_json, digest
from autopilot.runtime import Meter, Supervisor, control
from autopilot.verification import Snapshot, Verifier
import test_verify as fixture


ROOT = Path(__file__).resolve().parents[1]
GOAL = "Fix the synthetic addition check without changing its public API."


class Composition(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.state = self.home / "local"
        self.path = state_location.state_path(self.state)

    def call(self, operation, tid=None, **kw):
        result = release.command(operation, state_root=self.state, task_id=tid, **kw)
        self.assertNotIn(GOAL, json.dumps(result))
        self.assertNotIn(str(self.home), json.dumps(result))
        self.assertIs(result["ok"], True)
        return result

    def start(self):
        return self.call("start", project="demo", goal=GOAL)["task_id"]

    def test_operator_launcher_across_processes(self):
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", os.defpath),
               "TMPDIR": str(self.home), "DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)}

        def cli(*args, expected=0, stdin=""):
            proc = subprocess.run(["/bin/sh", "./dot-sandbox", "autopilot", *args, "--json"],
                                  cwd=ROOT, input=stdin, env=env, capture_output=True,
                                  timeout=15, text=True)
            self.assertEqual(proc.returncode, expected, (proc.stderr, proc.stdout))
            self.assertEqual(proc.stderr, "")
            self.assertNotIn(GOAL, proc.stdout)
            self.assertNotIn(str(self.home), proc.stdout)
            return json.loads(proc.stdout)

        self.assertEqual(self.call("status")["tasks"], [])
        item = cli("start", "demo", stdin=GOAL + "\n")
        tid = item["task_id"]
        self.assertEqual(item["state"], "CREATED")
        self.assertEqual(cli("inspect", tid)["route"], "direct")
        for op, state in (("pause", "PAUSED"), ("resume", "ANALYZING"), ("cancel", "CANCELLED")):
            self.assertEqual(self.call(op, tid)["state"], state)
        before = self.call("history", tid)
        with self.assertRaises(release.ReleaseError) as error:
            self.call("resume", tid)
        self.assertEqual(error.exception.code, "conflict")
        self.assertEqual(self.call("history", tid), before)
        self.assertEqual(self.call("report", tid)["report"]["status"], "NOT_RUN")
        self.assertEqual(self.call("status")["tasks"][0]["state"], "CANCELLED")

    def test_strict_config_goal_pin_and_journal(self):
        tid = self.start()
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with closing(db_schema.connect(self.path)) as db:
            db_migrations.migrate(db)
            raw = db.execute("SELECT config_json FROM tasks WHERE task_id=?", (tid,)).fetchone()[0]
            self.assertEqual(json.loads(raw), direct_config.validate_config({}))
            self.assertNotIn(GOAL, repr([e.payload for e in task_journal.history(db, tid)]))
            for table in ("attempts", "requests", "artifacts", "budgets"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)
        goal = self.path.parent / "goals" / (tid + ".txt")
        self.assertEqual(goal.stat().st_mode & 0o077, 0)
        self.assertEqual(goal.read_text(), GOAL)
        goal.write_text("Another goal")
        with self.assertRaises(release.ReleaseError) as error:
            self.call("inspect", tid)
        self.assertEqual(error.exception.code, "unavailable")
        self.assertNotIn(str(self.state), str(error.exception))

    def test_protect_private_state_and_foreign_paths(self):
        foreign = self.home / "foreign"
        foreign.mkdir(mode=0o700)
        self.state.symlink_to(foreign, target_is_directory=True)
        with self.assertRaises(release.ReleaseError):
            self.start()
        self.assertEqual(list(foreign.iterdir()), [])
        self.state.unlink()
        self.state.mkdir(mode=0o700)
        self.path.parent.mkdir(mode=0o700)
        for suffix in ("", "-journal", "-wal", "-shm"):
            alias = self.path.with_name(self.path.name + suffix)
            alias.symlink_to(foreign / "target")
            with self.assertRaises(release.ReleaseError):
                self.start()
            self.assertEqual(list(foreign.iterdir()), [])
            alias.unlink()

    def test_input_rejection_does_not_create_state(self):
        for changes in ({"goal": ""}, {"project": "demo/child"}, {"goal": "x"*16385},
                        {"mode": "Auto"}, {"profile": "Unknown"}):
            with self.assertRaises(release.ReleaseError) as error:
                self.call("start", **({"project": "demo", "goal": GOAL} | changes))
            self.assertEqual(error.exception.code, "invalid")
        self.assertFalse(self.state.exists())

    def test_wrong_owner_cannot_cancel_or_take_over(self):
        tid = self.start()
        with closing(db_schema.connect(self.path)) as db:
            with task_journal.transaction(db):
                now = time.time_ns() // 1_000_000
                task_ownership.claim(db, tid, "coordinator", "channel", "isolated", now, 60_000)
        with self.assertRaises(release.ReleaseError) as error:
            self.call("cancel", tid)
        self.assertEqual(error.exception.code, "conflict")
        self.assertEqual(self.call("inspect", tid)["state"], "CREATED")

    def test_ambiguity_and_missing_goal_block_resume(self):
        tid = self.call("start", project="demo", goal="fix it")["task_id"]
        self.assertEqual(self.call("inspect", tid)["state"], "NEEDS_INPUT")
        self.assertIn("?", self.call("inspect", tid)["reason"])
        with self.assertRaises(release.ReleaseError):
            self.call("resume", tid)
        fresh = self.start()
        self.call("pause", fresh)
        (self.path.parent / "goals" / (fresh + ".txt")).unlink()
        with self.assertRaises(release.ReleaseError):
            self.call("resume", fresh)
        self.assertEqual(self.call("cancel", fresh)["state"], "CANCELLED")

    def test_optional_bridge_has_no_route_or_model_fallback(self):
        key = "a" * 64  # In-process fixture only.
        handler = release.public_bridge(token=key, backend=None)
        self.assertEqual(handler.handle("GET", "/v1/models", {}, b"")[0], 401)
        code, _, data = handler.handle("GET", "/v1/models", {"Authorization": "Bearer " + key}, b"")
        self.assertEqual((code, json.loads(data)["data"]), (200, []))
        self.assertFalse(self.state.exists())

    def test_current_runtime_attempt_export_and_revocation(self):
        # A recorded CLI task becomes a synthetic, controlled attempt using the
        # real A014, A015, A017, runtime, A032 and verification implementations.
        # No executor is present. Every file and receipt below is inert data.
        tid = self.start()
        db = self.enterContext(closing(db_schema.connect(self.path)))
        db_migrations.migrate(db)
        at = time.time_ns() // 1_000_000
        with task_journal.transaction(db):
            owner = task_ownership.claim(db, tid, "coordinator", "chat", "copy", at, 60_000)
        version = task_journal.transition(db, owner, 0, State.ANALYZING, {}, at)
        version = task_journal.transition(db, owner, version, State.PLANNING, {}, at)
        version = task_journal.transition(db, owner, version, State.PREPARING,
                                  {"approval_required": False}, at)
        stage = {"stage_id": "fix", "goal": "Check the selected fixture", "dependencies": [],
                 "allowed_paths": ["src/value.txt"], "expected_results": ["a patch"],
                 "required_checks": list(fixture.SUITES), "completion_criteria": ["passes"],
                 "approval_required": False, "max_attempts": 2}
        plan_hash = digest({"version": 1, "task_id": tid, "stages": [stage]})
        prep = {"task_id": tid, "stage_id": "fix", "chat_key": "chat", "workspace_key": "copy",
                "plan_digest": plan_hash, "stage_digest": digest(stage)}
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "fix", canonical_json(stage)))
            aid = stage_attempts.begin_attempt(db, tid, "fix", prep, at)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": aid}, at)
        version = task_journal.transition(db, owner, version, State.RUNNING, {"approval_required": False}, at)
        sup = Supervisor(db, owner, version)
        ref = sup.reserve(digest(prep), Meter(4, 4096, 4096), now_ms=at)
        received = {**ref, "result_digest": sha256(fixture.PATCH).hexdigest()}
        version = sup.reconcile(received, Meter(1, len(fixture.PATCH), 64), now_ms=at,
                                available=True, writers_stopped=True, frozen=True)
        self.assertEqual(self.call("inspect", tid)["state"], "VERIFYING")
        sup = Supervisor(db, owner, version)
        files = fixture.BASE
        work = workspace_tree.prepare_workspace(
            task_id=tid, stage_id="fix", attempt_id=aid, source_commit="a"*40, expected_commit="a"*40,
            blobs=[(p, b, x) for p, (b, x) in files.items()],
            baseline_files={p: {"sha256": sha256(b).hexdigest(), "executable": x}
                            for p, (b, x) in files.items()},
            workspace_bytes=4096, editable=("src/value.txt",),
            policy={"mode": "Standard", "readable": tuple(files), "editable": ["src/value.txt"],
                    "creatable": [], "protected": list(fixture.PROTECTED)})
        output = self.home / "verified"
        output.mkdir(mode=0o700)
        info = output.stat()
        snap = Snapshot(work.workspace_id, work.source_commit, files.copy(), fixture.tree(),
                        fixture.PROTECTED.copy(), True, True, True, True, True, False,
                        (info.st_dev, info.st_ino))
        verifier = Verifier(executor_id="writer", required=fixture.SUITES, protected=fixture.PROTECTED,
                            plan_digest=plan_hash, image_id="sha256:" + "d"*64, verifier_digest="e"*64,
                            max_attempts=2, observe=lambda: snap, replay=fixture.replay,
                            runner=fixture.receipt, feedback=lambda _: False)
        result = verifier.verify(work, executor_id="writer", patch=fixture.PATCH)
        directory = verifier.export(output, binding=result.binding)
        self.assertEqual(release.review_attempt(sup, directory, binding=result.binding, now_ms=at),
                         {"task_id": tid, "stage_id": "fix", "attempt_id": aid, "status": "PASSED"})
        with self.assertRaises(release.ReleaseError):
            release.validated_report(directory, binding=replace(result.binding, attempt_id="stale"))
        self.assertEqual(self.call("inspect", tid)["state"], "VERIFYING")
        control(db, owner, version, "cancel", now_ms=at)
        with self.assertRaises(release.ReleaseError):
            release.review_attempt(sup, directory, binding=result.binding, now_ms=at)
        self.assertEqual(self.call("inspect", tid)["state"], "CANCELLED")
        self.assertNotEqual(self.call("report", tid)["report"]["status"], "PASSED")
        (directory / "tests.log").write_bytes(b"stale")
        with self.assertRaises(release.ReleaseError):
            release.validated_report(directory, binding=result.binding)
