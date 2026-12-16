"""Offline checks for the inert dotthird profile; no real identity, bus or UI."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import Mock, patch

from deploy import dotthird_preflight as check


class DotthirdTests(TestCase):
    def setUp(self):
        self.uid = 2303
        self.env = {
            "DISPLAY": ":73",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/dbus-uYx12,guid=" + "a" * 32,
            "AT_SPI_BUS_ADDRESS": "unix:abstract=/tmp/dbus-abc123",
        }
        self.flags = Obj(isolated=1, ignore_environment=1, no_user_site=1,
                         dont_write_bytecode=1, no_site=0)
        self.system = Obj(platform="linux", implementation=Obj(name="cpython"),
                          version_info=(3, 11, 0), maxsize=2**63 - 1,
                          executable="/trusted/python3.11", flags=self.flags)
        self.os = Obj(getresuid=Mock(return_value=(self.uid,) * 3),
                      getresgid=Mock(return_value=(self.uid,) * 3),
                      getgroups=Mock(return_value=[self.uid]), environ=self.env,
                      path=check.os.path, uname=Mock(return_value=Obj(machine="x86_64")))
        self.account = Mock(return_value=Obj(pw_name="dotthird"))
        self.require = Mock()
        self.ui = Mock(side_effect=AssertionError("UI must not run"))
        states = Obj(**{key: 1 for key in check._STATES})
        self.modules = {
            "gi": Obj(require_version=self.require),
            "gi.repository.Atspi": Obj(StateType=states, init=self.ui,
                                       set_timeout=self.ui, get_desktop=self.ui),
            "Xlib.X": Obj(IsViewable=2),
            "Xlib.Xatom": Obj(WINDOW=33, CARDINAL=6),
            "Xlib.display": Obj(Display=self.ui),
        }
        self.load = Mock(side_effect=lambda key: self.modules[key])
        self.enterContext(patch("pwd.getpwuid", self.account))
        self.enterContext(patch.object(check, "sys", self.system))
        self.enterContext(patch.object(check, "os", self.os))
        self.enterContext(patch.object(check, "importlib", Obj(import_module=self.load)))

    def expect(self, code, args=("--check", ":73")):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = check.main(args)
        ok = code == "RUNTIME_IMPORTS_ONLY"
        self.assertEqual(result, 0 if ok else 2)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(json.loads(out.getvalue()),
                         {"status": "CHECKED" if ok else "HOLD", "code": code})
        self.ui.assert_not_called()

    def test_api_imports_only(self):
        self.expect("RUNTIME_IMPORTS_ONLY")
        self.require.assert_called_once_with("Atspi", "2.0")
        self.assertEqual([call.args[0] for call in self.load.call_args_list], list(self.modules))

    def test_optional_atspi_address_and_local_abstract_bus(self):
        del self.env["AT_SPI_BUS_ADDRESS"]
        self.env["DBUS_SESSION_BUS_ADDRESS"] = "unix:abstract=dbus-local"
        self.system.version_info = (3, 12, 0)
        self.expect("RUNTIME_IMPORTS_ONLY")

    def test_no_default_or_live_mode(self):
        for args in ((), ("--live", ":73"), ("--check", ":73", "extra"),
                     ("--check", "host:73"), ("--check", ":073"),
                     ("--check", ":73.0"), ("--check", ":73\n")):
            with self.subTest(args=args):
                self.expect("BAD_ARGUMENTS", args)
        self.account.assert_not_called()
        self.load.assert_not_called()

    def test_default_python_310_rejected_before_imports(self):
        self.system.version_info = (3, 10, 99)
        self.expect("PYTHON_311_REQUIRED")
        self.load.assert_not_called()

    def test_architecture_and_required_interpreter_flags(self):
        with patch.object(self.system, "platform", "other"):
            self.expect("PLATFORM")
        with patch.object(self.system, "executable", "python3"):
            self.expect("INTERPRETER_FLAGS")
        for key in vars(self.flags):
            with self.subTest(key=key), patch.object(self.flags, key, not getattr(self.flags, key)):
                self.expect("INTERPRETER_FLAGS")
        self.load.assert_not_called()

    def test_user_not_taken_from_environment(self):
        self.env["USER"] = "dotthird"
        self.account.return_value = Obj(pw_name="another-user")
        self.expect("IDENTITY")
        self.load.assert_not_called()

    def test_privileged_or_mixed_ids(self):
        for name, ids in (("getresuid", (0, 0, 0)), ("getresuid", (5, 5, 0)),
                          ("getresuid", (5, 7, 5)), ("getresgid", (5, 0, 5)),
                          ("getgroups", [0, self.uid])):
            with self.subTest(name=name, ids=ids), patch.object(self.os, name, return_value=ids):
                self.expect("IDENTITY")
        self.load.assert_not_called()

    def test_display_not_overridden(self):
        self.env["DISPLAY"] = ":74"
        self.expect("DISPLAY")
        self.assertEqual(self.env["DISPLAY"], ":74")
        self.load.assert_not_called()

    def test_missing_session_bus(self):
        del self.env["DBUS_SESSION_BUS_ADDRESS"]
        self.expect("SESSION_BUS")
        self.load.assert_not_called()

    def test_no_nonlocal_shared_ambiguous_or_malformed_bus(self):
        for key, code in (("DBUS_SESSION_BUS_ADDRESS", "SESSION_BUS"),
                          ("AT_SPI_BUS_ADDRESS", "ATSPI_BUS")):
            for address in ("", "tcp:host=invalid", "autolaunch:", "unix:path=",
                            "unix:path=relative", "unix:path=/tmp/../bus",
                            "unix:path=/tmp/x;unix:abstract=other", "unix:path=/tmp/x%3bother",
                            "unix:abstract=x,guid=zzz", "unix:path=/run/user/2303/bus",
                            "unix:path=/run/user/2304/a", "unix:path=/run/dbus/system_bus_socket"):
                with self.subTest(key=key, address=address), patch.dict(self.env, {key: address}):
                    self.expect(code)
        self.load.assert_not_called()

    def test_incomplete_gi_or_xlib(self):
        for key in list(self.modules):
            with self.subTest(key=key), patch.dict(self.modules):
                del self.modules[key]
                self.expect("GI_ATSPI" if key.startswith("gi") else "XLIB")
        with patch.object(self.modules["gi.repository.Atspi"].StateType, "BUSY", None):
            self.expect("GI_ATSPI")
        with patch.object(self.modules["Xlib.display"], "Display", None):
            self.expect("XLIB")

    def test_no_raw_error_details(self):
        self.require.side_effect = ValueError("private diagnostic")
        self.expect("GI_ATSPI")
        self.account.side_effect = OSError("private diagnostic")
        self.expect("RUNTIME_ERROR")

    def test_inert_foreground_review_plan(self):
        plan = json.loads((Path(check.__file__).parent / "dotthird-session.plan.json.in")
                          .read_text(encoding="utf-8"))
        self.assertIs(plan["activation"], False)
        self.assertIs(plan["autostart"], False)
        self.assertIsNone(plan["live_command"])
        self.assertEqual(plan["restart"], "never")
        self.assertEqual(plan["identity"]["user"], "dotthird")
        self.assertIs(plan["identity"]["allow_root"], False)
        self.assertEqual(plan["session"]["boundary"], "dbus-run-session")
        self.assertIs(plan["session"]["start_new_bus_for_watcher"], False)
        self.assertIs(plan["session"]["existing_client_and_watcher_share_bus"], True)
        security = plan["supervision"]
        self.assertEqual(security["mode"], "foreground")
        self.assertIs(security["no_new_privileges"], True)
        self.assertEqual(security["address_families"], ["AF_UNIX"])
        self.assertEqual(security["writable_only"],
                         ["@JOURNAL@", "@COORDINATOR@", "@RECEIVER_DIR@", "@LOCK_DIR@"])
        self.assertEqual(security["read_only"], ["@CODE@", "@CONTROL@", "@ROOT@"])
        self.assertEqual(security["inaccessible"], ["@CONTROL@/operator.json"])
        self.assertEqual(plan["non_authorizing_checks"], [
            ["@PYTHON@", "-I", "-B", "@CODE@/deploy/dotthird_preflight.py", "--check",
             ":@DISPLAY_NUMBER@"],
            ["@PYTHON@", "-E", "-s", "-B", "-m", "watcher.launch", "--check"],
        ])
        guards = plan["required_external_guards"]
        self.assertIs(guards["independent_approval_required"], True)
        self.assertIs(guards["automatic_recovery"], False)
        self.assertEqual(guards["persistent_once_latch"], "@LOCK_DIR@/pilot15h.once")
        self.assertEqual(guards["shared_lane_lock"], "@LOCK_DIR@/dot3.lock")
        self.assertEqual(guards["run_gate"], "@CONTROL@/RUN.state")
