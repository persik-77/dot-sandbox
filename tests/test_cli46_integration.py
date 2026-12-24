"""A080-A084 against the real, merged, local-only release facade. No skips."""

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
from autopilot.contracts import new_id
from autopilot.direct_config import effective_limits


class LocalLifecycle(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).absolute()
        self.enterContext(patch.dict(os.environ, {"DOT_SANDBOX_AUTOPILOT_ROOT": str(self.root)}))

    def invoke(self, *args, expected=0, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["dot.py", "autopilot", *args]), patch.object(sys, "stdin", io.StringIO(stdin)):
            with redirect_stdout(out), redirect_stderr(err):
                code = dot.main()
        self.assertEqual(code, expected, (out.getvalue(), err.getvalue()))
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn(str(self.root), out.getvalue())
        self.assertNotIn("private marker", out.getvalue())
        return out.getvalue()

    def machine(self, *args, expected=0, stdin=""):
        response = json.loads(self.invoke(*args, "--json", expected=expected, stdin=stdin))
        self.assertIs(response["ok"], expected == 0)
        if expected == 0:
            self.assertEqual(response["action"], args[0])
        else:
            self.assertEqual(set(response), {"ok", "code", "error"})
        return response

    def test_persistent_local_lifecycle_and_non_success_receipt(self):
        first = self.machine("start", "my-bot", "--profile", "Conservative", "--mode", "Quick",
                             stdin="Fix the addition error in sums.py.\nConstraints: Keep the private marker.\n")
        task = first["task_id"]
        self.assertRegex(task, r"^[0-9a-f]{32}$")
        self.assertEqual(first["state"], "CREATED")
        self.assertEqual([row["task_id"] for row in self.machine("status")["tasks"]], [task])
        self.assertIn(task, self.invoke("status"))
        details = self.machine("inspect", task)
        self.assertEqual(details["limits"], effective_limits("Conservative", {}))
        self.assertEqual((details["profile"], details["mode"], details["route"]),
                         ("Conservative", "Quick", "direct"))
        self.assertIn("time_s", self.invoke("inspect", task))
        version = details["version"]
        for action, target in (("pause", "PAUSED"), ("resume", "ANALYZING"), ("cancel", "CANCELLED")):
            updated = self.machine(action, task)
            self.assertEqual(updated["state"], target)
            self.assertGreater(updated["version"], version)
            version = updated["version"]
            self.assertEqual(self.machine("inspect", task)["state"], target)
        self.assertEqual(self.machine("resume", task, expected=4)["code"], "conflict")
        events = self.machine("history", task)["events"]
        self.assertTrue(events)
        self.assertEqual([e["seq"] for e in events], sorted({e["seq"] for e in events}))
        for event in events:
            self.assertEqual(set(event), {"seq", "kind", "at_ms"})
        self.assertIn(events[-1]["kind"], self.invoke("history", task))
        report = self.machine("report", task)
        self.assertEqual(report["state"], "CANCELLED")
        self.assertEqual(report["report"]["status"], "NOT_RUN")
        self.assertIn("NOT_RUN", self.invoke("report", task))
        self.assertEqual(self.machine("inspect", new_id(), expected=3)["code"], "not_found")

    def test_ambiguity_is_not_approval_and_projects_do_not_mix(self):
        file = self.root / "request.txt"
        file.write_text("fix it\n", encoding="utf-8")
        pending = self.machine("start", "alpha", "--goal-file", str(file))
        self.assertEqual(pending["state"], "NEEDS_INPUT")
        queued = self.machine("start", "beta", "--goal", "Fix addition in sums.py.")
        self.assertEqual(queued["state"], "CREATED")
        self.assertNotEqual(pending["task_id"], queued["task_id"])
        self.assertEqual(self.machine("inspect", pending["task_id"])["state"], "NEEDS_INPUT")
        rows = self.machine("status")["tasks"]
        self.assertEqual({row["project"]: row["task_id"] for row in rows},
                         {"alpha": pending["task_id"], "beta": queued["task_id"]})
