"""Offline release integration: actual launcher, local guides, redacted history."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import dot
from autopilot import release


ROOT = Path(__file__).resolve().parents[1]
STATE = "DOT_SANDBOX_AUTOPILOT_ROOT"
GOAL = "Fix the addition error in sums.py. Keep the public API unchanged. Run the existing addition tests."


class LocalDelivery(unittest.TestCase):
    def test_readme_navigation_and_command_table(self):
        for name in ("README.md", "docs/autopilot/README.md"):
            doc = ROOT / name
            page = doc.read_text(encoding="utf-8")
            links = re.findall(r"\]\(([^)]+)\)", page)
            self.assertTrue(links)
            for ref in links:
                if ref.startswith("https://"):
                    continue  # No external navigation.
                with self.subTest(source=name, link=ref):
                    rel, _, anchor = ref.partition("#")
                    target = (doc.parent / rel).resolve(strict=True) if rel else doc
                    self.assertTrue(target.is_relative_to(ROOT))
                    if target.is_dir():
                        target = target / "README.md"
                    self.assertTrue(target.is_file())
                    self.assertGreater(target.stat().st_size, 0)
                    if anchor:
                        sections = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                        self.assertIn(anchor, [re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-")
                                               for h in sections])
        actions = re.findall(r"^\| .dot-sandbox autopilot ([a-z]+)", page, re.M)
        self.assertCountEqual(actions, "start status inspect history report pause resume cancel".split())

    def test_checkout_launch_and_reopen_without_a_worker(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp), STATE: str(tmp / "private"),
               "DOT_HOME": str(tmp / "core"), "LC_ALL": "C"}
        def launch(*args, data=""):
            proc = subprocess.run(["sh", "./dot-sandbox", *args], cwd=ROOT, env=env,
                                  input=data, text=True, capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            self.assertNotIn(GOAL, proc.stdout)
            self.assertNotIn(str(tmp), proc.stdout)
            return proc.stdout

        def local(action, *args, data=""):
            reply = json.loads(launch("autopilot", action, *args, "--json", data=data))
            self.assertIs(reply["ok"], True)
            self.assertEqual(reply["action"], action)
            return reply

        version = launch("--version").strip()
        self.assertRegex(version, r"^Dot Sandbox [0-9]+\.[0-9]+\.[0-9]+$")
        self.assertIn(version, (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertEqual(local("status")["tasks"], [])
        row = local("start", "my-bot", "--profile", "Standard", "--mode", "Standard", data=GOAL + "\n")
        tid = row["task_id"]
        self.assertRegex(tid, r"^[0-9a-f]{32}$")
        self.assertEqual((row["state"], row["route"]), ("CREATED", "direct"))
        self.assertEqual(local("inspect", tid)["limits"], row["limits"])
        for action, state in (("pause", "PAUSED"), ("resume", "ANALYZING"), ("cancel", "CANCELLED")):
            self.assertEqual(local(action, tid)["state"], state)
        self.assertEqual(local("report", tid)["report"]["status"], "NOT_RUN")
        events = local("history", tid)["events"]
        self.assertTrue(all(set(e) == {"seq", "kind", "at_ms"} for e in events))
        self.assertEqual([x["task_id"] for x in local("status")["tasks"]], [tid])
        self.assertFalse(Path(env["DOT_HOME"]).exists())

    def test_private_event_name_never_reaches_either_renderer(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {STATE: str(root)}))
        task = release.command("start", state_root=root, project="demo", goal=GOAL)["task_id"]
        command = release.command

        def changed(*args, **kwargs):
            reply = command(*args, **kwargs)
            reply["events"][-1]["kind"] = "PRIVATE_PROJECT_LABEL"
            return reply

        for machine in (True, False):
            out, err = io.StringIO(), io.StringIO()
            args = ["dot.py", "autopilot", "history", task] + (["--json"] if machine else [])
            with (self.subTest(json=machine), patch.object(sys, "argv", args),
                  patch.object(release, "command", side_effect=changed) as traced,
                  redirect_stdout(out), redirect_stderr(err)):
                code = dot.main()
                self.assertEqual(traced.call_count, 1)
                self.assertNotIn("PRIVATE_PROJECT_LABEL", out.getvalue() + err.getvalue())
                self.assertEqual(code, 5)
                if machine:
                    self.assertEqual(json.loads(out.getvalue())["code"], "unavailable")
                else:
                    self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
