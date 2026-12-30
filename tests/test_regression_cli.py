"""A080-A084: offline CLI boundaries. Exercise the real local release facade."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import dot
from autopilot import release


GOAL = "Fix addition in the synthetic example."
ROOT = "DOT_SANDBOX_AUTOPILOT_ROOT"


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).absolute()
        self.state = self.home / "state"
        self.enterContext(patch.dict(os.environ, {ROOT: str(self.state)}))

    def invoke(self, *args, expected=0, machine=True):
        argv = ["dot.py", "autopilot", *args]
        if machine:
            argv.append("--json")
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO("")),
              redirect_stdout(out), redirect_stderr(err)):
            status = dot.main()
        stdout, stderr = out.getvalue(), err.getvalue()
        self.assertEqual(status, expected, (stdout, stderr))
        for private in (str(self.home), GOAL, "private marker"):
            self.assertNotIn(private, stdout + stderr)
        if machine:
            self.assertEqual(stderr, "")
            data = json.loads(stdout)
            self.assertIs(data["ok"], expected == 0)
            if expected:
                self.assertEqual(data["code"], {2: "invalid", 5: "unavailable"}[expected])
            return data
        self.assertEqual(stdout, "")
        self.assertIn("dot-sandbox", stderr)

    def test_foreign_package_or_namespace_is_not_imported(self):
        # A regular package elsewhere on sys.path wins over a namespace
        # directory, even when that directory's parent is first on sys.path.
        other = self.home / "other"
        package = other / "autopilot"
        package.mkdir(parents=True)
        for regular in (False, True):
            with self.subTest(regular=regular), patch.dict(sys.modules):
                if regular:
                    (package / "__init__.py").touch()  # empty, no code
                for name in tuple(sys.modules):
                    if name == "autopilot" or name.startswith("autopilot."):
                        del sys.modules[name]
                with patch.object(sys, "path", [str(dot.FROM), str(other), *sys.path]):
                    self.invoke("status", expected=5)
                    self.assertFalse("autopilot" in sys.modules)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.invoke("status")["tasks"], [])

    def test_goal_file_parent_swap_cannot_redirect_a_read(self):
        parent = self.home / "selected"
        other = self.home / "other"
        parent.mkdir()
        other.mkdir()
        goal = parent / "goal.txt"
        goal.write_text(GOAL, encoding="utf-8")
        (other / goal.name).write_text("private marker", encoding="utf-8")
        original = os.open
        swapped = False

        def replace_before_open(path, flags, *args, **kwargs):
            nonlocal swapped
            if not swapped and Path(path).name == goal.name:
                swapped = True
                goal.unlink()
                parent.rmdir()
                parent.symlink_to(other, target_is_directory=True)
            return original(path, flags, *args, **kwargs)

        with patch.object(os, "open", replace_before_open):
            self.invoke("start", "demo", "--goal-file", str(goal), expected=2)
        self.assertTrue(swapped)
        self.assertFalse(self.state.exists())

    def test_goal_file_size_change_during_read_is_not_a_valid_snapshot(self):
        goal = self.home / "goal.txt"
        goal.write_text(GOAL, encoding="utf-8")
        original = os.fstat
        changed = False

        def change_after_stat(fd):
            nonlocal changed
            info = original(fd)
            if not changed and os.path.samestat(info, goal.stat()):
                changed = True
                goal.write_text("private marker", encoding="utf-8")
            return info

        with patch.object(os, "fstat", change_after_stat):
            self.invoke("start", "demo", "--file", str(goal), expected=2)
        self.assertTrue(changed)
        self.assertFalse(self.state.exists())

    def test_excluded_names_and_valid_file_at_exact_limit(self):
        for name in (".secret", "input.TOKEN", "backup.KEY/request.txt", ".git/request.txt"):
            with self.subTest(name=name):
                goal = self.home / name
                goal.parent.mkdir(exist_ok=True)
                goal.write_text(GOAL, encoding="utf-8")
                self.invoke("start", "demo", "--goal-file", str(goal), expected=2)
        self.assertFalse(self.state.exists())
        goal = self.home / "accepted.txt"
        goal.write_bytes(("é" * 8192).encode("utf-8"))
        task = self.invoke("start", "demo", "--file", str(goal))
        self.assertEqual(self.invoke("inspect", task["task_id"])["state"], "CREATED")

    def reject_changed_reply(self, change, *args, machine=True):
        # Fault injection after a real command: no successful response is
        # fabricated. Never retry a write when its receipt is rejected.
        original = release.command
        changes = []

        def changed_reply(*call_args, **kwargs):
            reply = original(*call_args, **kwargs)
            change(reply)
            changes.append(call_args[0])
            return reply

        with patch.object(release, "command", changed_reply):
            self.invoke(*args, expected=5, machine=machine)
        self.assertEqual(changes, [args[0]])

    def test_success_envelope_alone_or_private_extra_fields_are_not_receipts(self):
        self.reject_changed_reply(lambda r: r.pop("tasks"), "status")
        self.reject_changed_reply(lambda r: r.update(goal="private marker"), "status")
        self.reject_changed_reply(lambda r: r.update(project="another"),
                                  "start", "demo", "--goal", GOAL)
        task, = self.invoke("status")["tasks"]
        self.assertEqual(task["project"], "demo")
        self.reject_changed_reply(lambda r: r["tasks"].append(r["tasks"][0]), "status")
        self.reject_changed_reply(lambda r: r["tasks"][0].update(version=True), "status")
        self.reject_changed_reply(lambda r: r["tasks"][0].update(state="private marker"),
                                  "status", machine=False)

    def test_wrong_task_or_control_state_is_not_acknowledged(self):
        tid = self.invoke("start", "demo", "--goal", GOAL)["task_id"]
        other = self.invoke("start", "another", "--goal", GOAL)["task_id"]
        self.reject_changed_reply(lambda r: r.update(task_id=other), "inspect", tid)
        for action, expected in (("pause", "PAUSED"), ("resume", "ANALYZING"), ("cancel", "CANCELLED")):
            with self.subTest(action=action):
                self.reject_changed_reply(lambda r: r.update(state="COMPLETED"), action, tid)
                self.assertEqual(self.invoke("inspect", tid)["state"], expected)
        self.assertEqual(self.invoke("inspect", other)["state"], "CREATED")

    def test_incomplete_limits_history_and_unbound_pass_are_not_displayed(self):
        tid = self.invoke("start", "demo", "--goal", GOAL)["task_id"]
        self.reject_changed_reply(lambda r: r["limits"].pop("time_s"), "inspect", tid)
        self.reject_changed_reply(lambda r: r["limits"].update(stages=True), "inspect", tid)
        self.reject_changed_reply(lambda r: r["events"].clear(), "history", tid)
        self.reject_changed_reply(lambda r: r.update(version=1), "history", tid)
        self.reject_changed_reply(lambda r: r["events"][1].update(seq=1), "history", tid)
        self.reject_changed_reply(lambda r: r["events"][0].update(payload="private marker"),
                                  "history", tid)
        self.reject_changed_reply(lambda r: r.pop("report"), "report", tid)
        self.reject_changed_reply(lambda r: r["report"].update(status="PASSED"), "report", tid)
        self.assertEqual(self.invoke("report", tid)["report"]["status"], "NOT_RUN")
