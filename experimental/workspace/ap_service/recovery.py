"""Read-only reboot, stale-progress and ambiguous-effect decisions.

The single writer must build recovery facts from a current journal projection.
A decision is not a reservation, an acceptance receipt or an effect permit.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re

from ._legacy.alpha17 import recovery as _attempt
from ._legacy.beta17 import recovery as _project

_MAX_INT = (1 << 63) - 1
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SHA = re.compile(r"[0-9a-f]{64}")
_SCOPE = ("project_id", "task_id", "attempt", "revision")
_UNCERTAIN = frozenset({"UNKNOWN", "STALE", "CANCELLED_UNKNOWN", "UNCERTAIN"})
_PENDING_PHASES = _UNCERTAIN | {"IN_FLIGHT", "RESERVED", "START"}
_RECOVERY_STATUS = _PENDING_PHASES | {"REBOOT", "REBOOTED", "RECOVERING", "STARTING", "DISPATCHING"}
_CLEAN_STATUS = frozenset({"READY", "REBOOT", "REBOOTED", "RECOVERING"})
_TERMINAL_STATUS = frozenset({"DONE", "COMPLETED", "ACCEPTED", "CANCELLED", "EXPIRED"})
_STATE = frozenset({"CLEAN", "IN_FLIGHT", "UNKNOWN", "STALE"})


class _Invalid(ValueError):
    pass


def _need(condition: bool, code: str) -> None:
    if not condition:
        raise _Invalid(code)


def _token(value: object, validator: re.Pattern[str] = _ID) -> bool:
    return type(value) is str and validator.fullmatch(value) is not None


def _integer(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= _MAX_INT


def _object(value: object, code: str) -> dict:
    _need(type(value) is dict, code)
    return value


def _scope(value: dict) -> tuple[str, str, int, int]:
    fields = tuple(value.get(name) for name in _SCOPE)
    _need(
        _token(fields[0]) and _token(fields[1])
        and _integer(fields[2]) and _integer(fields[3]),
        "RECOVERY_SCOPE_INVALID",
    )
    return fields


def _intent(snapshot: dict, action: str, reason: str, **payload: object) -> dict:
    task, revision = snapshot.get("task_id"), snapshot.get("revision")
    return {
        "version": 1,
        "task_id": task if type(task) is str else None,
        "revision": revision if _integer(revision) else None,
        "action": action,
        "reason": reason,
        "payload": payload,
    }


def _digest(domain: str, *fields: object) -> str:
    packed = json.dumps([domain, *fields], ensure_ascii=True, separators=(",", ":"))
    return sha256(packed.encode("ascii")).hexdigest()


def _next_action(value: object) -> dict:
    obj = _object(value, "RECOVERY_NEXT_ACTION_INVALID")
    _need(
        set(obj) == {"kind", "step_id", "spec_sha256"}
        and type(obj["kind"]) is str and obj["kind"] in {"CONTINUE", "VERIFY", "FIX"}
        and _token(obj["step_id"]) and _token(obj["spec_sha256"], _SHA),
        "RECOVERY_NEXT_ACTION_INVALID",
    )
    return {"kind": obj["kind"], "step_id": obj["step_id"], "spec_sha256": obj["spec_sha256"]}


def _handoff(value: object) -> dict:
    obj = _object(value, "RECOVERY_HANDOFF_MISSING")
    _need(
        set(obj) == {"slot_id", "diff_sha256", "results_sha256", "failures_sha256", "next_action"}
        and _token(obj["slot_id"], _EVENT_ID)
        and all(_token(obj[name], _SHA) for name in ("diff_sha256", "results_sha256", "failures_sha256")),
        "RECOVERY_HANDOFF_INVALID",
    )
    return {
        "slot_id": obj["slot_id"],
        "diff_sha256": obj["diff_sha256"],
        "results_sha256": obj["results_sha256"],
        "failures_sha256": obj["failures_sha256"],
        "next_action": _next_action(obj["next_action"]),
    }


def handoff_digest(
    binding: dict, checkpoint_sha256: str, checkpoint_boot_id: str,
    current_boot_id: str, handoff: dict,
) -> str:
    """Canonical pin for a verified handoff, not an attestation generator.

    A caller must obtain the expected digest independently. Copying a computed
    digest from the candidate handoff into its proof supplies no new evidence.
    """
    scope = _scope(_object(binding, "RECOVERY_SCOPE_INVALID"))
    _need(_token(checkpoint_sha256, _SHA), "RECOVERY_CHECKPOINT_DIGEST_INVALID")
    _need(_token(checkpoint_boot_id) and _token(current_boot_id), "RECOVERY_BOOT_UNKNOWN")
    carry = _handoff(handoff)
    nxt = carry["next_action"]
    return _digest(
        "ap_service/recovery-handoff/v1", *scope,
        checkpoint_sha256, checkpoint_boot_id, current_boot_id,
        carry["slot_id"], carry["diff_sha256"], carry["results_sha256"],
        carry["failures_sha256"], nxt["kind"], nxt["step_id"], nxt["spec_sha256"],
    )


def _explicit_uncertainty(snapshot: dict, checkpoint: dict) -> bool:
    status, phase = snapshot.get("status"), checkpoint.get("phase")
    return (
        (type(status) is str and status in _UNCERTAIN)
        or (type(phase) is str and phase in _PENDING_PHASES)
        or checkpoint.get("unresolved_effect") is True
    )


def _lookup(snapshot: dict, reason: str, rebooted: bool, claim: dict, key: str) -> dict:
    return _intent(
        snapshot, "CHECK", reason, lookup_only=True, external_action_allowed=False, rebooted=rebooted,
        original_attempt=snapshot["attempt"], event_id=claim["event_id"],
        event_revision=claim["event_revision"], input_sha256=claim["input_sha256"],
        lookup_key=key,
    )


def _inflight(
    snapshot: dict, checkpoint: dict, record: dict,
    scope: tuple[str, str, int, int], rebooted: bool,
) -> dict:
    proj, task, attempt, revision = scope
    claim = _object(record.get("claim"), "RECOVERY_ORIGINAL_CLAIM_UNKNOWN")
    _need(
        set(claim) == {"event_id", "event_revision", "input_sha256"}
        and _token(claim["event_id"], _EVENT_ID)
        and _integer(claim["event_revision"], 1) and claim["event_revision"] <= revision
        and _token(claim["input_sha256"], _SHA),
        "RECOVERY_ORIGINAL_CLAIM_INVALID",
    )
    # No current time, boot ID or current revision in this key: repeated
    # read-only checks refer to the same consumed intent after a restart.
    key = _digest("ap_service/recovery-lookup/v1", proj, task, attempt,
                  claim["event_id"], claim["event_revision"], claim["input_sha256"])
    if rebooted:
        return _lookup(snapshot, "RECOVERY_REBOOT_LOOKUP_ONLY", rebooted, claim, key)
    if record["state"] == "STALE" or snapshot["status"] == "STALE":
        return _lookup(snapshot, "RECOVERY_STALE_LOOKUP_ONLY", rebooted, claim, key)
    if record["state"] == "UNKNOWN" or _explicit_uncertainty(snapshot, checkpoint):
        return _lookup(snapshot, "RECOVERY_UNKNOWN_LOOKUP_ONLY", rebooted, claim, key)

    active = _object(record.get("active"), "RECOVERY_PROGRESS_UNKNOWN")
    limits = snapshot["limits"]
    idle, hard = limits.get("recovery_idle_timeout"), limits.get("recovery_hard_timeout")
    _need(_integer(idle, 1) and _integer(hard, 1), "RECOVERY_TIMEOUT_POLICY_UNKNOWN")
    try:
        # Legacy implementation handles exclusive bounds, time conflicts and
        # unknown progress; only the RUNNING branch is used. Outcome/receipt
        # data cannot request a retry through this adapter.
        policy = _attempt.Policy(idle_timeout=idle, hard_timeout=hard)
        pending = _attempt.Attempt(
            task, key, active.get("worker_id"), active.get("pool_id"), attempt,
            active.get("started_at"), active.get("progress_at"), active.get("deadline"),
        )
        decision = _attempt.evaluate(pending, policy, now=snapshot["now_utc"])
    except ValueError:
        raise _Invalid("RECOVERY_PROGRESS_INVALID") from None
    if decision.state == "WAIT":
        return _intent(snapshot, "WAIT", "RECOVERY_IN_PROGRESS",
                       next_check_at=decision.next_check_at)
    if decision.reason in {"HUNG", "ATTEMPT_TIMEOUT", "DEADLINE_REACHED"}:
        return _lookup(snapshot, f"RECOVERY_{decision.reason}_LOOKUP_ONLY", rebooted, claim, key)
    return _intent(snapshot, "HOLD", f"RECOVERY_{decision.reason}")


def _records(value: object, code: str) -> list:
    _need(type(value) is list and len(value) <= 512 and all(type(row) is dict for row in value), code)
    return value


def _slots(value: list) -> frozenset[str]:
    _need(len(value) <= 512, "RECOVERY_ALLOWED_SLOTS_INVALID")
    result = set()
    for entry in value:
        slot = entry.get("slot_id") if type(entry) is dict else entry
        _need(_token(slot, _EVENT_ID) and slot not in result, "RECOVERY_ALLOWED_SLOTS_INVALID")
        result.add(slot)
    return frozenset(result)


def _clean(
    snapshot: dict, record: dict,
    scope: tuple[str, str, int, int], prior_boot: str, current_boot: str,
) -> dict:
    _need("claim" in record and record["claim"] is None, "RECOVERY_CLEAN_CLAIM_CONFLICT")
    _need(record.get("active") is None, "RECOVERY_CLEAN_ACTIVE_CONFLICT")
    plan = _object(record.get("project"), "RECOVERY_PLAN_UNKNOWN")
    saved = _object(record.get("saved"), "RECOVERY_CHECKPOINT_UNKNOWN")
    proof = _object(record.get("evidence"), "RECOVERY_CHECKPOINT_NOT_ATTESTED")
    completed = _records(saved.get("completed"), "RECOVERY_INVENTORY_UNKNOWN")
    steps = _records(plan.get("steps"), "RECOVERY_PLAN_UNKNOWN")
    _need(
        _integer(proof.get("revision")) and proof["revision"] == scope[3]
        and _token(proof.get("boot_id")) and proof["boot_id"] == current_boot,
        "RECOVERY_EVIDENCE_FENCE_MISMATCH",
    )
    try:
        parsed = []
        for step in steps:
            needs = step.get("needs")
            _need(type(needs) is list and len(needs) <= 512, "RECOVERY_PLAN_INVALID")
            parsed.append(_project.Step(step.get("step_id"), step.get("spec_sha256"), tuple(needs)))
        project = _project.Project(
            scope[0], plan.get("epoch"), snapshot["policy"]["mode"], plan.get("deadline"),
            tuple(parsed), snapshot["policy"].get("allow_resume"),
        )
        cp = _project.Checkpoint(
            saved.get("project_id"), saved.get("epoch"), saved.get("plan_sha256"),
            saved.get("sequence"), saved.get("saved_at"), saved.get("phase"),
            saved.get("deadline"),
            tuple(_project.AcceptedStep(item.get("step_id"), item.get("result_sha256"),
                                        item.get("review_sha256")) for item in completed),
            saved.get("inflight_step"),
        )
        attested = _project.RecoveryEvidence(
            proof.get("checkpoint_sha256"), proof.get("observed_at"),
            proof.get("independent"), proof.get("history_complete"), proof.get("unresolved_effect"),
        )
    except _Invalid:
        raise
    except ValueError:
        raise _Invalid("RECOVERY_CHECKPOINT_DATA_INVALID") from None

    decision = _project.recover(project, cp, attested, now=snapshot["now_utc"])
    if decision.state == "WAIT":
        return _intent(snapshot, "WAIT", f"RECOVERY_{decision.reason}")
    if decision.state != "SIMULATE_ONLY" or decision.next_step is None:
        # In particular, "FINAL" from the legacy project fixture is not
        # Autopilot acceptance and does not create a DONE result.
        return _intent(snapshot, "HOLD", f"RECOVERY_{decision.reason}",
                       acceptance_required=decision.reason in {"PROJECT_ACCEPTED", "TERMINAL_REVIEW_REQUIRED"})

    handoff = _handoff(record.get("handoff"))
    expected = handoff_digest(record["binding"], cp.sha256, prior_boot, current_boot, handoff)
    _need(
        _token(proof.get("handoff_sha256"), _SHA) and proof["handoff_sha256"] == expected,
        "RECOVERY_HANDOFF_DIGEST_MISMATCH",
    )
    _need(handoff["slot_id"] in _slots(snapshot["allowed_slots"]), "RECOVERY_SLOT_NOT_ALLOWED")
    next_action = handoff["next_action"]
    expected_step = next(step for step in parsed if step.step_id == decision.next_step)
    _need(
        next_action["step_id"] == expected_step.step_id
        and next_action["spec_sha256"] == expected_step.spec_sha256,
        "RECOVERY_NEXT_ACTION_MISMATCH",
    )
    # Intent for the next uncompleted step; not a new attempt or a duplicate
    # dispatch. The service must still apply its schedule/route/CAS gates.
    return _intent(
        snapshot, "RESUME", "RECOVERY_CLEAN_BOUNDARY", original_attempt=scope[2],
        external_action_allowed=False,
        rebooted=prior_boot != current_boot, deadline=cp.deadline,
        checkpoint_sha256=cp.sha256, checkpoint_sequence=cp.sequence,
        candidate_key=decision.candidate_key, handoff_sha256=expected, **handoff,
    )


def recover(snapshot: dict) -> dict | None:
    """Return a contract intent for recovery, or None for a normal snapshot.

    Expected recovery facts are namespaced in checkpoint.recovery. This pure
    function authenticates neither the journal projection nor receipt sources.
    In particular, a timeout, reboot or missing result never authorizes reuse
    of a slot, ASSIGN, FIX, DONE or repeating an ambiguous effect.
    """
    if type(snapshot) is not dict:
        return _intent({}, "HOLD", "RECOVERY_SNAPSHOT_INVALID")
    try:
        _need(
            type(snapshot.get("version")) is int and snapshot["version"] == 1
            and type(snapshot.get("status")) is str and bool(snapshot["status"])
            and type(snapshot.get("project_id")) is str and bool(snapshot["project_id"])
            and type(snapshot.get("task_id")) is str and bool(snapshot["task_id"])
            and _integer(snapshot.get("attempt")) and _integer(snapshot.get("revision"))
            and _integer(snapshot.get("now_utc"))
            and all(type(snapshot.get(k)) is list for k in (
                "requirements", "dependencies", "evidence", "workers", "allowed_slots",
                "history", "artifacts",
            ))
            and all(type(snapshot.get(k)) is dict for k in ("checkpoint", "limits", "policy")),
            "RECOVERY_SNAPSHOT_INVALID",
        )
        checkpoint, current_policy = snapshot["checkpoint"], snapshot["policy"]
        status = snapshot["status"]
        uncertain = _explicit_uncertainty(snapshot, checkpoint)
        if "recovery" not in checkpoint and not uncertain and status not in _RECOVERY_STATUS:
            return None
        _need(status not in _TERMINAL_STATUS, "RECOVERY_TERMINAL_STATUS_CONFLICT")
        scope = _scope(snapshot)
        record = _object(checkpoint.get("recovery"), "RECOVERY_PROJECTION_UNKNOWN")
        _need(
            type(record.get("version")) is int and record["version"] == 1
            and type(record.get("state")) is str and record["state"] in _STATE,
            "RECOVERY_PROJECTION_INVALID",
        )
        binding = _object(record.get("binding"), "RECOVERY_SCOPE_INVALID")
        _need(set(binding) == set(_SCOPE) and _scope(binding) == scope, "RECOVERY_SCOPE_MISMATCH")
        mode = current_policy.get("mode")
        _need(type(mode) is str, "RECOVERY_MODE_UNKNOWN")
        if mode == "STOP":
            return _intent(snapshot, "HOLD", "RECOVERY_STOPPED")
        if mode == "PAUSE":
            return _intent(snapshot, "WAIT", "RECOVERY_PAUSED")
        _need(mode == "RUN", "RECOVERY_MODE_UNKNOWN")
        old, current = record.get("checkpoint_boot_id"), current_policy.get("recovery_boot_id")
        _need(_token(old) and _token(current), "RECOVERY_BOOT_UNKNOWN")
        _need(status not in {"REBOOT", "REBOOTED"} or old != current, "RECOVERY_BOOT_CONFLICT")

        if record["state"] != "CLEAN":
            return _inflight(snapshot, checkpoint, record, scope, old != current)
        _need(not uncertain and status in _CLEAN_STATUS, "RECOVERY_CLEAN_STATUS_CONFLICT")
        return _clean(snapshot, record, scope, old, current)
    except _Invalid as exc:
        return _intent(snapshot, "HOLD", str(exc))
