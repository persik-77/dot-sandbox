"""A080-A084: argument handling, privacy and backward compatibility, offline only."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dot
import policy


class PublicError(ValueError):
    def __init__(self, code):
        super().__init__("Local operation refused.")
        self.code = code


class CLI(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory).absolute()
        self.state = self.root / "state"
        self.enterContext(patch.dict(os.environ, {"DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)}))
        self.command = Mock()
        release = SimpleNamespace(ReleaseError=PublicError, command=self.command)
        self.enterContext(patch.dict(sys.modules, {"autopilot.release": release}))
        self.command.return_value = dict(ok=True, action="start", task_id="a" * 32,
                                         project="my-bot", state="CREATED", version=1,
                                         mode="Standard", profile="Standard", route="direct",
                                         limits={"time_s": 2700}, reason=None)

    def cli(self, *args, data=b"", tty=False, expected=0):
        inp = self.enterContext(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
        inp.isatty = lambda: tty
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", inp), patch.object(sys, "argv", ["dot.py", "autopilot", *args]):
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(dot.main(), expected, (out.getvalue(), err.getvalue()))
        return out.getvalue(), err.getvalue()

    def test_interactive_and_piped_goal(self):
        out, err = self.cli("start", "my-bot", tty=True, data=b"Fix addition.\nNot a second task.\n")
        self.assertIn("Goal:", err)
        self.assertIn("CREATED", out)
        self.assertIn("No agent was contacted", out)
        self.assertNotIn("Fix addition", out)
        self.command.assert_called_once_with("start", state_root=self.state, project="my-bot",
                                             goal="Fix addition.", profile="Standard", mode="Standard")
        goal = "Исправь расчёт суммы.\nОграничения: не меняй API."
        out, err = self.cli("--json", "start", "my-bot", data=goal.encode())
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), self.command.return_value)
        self.assertEqual(self.command.call_args.kwargs["goal"], goal)

    def test_file_text_and_defaults(self):
        path = self.root / "goal.txt"
        path.write_bytes(b"Fix addition.\r\nKeep the API.\n")
        for flag in ("--goal-file", "--file"):
            self.cli("start", "my-bot", flag, str(path), "--profile", "Extended",
                     "--mode", "Research", "--json")
            self.command.assert_called_with("start", state_root=self.state, project="my-bot",
                                            goal="Fix addition.\nKeep the API.",
                                            profile="Extended", mode="Research")
        del os.environ["DOT_SANDBOX_AUTOPILOT_ROOT"]
        with patch.object(Path, "home", return_value=self.root):
            self.cli("start", "my-bot", "--goal", "Fix addition.", "--json")
        self.assertEqual(self.command.call_args.kwargs["state_root"], self.root / ".local/state/dot-sandbox")

    def test_reject_unsafe_or_unreadable_files_before_service(self):
        original = self.root / "goal.txt"
        original.write_bytes(b"Fix addition.")
        link = self.root / "link"
        link.symlink_to(original)
        too_big = self.root / "big"
        too_big.write_bytes(b"x" * 16385)
        hidden = self.root / ".env"
        hidden.write_bytes(b"Not a task.")
        for path in (link, too_big, hidden, self.root, self.root / "absent"):
            with self.subTest(path=path.name):
                out, err = self.cli("start", "my-bot", "--goal-file", str(path), "--json", expected=2)
                self.assertEqual(json.loads(out)["code"], "invalid")
                self.assertNotIn(str(path), out + err)
        self.command.assert_not_called()

    def test_goals_fail_closed_and_input_is_never_echoed(self):
        for data in (b"", b"  \n", b"\xff", b"private\x00text", "é".encode() * 8193,
                     "private\u202etext".encode()):
            out, err = self.cli("start", "my-bot", "--json", data=data, expected=2)
            self.assertEqual(json.loads(out)["code"], "invalid")
            self.assertNotIn("private", out + err)
        with patch.object(policy, "scan", side_effect=ValueError("private contents")):
            out, err = self.cli("start", "my-bot", "--goal", "private contents", expected=2)
            self.assertEqual(out, "")
            self.assertIn("UTF-8", err)
            self.assertNotIn("private", err)
        self.command.assert_not_called()
        self.cli("start", "my-bot", data=b"x" * 16384)
        self.command.assert_called_once()

    def test_invalid_arguments_are_machine_readable_and_redacted(self):
        for args in ((), ("private",), ("start", "../private"), ("status", "private"),
                     ("start", "my-bot", "--goal", "private", "--goal-file", "private"),
                     ("start", "my-bot", "--goal", "one", "--goal", "private"),
                     ("start", "my-bot", "--profile", "private"),
                     ("start", "my-bot", "--mode", "private"),
                     ("start", "my-bot", "--go", "private"), ("inspect", "../private"),
                     ("cancel", "A" * 32), ("history",), ("resume",), ("pause",), ("report",)):
            with self.subTest(args=args):
                out, err = self.cli(*args, "--json", expected=2)
                self.assertEqual(err, "")
                self.assertEqual(json.loads(out)["code"], "invalid")
                self.assertNotIn("private", out)
        for root in ("", "relative", "/tmp/../other"):
            os.environ["DOT_SANDBOX_AUTOPILOT_ROOT"] = root
            self.cli("status", "--json", expected=2)
        self.command.assert_not_called()

    def test_errors_and_incomplete_service_never_claim_success(self):
        for code, expected in (("invalid", 2), ("not_found", 3), ("conflict", 4), ("unavailable", 5)):
            self.command.side_effect = PublicError(code)
            out, err = self.cli("inspect", "a" * 32, "--json", expected=expected)
            self.assertEqual(err, "")
            self.assertEqual(json.loads(out), {"ok": False, "code": code, "error": "Local operation refused."})
        self.command.side_effect = OSError("private details")
        out, err = self.cli("status", "--json", expected=5)
        self.assertNotIn("private", out + err)
        self.command.side_effect = None
        for malformed in (None, {}, {"ok": True, "action": "cancel"}, {"ok": False, "action": "status"}):
            self.command.return_value = malformed
            out, err = self.cli("status", "--json", expected=5)
            self.assertEqual(json.loads(out)["code"], "unavailable")
        with patch.dict(sys.modules, {"autopilot.release": None}):
            self.assertIn("unavailable", self.cli("status", expected=5)[1])
            self.assertIn("usage:", self.cli("start", "--help")[0])

    def test_legacy_routes_without_autopilot_modules(self):
        legacy = SimpleNamespace(parser=Mock(return_value=0))
        with patch.dict(sys.modules, {"autopilot.commands": None, "autopilot.release": None, "projects": legacy}):
            with patch.object(sys, "argv", ["dot.py", "start", "my-bot"]):
                self.assertEqual(dot.main(), 0)
            legacy.parser.assert_called_once_with("start", ["my-bot"])
            out, err = self.cli("status", "--json", expected=5)
            self.assertEqual(json.loads(out)["code"], "unavailable")
            self.assertEqual(err, "")
