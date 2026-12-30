"""Offline local-pilot release checks; no UI, state, or live execution."""
from contextlib import redirect_stdout
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from watcher import launch


ROOT = Path(__file__).resolve().parents[1]
# This list is independent of the launcher's manifest and of directory contents.
SOURCES = {f"autopilot/{name}.py" for name in """
            contracts state_guards transitions db_schema db_migrations
            task_journal stage_attempts action_reservations task_ownership access_rules
            direct_config state_location goal_parser project_inventory source_pin
            project_dependencies plan_format stage_gates target_paths stage_graph
            plan_approval stage_selector executor_contract workspace_tree stage_handoff
            stage_results task_queue sequential_run mcp_adapter tunnel_status
            browser_calibration chat_guard reply_correlation direct_handoff bridge_acceptance
            tool_schemas tool_stream tool_rounds permission_gate
        """.split()}
SOURCES.update(f"autopilot/{name}.py" for name in """
    commands hermes_tools personal_bridge release
    runtime/__init__ runtime/controls runtime/ledger runtime/supervisor
    verification/__init__ verification/_export verification/_flow verification/_patch verification/_schema
""".split())
SOURCES.update(f"watcher/{name}.py" for name in """
    config_live controller coordinator/__init__ driver launch live pilot
    receiver_host runner transport
""".split())
SOURCES.update({"core.py", "intelligence.py", "policy.py",
                "bridge/__init__.py", "bridge/_protocol.py", "bridge/_service.py"})


class LocalPilotImports(unittest.TestCase):
    def invoke(self, args=("--check",), **kwargs):
        with redirect_stdout(StringIO()) as output:
            result = launch.main(args, **kwargs)
        return result, json.loads(output.getvalue())

    def held(self, *args, **kwargs):
        self.assertEqual(self.invoke(*args, **kwargs),
                         (2, {"status": "HOLD", "code": "ACCESS_ERROR"}))

    def test_complete_local_tree_imports_without_constructing_driver(self):
        from watcher import driver
        with patch.object(driver.Driver, "__init__", side_effect=AssertionError) as init:
            self.assertEqual(self.invoke(), (0, {"status": "CHECKED", "code": "IMPORTS_ONLY"}))
            init.assert_not_called()
        self.assertEqual(len(SOURCES), 68)
        for relative in sorted(SOURCES):
            with self.subTest(source=relative):
                name = relative[:-3].removesuffix("/__init__").replace("/", ".")
                self.assertIn(name, sys.modules)
                self.assertEqual(Path(sys.modules[name].__file__), ROOT / relative)

    def test_every_required_source_is_mandatory_even_after_import(self):
        # A cached module is still importable after its source disappears.
        self.assertEqual(self.invoke()[0], 0)
        original = Path.stat

        def missing(path, *args, **kwargs):
            if path == absent:
                raise FileNotFoundError("private source detail")
            return original(path, *args, **kwargs)

        for relative in sorted(SOURCES):
            absent = ROOT / relative
            with self.subTest(source=relative), patch.object(Path, "stat", missing):
                self.held()

    def test_unavailable_module_outside_live_dependency_subset(self):
        with patch.dict(sys.modules, {"autopilot.permission_gate": None}):
            self.held()

    def test_importable_stub_does_not_count_as_release(self):
        with patch.object(import_module("autopilot.release"), "command", None):
            self.held()

    def test_reject_foreign_module_even_when_local_file_exists(self):
        component = import_module("autopilot.project_inventory")
        with patch.object(component, "__file__", "foreign/project_inventory.py"):
            self.held()
        with patch.object(component.__spec__, "origin", "foreign/project_inventory.py"):
            self.held()

    def test_no_namespace_overlay(self):
        spec = import_module("autopilot").__spec__
        with patch.object(spec, "submodule_search_locations", [str(ROOT / "autopilot"), "other"]):
            self.held()

    def test_partial_tree_cannot_reach_config_preflight_or_injected_run(self):
        from watcher import config_live, live
        with (patch.dict(sys.modules, {"autopilot.bridge_acceptance": None}),
              patch.object(config_live, "load_config") as load,
              patch.object(live, "preflight") as preflight,
              patch.object(live, "run") as run):
            self.held(("--check-config", "/synthetic"))
            self.held(("--preflight", "/synthetic"))
            self.held(("--once", "/synthetic"), driver=object())
            load.assert_not_called()
            preflight.assert_not_called()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
