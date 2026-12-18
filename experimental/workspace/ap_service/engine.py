"""Deterministic proposal composition for service tick, never an effect executor."""
from __future__ import annotations

import json

from .adapters import PackageAdapters
from .contract import canonical_json, decision, decision_shape, hold, safe_id, snapshot_shape
from .recovery import recover
from .scheduler import gate

_DISABLED = PackageAdapters()
_TERMINAL = frozenset({"DONE", "DEPLOYED", "CANCELED", "CANCELLED", "COMPLETED", "ACCEPTED", "EXPIRED"})
_STOPPED = frozenset({"PAUSED", "STOPPED"})
_RECOVERY_STATES = frozenset({"UNKNOWN", "STALE", "REBOOT", "RECOVERING", "UNCERTAIN", "CANCELLED_UNKNOWN"})
_GATED = frozenset({"ASSIGN", "RESUME"})
_ROUTED = _GATED | {"HANDOFF"}


def _verdict(value: object, snapshot: dict) -> dict:
    if not decision_shape(value, snapshot):
        raise ValueError("invalid decision envelope")
    return json.loads(canonical_json(value))


def _companion(name: str, port, snapshot: dict, frozen: str) -> dict:
    if port is None:
        return hold(snapshot, "missing_companion", dependency=name)
    try:
        # Never pass DB state or a previous stage's mutable input across the boundary.
        return _verdict(port(json.loads(frozen)), snapshot)
    except Exception:
        return hold(snapshot, "invalid_companion_result", dependency=name)


def _proof(check, *values: dict) -> bool:
    if check is None:
        return False
    try:
        return check(*(json.loads(canonical_json(value)) for value in values)) is True
    except Exception:
        return False


def _schedule(snapshot: dict, action: str) -> dict | None:
    try:
        result = gate(snapshot, action=action)
        if result is None:
            return None
        result = _verdict(result, snapshot)
        if result["action"] not in {"WAIT", "HOLD"}:
            raise ValueError("time gate cannot authorize a dispatch")
        return result
    except Exception:
        return hold(snapshot, "invalid_schedule_result")


def _recovery(snapshot: dict, *, terminal: bool) -> dict | None:
    try:
        result = recover(snapshot)
        if result is None:
            return None
        result = _verdict(result, snapshot)
        action = result["action"]
        if action in {"WAIT", "HOLD"}:
            return result
        nonexecuting = result["payload"].get("external_action_allowed") is False
        if action == "CHECK" and nonexecuting and result["payload"].get("lookup_only") is True:
            # Unknown receipt: reconcile only, no readiness/acceptance transition.
            return result
        if action == "RESUME" and terminal:
            return hold(snapshot, "terminal_recovery_conflict")
        if action == "RESUME" and nonexecuting and safe_id(result["payload"].get("slot_id")):
            # Preserve the bundled recovery adapter's verified slot and checkpoint.
            return result
        raise ValueError("invalid recovery action")
    except Exception:
        return hold(snapshot, "invalid_recovery_result")


def _route(snapshot: dict, intent: dict, packages: PackageAdapters, frozen: str, *,
           keep_recovery: bool = False) -> dict:
    action = intent["action"]
    if action in _GATED:
        time_gate = _schedule(snapshot, action)
        if time_gate is not None:
            return time_gate
    if not snapshot["allowed_slots"]:
        return hold(snapshot, "no_allowed_slot")
    routed = _companion("ap_routes.assign", packages.assign, snapshot, frozen)
    if routed["action"] in {"WAIT", "HOLD"}:
        return routed
    if routed["action"] != action:
        return hold(snapshot, "route_action_mismatch")
    if not _proof(packages.route_proof, snapshot, intent, routed):
        return hold(snapshot, "route_contract_unconfirmed")
    # Routing of recovered work may confirm, never replace, the proven packet.
    return intent if keep_recovery else routed


def evaluate_tick(snapshot: object, *, packages: PackageAdapters) -> dict:
    """Compose independent policy verdicts with explicit, effect-free adapters."""
    if not snapshot_shape(snapshot):
        return hold(snapshot, "invalid_snapshot")
    try:
        frozen = canonical_json(snapshot)
        snapshot = json.loads(frozen)
    except ValueError:
        return hold(snapshot, "invalid_snapshot")
    if type(packages) is not PackageAdapters:
        return hold(snapshot, "invalid_package_binding")

    mode = snapshot["policy"].get("mode", "RUN")
    if type(mode) is not str or mode not in {"RUN", "PAUSE", "STOP"}:
        return hold(snapshot, "unknown_service_mode")
    if mode != "RUN" or snapshot["status"] in _STOPPED:
        return hold(snapshot, "operator_stop")
    terminal = snapshot["status"] in _TERMINAL
    recovery = _recovery(snapshot, terminal=terminal)
    if recovery is not None:
        if recovery["action"] == "RESUME":
            return _route(snapshot, recovery, packages, frozen, keep_recovery=True)
        return recovery
    if snapshot["status"] in _RECOVERY_STATES:
        return hold(snapshot, "missing_recovery_proof")
    if terminal:
        return decision(snapshot, "WAIT", "already_terminal")

    intent = _companion("ap_core.decide", packages.decide, snapshot, frozen)
    action = intent["action"]
    if action in {"CHECK", "DONE"}:
        intent = _companion("ap_accept.evaluate", packages.evaluate, snapshot, frozen)
        action = intent["action"]
        if action not in {"WAIT", "CHECK", "FIX", "DONE", "HOLD"}:
            return hold(snapshot, "invalid_acceptance_action")
    if action == "FIX":
        return intent if _proof(packages.fix_proof, snapshot, intent) else hold(
            snapshot, "fix_contract_unconfirmed")
    return _route(snapshot, intent, packages, frozen) if action in _ROUTED else intent


def tick(snapshot: dict) -> dict:
    """Explicit 060 profiles only; legacy snapshots stay unbound."""
    if snapshot_shape(snapshot):
        if snapshot['status'] == 'AP060_QUEUE':
            from .integration import observe
            return observe(snapshot)
        if 'scope' in snapshot['policy']:
            from .integration import plan
            return plan(snapshot)
    return evaluate_tick(snapshot, packages=_DISABLED)
