"""Fixed entry point. Real actions require both --live[-once] and RUN."""
from __future__ import annotations

import sys
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Sequence


# Fixed pilot inventory, not a discovery scan or the smaller Core updater.
# One or more entry points per component also reject importable empty stubs.
_REQUIRED = {
    "core": "name",
    "policy": "scan patch_scan",
    "intelligence": "specs",
    "bridge": "create_bridge",
    "bridge._protocol": "identifier",
    "bridge._service": "create_bridge",
    "autopilot.contracts": "CheckStatus State canonical_json digest new_id",
    "autopilot.state_guards": "validate_context",
    "autopilot.transitions": "validate_transition",
    "autopilot.db_schema": "connect create_schema",
    "autopilot.db_migrations": "migrate _require_safe_connection _validate_v1",
    "autopilot.task_journal": "transaction create_task append_event transition_locked history",
    "autopilot.stage_attempts": "begin_attempt finish_attempt attempt_history",
    "autopilot.action_reservations": "reserve acknowledge lookup",
    "autopilot.task_ownership": "claim assert_fence release",
    "autopilot.access_rules": "authorize",
    "autopilot.direct_config": "validate_config",
    "autopilot.state_location": "state_path",
    "autopilot.goal_parser": "parse_goal",
    "autopilot.project_inventory": "inventory_project",
    "autopilot.source_pin": "snapshot_source",
    "autopilot.project_dependencies": "analyze_dependencies",
    "autopilot.plan_format": "validate_plan",
    "autopilot.stage_gates": "validate_stage_criteria",
    "autopilot.target_paths": "validate_paths",
    "autopilot.stage_graph": "validate_dependencies",
    "autopilot.plan_approval": "evaluate_plan_approval",
    "autopilot.stage_selector": "Action Attempt Stage next_stage",
    "autopilot.executor_contract": "stage_scope",
    "autopilot.workspace_tree": "prepare_workspace",
    "autopilot.stage_handoff": "handoff_stage",
    "autopilot.stage_results": "collect_result",
    "autopilot.task_queue": "TaskQueue",
    "autopilot.sequential_run": "run_sequential",
    "autopilot.mcp_adapter": "MCPAdapter",
    "autopilot.tunnel_status": "TunnelReadiness",
    "autopilot.browser_calibration": "BrowserCalibrator",
    "autopilot.chat_guard": "ChatGuard",
    "autopilot.reply_correlation": "correlate_response",
    "autopilot.direct_handoff": "handoff_direct",
    "autopilot.bridge_acceptance": "check_clean_install",
    "autopilot.tool_schemas": "validate_tools",
    "autopilot.tool_stream": "assemble_tool_calls",
    "autopilot.tool_rounds": "ToolRounds",
    "autopilot.permission_gate": "HermesGate",
    "autopilot.commands": "main",
    "autopilot.hermes_tools": "HermesTools",
    "autopilot.personal_bridge": "create_personal_bridge",
    "autopilot.release": "command review_attempt validated_report",
    "autopilot.runtime46": "Supervisor control Meter",
    "autopilot.runtime46.controls": "control",
    "autopilot.runtime46.ledger": "Ledger",
    "autopilot.runtime46.supervisor": "Supervisor",
    "autopilot.verify46": "Verifier validate_export",
    "autopilot.verify46._export": "validate_export",
    "autopilot.verify46._flow": "Verifier",
    "autopilot.verify46._patch": "verify_patch",
    "autopilot.verify46._schema": "VerificationError",
    "watcher.atspi_preflight": "Probe preflight",
    "watcher.config_live": "load_config",
    "watcher.controller": "Controller",
    "watcher.coordinator": "SQLiteCoordinator",
    "watcher.driver": "Driver validate_binding",
    "watcher.launch": "main",
    "watcher.live": "preflight run provision check_provision",
    "watcher.pilot15h": "main",
    "watcher.receiver_host": "ReceiverHost",
    "watcher.runner": "Runner _check",
    "watcher.transport": "Transport",
}
_PACKAGES = {"bridge", "autopilot.runtime46", "autopilot.verify46", "watcher.coordinator"}


def _require_release() -> None:
    """Check a reviewed, immutable tree. This does not authenticate its bytes."""
    root = Path(__file__).absolute().parents[1]
    paths = {}
    # Do this before importing: neither an installed copy nor sys.modules
    # should repair a partial checkout. Never discover code from an input.
    for name in _REQUIRED:
        stem = root.joinpath(*name.split("."))
        path = stem / "__init__.py" if name in _PACKAGES else stem.with_suffix(".py")
        if path.resolve(strict=True) != path or not path.is_file() or not path.stat().st_size:
            raise ImportError(name)
        paths[name] = path

    for name in ("watcher", "autopilot"):
        spec = find_spec(name)
        if (spec is None or spec.origin is not None
                or set(spec.submodule_search_locations or ()) != {str(root / name)}):
            raise ImportError(name)

    for name, path in paths.items():
        spec = find_spec(name)
        if spec is None or spec.origin != str(path):
            raise ImportError(name)
        # With -m this very file is __main__; do not execute it twice.
        module = sys.modules[__name__] if name == "watcher.launch" else import_module(name)
        if (module.__file__ != str(path) or module.__spec__.origin != str(path)
                or not all(callable(getattr(module, key)) for key in _REQUIRED[name].split())):
            raise ImportError(name)


def _hold() -> int:
    # Never echo arguments, config values or exceptions to the service log.
    print('{"status":"HOLD","code":"ACCESS_ERROR"}', flush=True)
    return 2


def _path(raw: str) -> Path:
    path = Path(raw)
    if (path.anchor != "/" or path == path.parent or str(path) != raw
            or ".." in path.parts or "\x00" in raw):
        raise ValueError("noncanonical path")
    return path


def _observe(path: Path) -> int:
    """One explicitly requested, cold, read-only snapshot. Never a dispatch."""
    import json
    from dataclasses import asdict

    from . import atspi_preflight, config_live, driver, live, pilot15h, receiver_host

    cfg = config_live.load_config(path)
    if cfg.project != config_live.PILOT:
        return _hold()
    controls = (path, cfg.receiver_config)
    identities = tuple(receiver_host._identity(p, config=True) for p in controls)

    with live._lane_lock(cfg.lock_dir) as (lock, fd):
        def guard():
            # No run (including PAUSE), old activation or control replacement.
            # The operator grants and pristine journal must remain intact.
            if (config_live.load_config(path) != cfg
                    or tuple(receiver_host._identity(p, config=True) for p in controls) != identities):
                raise ValueError("control changed")
            live._check_lock(lock, fd)
            pilot15h._absent(cfg.lock_dir / "pilot15h.once")
            pilot15h._absent(cfg.gate)

        guard()
        pilot15h._check(path)
        if live.preflight(path) is not True:
            return _hold()
        guard()
        result = atspi_preflight.preflight(
            cfg.lane, cfg.pin, timeout_ms=cfg.timeout_ms,
            xwindow=driver._xwindow, access=driver._access)
        guard()
        if type(result) is not atspi_preflight.Probe:
            return _hold()
        if result.status == "HOLD":
            print(json.dumps(asdict(result)), flush=True)
            return 2
        if result != atspi_preflight.Probe("CHECKED", "SNAPSHOT", "OBSERVATION_ONLY"):
            return _hold()
        pilot15h._check(path)
        # The snapshot is not usable if the Autopilot ledger stopped being pristine.
        live._pristine(cfg)
        guard()
        print(json.dumps(asdict(result)), flush=True)
        return 0


def main(argv: Sequence[str] | None = None, *, driver=None) -> int:
    """Checks do not instantiate a driver. --once still requires injection.

    --observe uses read ports only, not a Transport ticket or a RUN grant.
    --live and --live-once use ONLY the packaged driver with a v2 plan.
    Neither is a dry run. There is no module/command selection from inputs.
    """
    args = tuple(sys.argv[1:] if argv is None else argv)
    if args in (("--help",), ("-h",)):
        print("python3 -E -s -B -m watcher.launch "
              "{--check | --check-config /path | --preflight /path | "
              "--observe /path | --live /path | --live-once /path}\n"
              "--observe reads the pinned UI once. Only --live and --live-once can submit.")
        return 0
    try:
        _require_release()
    except (Exception, SystemExit):
        return _hold()
    try:
        from .config_live import load_config
        from .live import preflight, run

        if args == ("--check",):
            print('{"status":"CHECKED","code":"IMPORTS_ONLY"}', flush=True)
            return 0
        if len(args) == 2 and args[0] == "--check-config":
            load_config(_path(args[1]))
            print('{"status":"CHECKED","code":"CONFIG_ONLY"}', flush=True)
            return 0
        if len(args) == 2 and args[0] == "--preflight":
            if preflight(_path(args[1])) is not True:
                return _hold()
            print('{"status":"CHECKED","code":"PILOT_READY"}', flush=True)
            return 0
        if len(args) == 2 and args[0] == "--observe":
            return _hold() if driver is not None else _observe(_path(args[1]))
        if len(args) == 2 and args[0] in ("--live", "--live-once"):
            if driver is not None:
                return _hold()
            return run(_path(args[1]), once=args[0] == "--live-once", operator=True)
        once = len(args) == 2 and args[0] == "--once"
        if driver is None or (not once and len(args) != 1):
            return _hold()
        return run(_path(args[-1]), driver=driver, once=once)
    except Exception:
        return _hold()


if __name__ == "__main__":
    raise SystemExit(main())
