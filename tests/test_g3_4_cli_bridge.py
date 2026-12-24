"""Offline CLI and personal receipt boundary: local SQLite, no sender or credentials."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import dot
from autopilot import db_schema, task_journal, stage_attempts, task_ownership, state_location, reply_correlation, release
from autopilot.contracts import ConflictError, State, canonical_json, digest
from autopilot.personal_bridge import Acceptance
from autopilot.runtime46 import Meter, Supervisor, control
from bridge import Request, Session


ROOT = Path(__file__).resolve().parents[1]
GOAL = "Fix addition in the private fixture."
SESSION = Session("private-session", "private-profile", "private-chat", "private-window",
                  "private-plugin", "https://offline.invalid", "https://offline.invalid/task",
                  "local-label")


class LocalBoundary(unittest.TestCase):
    def invoke(self, *args, expected=0, machine=True):
        out, err = io.StringIO(), io.StringIO()
        argv = ["dot.py", "autopilot", *args]
        if machine:
            argv.append("--json")
        with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            code = dot.main()
        stdout, stderr = out.getvalue(), err.getvalue()
        self.assertEqual(code, expected, (stdout, stderr))
        for private in (str(self.root), GOAL, SESSION.chat_key, SESSION.session_id, SESSION.address):
            self.assertNotIn(private, stdout + stderr)
        if not machine:
            if expected:
                self.assertEqual(stdout, "")
                self.assertIn("dot-sandbox autopilot:", stderr)
            return stdout + stderr
        self.assertEqual(stderr, "")
        data = json.loads(stdout)
        self.assertIs(data["ok"], expected == 0)
        return data

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT))) / "state"
        self.enterContext(patch.dict(os.environ, {"DOT_SANDBOX_AUTOPILOT_ROOT": str(self.root)}))
        self.now = 2_000
        self.enterContext(patch.object(release, "_clock", return_value=self.now))
        created = self.invoke("start", "demo", "--goal", GOAL)
        self.assertEqual((created["state"], created["route"]), ("CREATED", "direct"))
        self.tid = created["task_id"]
        self.db = self.enterContext(closing(db_schema.connect(state_location.state_path(self.root))))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
        with task_journal.transaction(self.db):
            self.owner = task_ownership.claim(self.db, self.tid, "fixture", SESSION.chat_key,
                                    "workspace", self.now, 60_000)

    def test_history_refuses_clock_regression_seen_by_runtime(self):
        # Both A014 transitions are individually legal. The second sample
        # regresses by just one millisecond, still at or after task creation.
        v = task_journal.transition(self.db, self.owner, 0, State.ANALYZING, {}, self.now + 1)
        v = task_journal.transition(self.db, self.owner, v, State.PLANNING, {}, self.now)
        before = task_journal.history(self.db, self.tid)
        with self.assertRaisesRegex(ConflictError, "clock regressed"):
            control(self.db, self.owner, v, "pause", now_ms=self.now + 2)
        for machine in (True, False):
            with self.subTest(machine=machine):
                error = self.invoke("history", self.tid, machine=machine, expected=5)
                if machine:
                    self.assertEqual(error["code"], "unavailable")
                    self.assertNotIn("events", error)
                else:
                    self.assertNotIn("STATE_CHANGED", error)
        self.assertEqual(before, task_journal.history(self.db, self.tid))

    def test_history_accepts_equal_times_and_increasing_samples(self):
        v = task_journal.transition(self.db, self.owner, 0, State.ANALYZING, {}, self.now)
        task_journal.transition(self.db, self.owner, v, State.PLANNING, {}, self.now + 1)
        events = self.invoke("history", self.tid)["events"]
        self.assertEqual([e["at_ms"] for e in events[-3:]], [self.now, self.now, self.now + 1])
        self.assertIn("STATE_CHANGED", self.invoke("history", self.tid, machine=False))

    def test_unanswered_personal_acceptance_never_becomes_a_pass_or_retry(self):
        # A synthetic coordinator owns the binding; neither CLI nor Bridge
        # auto-claims a task. No service is created and no offer is made.
        db, tid, now = self.db, self.tid, self.now
        version = 0
        for state in (State.ANALYZING, State.PLANNING, State.PREPARING):
            facts = {"approval_required": False} if state == State.PREPARING else {}
            version = task_journal.transition(db, self.owner, version, state, facts, now)
        stage = {"stage_id": "fix", "goal": GOAL, "dependencies": [],
                 "allowed_paths": ["sums.py"], "expected_results": ["a patch"],
                 "required_checks": ["addition"], "completion_criteria": ["passes"],
                 "approval_required": False, "max_attempts": 1}
        binding = dict(task_id=tid, stage_id="fix", chat_key=SESSION.chat_key,
                       workspace_key="workspace", stage_digest=digest(stage),
                       plan_digest=digest({"version": 1, "task_id": tid, "stages": [stage]}))
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "fix", canonical_json(stage)))
            aid = stage_attempts.begin_attempt(db, tid, "fix", binding, now)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": aid}, now)
        body = {"model": SESSION.model, "messages": [{"role": "user", "content": GOAL}]}
        version, ref = Supervisor(db, self.owner, version).reserve_prepared(
            digest(body), Meter(2, 4096, 4096), binding_digest=digest(dict(binding, attempt_id=aid)),
            now_ms=now, available=True)
        request = Request(SESSION, ref["request_id"], ref["input_digest"])
        accepted = Acceptance(request, tid, "fix", aid, "sent-fixture")
        target = {key: getattr(accepted.request.session, key) for key in
                  ("profile_id", "chat_key", "window_id", "plugin_id", "session_id", "address")}
        target["sent_message_id"] = accepted.sent_message_id
        self.assertEqual((accepted.task_id, accepted.stage_id, accepted.attempt_id),
                         (ref["task_id"], ref["stage_id"], ref["attempt_id"]))
        missing = reply_correlation.correlate_response(
            ref, None, target=target, body=None, verify=self.fail, now_ms=1,
            deadline_ms=10, max_bytes=4096, authorized=True, draft_clear=True, cancelled=False)
        self.assertEqual((missing.status, missing.next_action), ("UNKNOWN", "NEEDS_INPUT"))
        self.assertIsNone(missing.receipt_digest)
        version = Supervisor(db, self.owner, version).reconcile(
            None, Meter(1, 0, 0), now_ms=now, available=False, writers_stopped=False, frozen=False)
        self.assertEqual(self.invoke("inspect", tid)["state"], "NEEDS_INPUT")
        self.assertEqual(self.invoke("report", tid)["report"]["status"], "UNAVAILABLE")
        self.assertEqual(self.invoke("resume", tid, expected=4)["code"], "conflict")
        events = self.invoke("history", tid)["events"]
        self.assertEqual([e["kind"] for e in events if e["kind"].startswith("R46_")],
                         ["R46_BOOKED", "R46_SAMPLE", "R46_HOLD"])
        saved = Supervisor(db, self.owner, version).inspect(now_ms=now)
        self.assertEqual(saved["reference"], ref)
        self.assertIs(saved["acknowledged"], False)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
