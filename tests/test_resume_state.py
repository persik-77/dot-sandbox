"""Local-only review turn: no installer mutation, networks or external tool dispatch."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from autopilot import permission_gate, commands, release


class LocalInterface(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.state = self.home / "state"
        self.enterContext(patch.dict(os.environ, {"DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)}))

    def invoke(self, *args, expected):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = commands.main([*args, "--json"])
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(code, expected)
        self.assertNotIn("private note", out.getvalue())
        return json.loads(out.getvalue())

    def test_writable_by_others_goal_is_not_a_trusted_snapshot(self):
        goal = self.home / "goal.txt"
        goal.write_text("Correct addition in sums.py.", encoding="utf-8")
        for mode in (0o602, 0o620):
            with self.subTest(mode=mode):
                goal.chmod(mode)
                self.invoke("start", "demo", "--goal-file", str(goal), expected=2)
                self.assertFalse(self.state.exists())
        goal.chmod(0o600)
        self.assertEqual(self.invoke("start", "demo", "--goal-file", str(goal),
                                    expected=0)["state"], "CREATED")

    def test_unrecognized_diagnostics_never_reach_output(self):
        task = self.invoke("start", "demo", "--goal", "Fix addition in sums.py.",
                           expected=0)["task_id"]
        for action in ("inspect", "report"):
            with self.subTest(action=action):
                result = release.command(action, state_root=self.state, task_id=task)
                result.get("report", result)["reason"] = "private note"
                with patch.object(release, "command", return_value=result) as service:
                    self.invoke(action, task, expected=5)
                    service.assert_called_once()

    def test_ambiguity_question_is_preserved(self):
        task = self.invoke("start", "demo", "--goal", "fix it", expected=0)
        self.assertEqual(task["state"], "NEEDS_INPUT")
        self.assertIn("?", task["reason"])
        self.assertEqual(task["reason"], self.invoke("inspect", task["task_id"],
                                                    expected=0)["reason"])

    def test_namespace_shadow_refused_in_preview(self):
        # A regular package here is explicitly rejected by the existing dot.py.
        # Only inert fixture dependencies and --dry-run. Never install anything.
        import ast
        checkout, prefix = self.home / "source", self.home / "bin"
        for folder in (checkout, prefix):
            folder.mkdir(mode=0o700)
        script = checkout / "install-autopilot.sh"
        shutil.copyfile(ROOT / script.name, script)
        body = script.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].removesuffix("PY\n")
        manifest, = (ast.literal_eval(node.value) for node in ast.parse(body).body
                     if isinstance(node, ast.Assign) and any(
                         isinstance(t, ast.Name) and t.id == "REQUIRED" for t in node.targets))
        for name in manifest:
            path = checkout / name
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            path.write_text("fixture only\n", encoding="utf-8")
            path.chmod(0o600)
        def preview():
            return subprocess.run(
                ["/bin/sh", str(script), "install", "--prefix", str(prefix), "--dry-run"],
                cwd=self.home, env={"PATH": os.environ.get("PATH", os.defpath),
                                    "HOME": str(self.home)}, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=10, text=True, check=False,
            )
        self.assertEqual(preview().returncode, 0)
        for name in ("autopilot/__init__.py", "autopilot.py", "autopilot/__init__.pyc"):
            with self.subTest(name=name):
                conflict = checkout / name
                conflict.touch()
                try:
                    result = preview()
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("namespace", result.stderr)
                    self.assertNotIn(str(self.home), result.stderr)
                    self.assertFalse(list(prefix.iterdir()))
                finally:
                    conflict.unlink()

    def test_launcher_does_not_consume_goal_stdin_or_use_inline_code(self):
        script = ROOT / "dot-sandbox"
        # This assertion must precede any execution of the checkout launcher.
        self.assertNotRegex(script.read_text(encoding="utf-8"), r"(?m)(?:^|\s)-c(?:\s|$)")
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", os.defpath),
               "DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)}
        result = subprocess.run(
            ["/bin/sh", str(script), "autopilot", "start", "demo", "--json"],
            env=env, cwd=self.home, input="Correct addition in sums.py.\n",
            text=True, capture_output=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "CREATED")
        self.assertNotIn("sums.py", result.stdout + result.stderr)


class ToolResultBoundary(unittest.TestCase):
    def test_receipt_must_be_deliverable_as_one_bounded_tool_message(self):
        bound = dict(session_id="local", draft_id="draft")
        for payload in ("\ud800", "é" * 32769, "é" * 32768):
            with self.subTest(length=len(payload)):
                events = []
                def dispatch(request, decision):
                    events.append(request.call_id)
                    return permission_gate.Receipt(request.digest, "OK", payload)
                port = SimpleNamespace(
                    reserve_once=lambda request: True,
                    review=lambda request: permission_gate.Decision(request.digest, True, True, b"fixture"),
                    verify_signature=lambda request, decision: True, dispatch_once=dispatch,
                )
                gate = permission_gate.HermesGate(port, **bound, enabled=True)
                item = {"type": "function", "id": "request1",
                        "function": {"name": "read_fixture", "arguments": "{}"}}
                if len(payload) == 32768:
                    self.assertEqual(gate.submit(item, **bound).content, payload)
                else:
                    with self.assertRaises(permission_gate.OutcomeUnknown):
                        gate.submit(item, **bound)
                with self.assertRaises(permission_gate.Replay):
                    gate.submit(item, **bound)
                self.assertEqual(events, ["request1"])
