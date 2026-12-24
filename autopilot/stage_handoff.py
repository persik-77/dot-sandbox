"""Offline, fenced handoff of one prepared stage to an injected test port.

The coordinator owns task transitions, plan/approval provenance, independent
verification and budget accounting. This module owns only the two short
transactions for the handoff intent and its receipt. No model selection,
transport, execution or task completion is implemented here.
"""

import json
import re
import sqlite3
from collections.abc import Callable, Mapping

from autopilot.contracts import (
    ConflictError, ContractError, Fence, PolicyError, State, canonical_json, digest,
)
from autopilot.task_journal import append_event, history, transaction
from autopilot.action_reservations import acknowledge, lookup
from autopilot.task_ownership import assert_fence
from autopilot.direct_config import effective_limits, validate_config
from autopilot.plan_format import PlanError, validate_stage
from autopilot.executor_contract import stage_scope

__all__ = [
    "handoff_stage", "handoff_reference", "HandoffError", "HandoffDenied", "HandoffConflict",
    "HandoffStorageError",
]


class HandoffError(ContractError):
    """Malformed inputs or an invalid preparation record."""


class HandoffDenied(HandoffError, PolicyError):
    """Current authorization, readiness or budget evidence is insufficient."""


class HandoffConflict(HandoffError, ConflictError):
    """The owner, task, attempt, request or receipt no longer matches."""


class HandoffStorageError(HandoffError):
    """The ledger is unavailable; recover the same request, never retry blindly."""


_ACTION = "handoff_stage"
_INTENT = "STAGE_HANDOFF_INTENT"
_ACK = "STAGE_HANDOFF_ACKNOWLEDGED"
_HOLD = "STAGE_HANDOFF_NEEDS_INPUT"
_IDS = ("task_id", "stage_id", "attempt_id", "request_id", "input_digest")
_PROOFS = (
    "dependencies_verified", "workspace_verified", "scope_verified", "budget_available",
)


def _snapshot(raw: Mapping) -> dict:
    try:
        if isinstance(raw, Mapping):
            result = json.loads(canonical_json(raw))
            if type(result) is dict:
                return result
    except Exception:
        pass
    raise HandoffError("expected an unambiguous JSON mapping")


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise HandoffError("duplicate stored field")
    return result


def _stored(raw: str) -> dict:
    if type(raw) is not str:
        raise HandoffError("expected stored JSON text")
    return _snapshot(json.loads(raw, object_pairs_hook=_unique))


def _text(value: object) -> bool:
    return type(value) is str and bool(value.strip()) and "\x00" not in value


def _matches(pattern: str, value: object) -> bool:
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _integer(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value < 2**63


def _validate_stage(stage: dict, stage_id: str) -> None:
    try:
        checked = validate_stage(stage)
    except PlanError:
        raise HandoffError("invalid stage specification") from None
    if checked["stage_id"] != stage_id:
        raise HandoffError("mismatched stage specification")


def _access(stage: dict, policy: dict, mode: str) -> dict:
    # Preserve A033's exact wire format and operation order. A031 owns the
    # same projection for A025 plans and the A036 local scheduler.
    paths = stage["allowed_paths"]
    scope = stage_scope(paths, policy, mode=mode)
    rights = {path: [] for path in paths}
    for operation, granted in scope.items():
        for path in granted:
            rights[path].append(operation)
    return rights


def _verify(stage: dict, binding: dict, proofs: dict) -> None:
    fields = {"binding_digest", "approval_required", "approved_plan_digest", "cancelled", *_PROOFS}
    if set(proofs) != fields or type(proofs["approval_required"]) is not bool:
        raise HandoffError("incomplete or invalid coordinator proofs")
    if proofs["binding_digest"] != digest(binding):
        raise HandoffConflict("coordinator proofs do not cover this attempt")
    if proofs["cancelled"] is not False or any(proofs[k] is not True for k in _PROOFS):
        raise HandoffDenied("stage is cancelled or lacks positive readiness evidence")
    approved = proofs["approved_plan_digest"]
    if stage["approval_required"] or proofs["approval_required"] or approved is not None:
        if approved != binding["plan_digest"]:
            raise HandoffDenied("current plan approval is missing or stale")


def _packet(
    db: sqlite3.Connection, fence: Fence, version: int, ids: dict, policy: dict,
    proofs: dict, now: int,
) -> tuple[dict, list, str]:
    assert_fence(db, fence, now)
    events = history(db, fence.task_id)
    row = db.execute(
        """SELECT t.project, t.state, t.version, t.updated_ms, t.config_json,
                  o.chat_key, o.workspace_key, s.spec_json, a.attempt_id,
                  a.number, a.binding_json, a.started_ms, a.ended_ms
           FROM tasks t JOIN owners o ON o.task_id = t.task_id
           JOIN attempts a ON a.task_id = t.task_id
           JOIN stages s ON s.task_id = a.task_id AND s.stage_id = a.stage_id
           WHERE t.task_id = ? AND a.status = 'OPEN' AND a.stage_id = ?
             AND NOT EXISTS (SELECT 1 FROM attempts newer WHERE newer.task_id = a.task_id
                             AND newer.stage_id = a.stage_id AND newer.number > a.number)
             AND (SELECT count(*) FROM attempts
                  WHERE task_id = t.task_id AND status = 'OPEN') = 1""",
        (fence.task_id, ids["stage_id"]),
    ).fetchone()
    if row is None:
        raise HandoffConflict("one open prepared attempt is required")
    (project, state, current, updated, config_json, chat, workspace, spec_json,
     attempt_id, number, binding_json, started, ended) = row
    if (current != version or attempt_id != ids["attempt_id"] or ended is not None
            or not _integer(started) or not _integer(updated) or max(started, updated) > now
            or not _integer(number, 1)):
        raise HandoffConflict("stale task version or invalid attempt")
    if state not in (State.RUNNING, State.NEEDS_INPUT, State.RECOVERING):
        raise HandoffDenied("task is not eligible for handoff or reconciliation")
    opened = next((e for e in reversed(events) if e.kind == "ATTEMPT_OPENED"), None)
    if opened is None or opened.payload["attempt_id"] != attempt_id:
        raise HandoffConflict("attempt is not the current journal opening")
    if (not _matches(r"[a-z0-9][a-z0-9-]{0,47}", project)
            or not _text(chat) or not _text(workspace)):
        raise HandoffConflict("invalid task resource binding")

    config = validate_config(_stored(config_json))
    limits = effective_limits(config["profile"], config["limits"])
    stage, binding = _stored(spec_json), _stored(binding_json)
    _validate_stage(stage, ids["stage_id"])
    if binding.get("route", "direct") != "direct":
        raise HandoffDenied("preparation is not bound to the direct route")
    if number > min(stage["max_attempts"], limits["attempts_per_stage"]):
        raise HandoffDenied("attempt budget exceeded")

    expected = {
        "task_id": fence.task_id, "stage_id": ids["stage_id"], "attempt_id": attempt_id,
        "chat_key": chat, "workspace_key": workspace, "stage_digest": digest(stage),
        "policy_digest": digest(policy),
    }
    if any(binding.get(k) != v for k, v in expected.items()):
        raise HandoffConflict("preparation binding does not match the current stage or resources")
    if (not _matches(r"[0-9a-f]{64}", binding.get("plan_digest"))
            or not _matches(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", binding.get("source_commit"))
            or not binding["source_commit"].strip("0")):
        raise HandoffError("invalid plan digest or source commit")
    _verify(stage, binding, proofs)
    if len(stage["dependencies"]) >= limits["stages"]:
        raise HandoffDenied("dependencies exceed the stage limit")
    for dep in stage["dependencies"]:
        latest = db.execute(
            "SELECT status, started_ms, ended_ms FROM attempts "
            "WHERE task_id = ? AND stage_id = ? ORDER BY number DESC LIMIT 1",
            (fence.task_id, dep),
        ).fetchone()
        if (latest is None or latest[0] != "SUCCEEDED" or not _integer(latest[1])
                or not _integer(latest[2]) or not latest[1] <= latest[2] <= started):
            raise HandoffDenied("dependency is missing, unfinished or not successful")
    packet = {
        **ids, "route": config["route"], "project": project,
        "mode": config["mode"], "profile": config["profile"], "limits": limits,
        "attempt_number": number,
        "stage": stage, "access": _access(stage, policy, config["mode"]),
        "plan_digest": binding["plan_digest"], "source_commit": binding["source_commit"],
        "binding_digest": proofs["binding_digest"], "policy_digest": binding["policy_digest"],
    }
    packet["input_digest"] = digest(packet)
    if len(canonical_json(packet).encode("utf-8")) > limits["transfer_bytes"]:
        raise HandoffDenied("stage packet exceeds the transfer budget")
    return packet, events, state


def _ledger(db: sqlite3.Connection, identity: dict, events: list, now: int) -> str:
    """Cross-check the request and its closed, non-sensitive event sequence."""
    request_id, attempt_id = identity["request_id"], identity["attempt_id"]
    row = lookup(db, request_id)
    related = [
        e for e in events if e.kind in (_INTENT, _ACK, _HOLD)
        and (e.payload.get("request_id") == request_id
             or e.payload.get("attempt_id") == attempt_id)
    ]
    if row is None:
        if related or db.execute(
            "SELECT 1 FROM requests WHERE attempt_id = ? AND action = ?",
            (attempt_id, _ACTION),
        ).fetchone():
            raise HandoffConflict("existing handoff requires its original request")
        return "NEW"

    if (row["action"] != _ACTION or row["attempt_id"] != attempt_id
            or row["input_digest"] != identity["input_digest"]
            or not _integer(row["created_ms"]) or not _integer(row["updated_ms"])
            or not row["created_ms"] <= row["updated_ms"] <= now):
        raise HandoffConflict("request does not match the reserved handoff")
    if (not related or related[0].kind != _INTENT or related[0].payload != identity
            or related[0].at_ms != row["created_ms"]):
        raise HandoffConflict("missing or inconsistent handoff intent")
    remaining = related[1:]
    earliest_ack = row["created_ms"]
    if remaining and remaining[0].kind == _HOLD:
        hold = remaining.pop(0)
        earliest_ack = hold.at_ms
        if hold.payload != identity or not row["created_ms"] <= hold.at_ms <= now:
            raise HandoffConflict("inconsistent unresolved handoff")
    if row["status"] == "INTENT":
        if remaining or row["result_digest"] is not None or row["created_ms"] != row["updated_ms"]:
            raise HandoffConflict("inconsistent open handoff")
        return "NEEDS_INPUT" if len(related) > 1 else "INTENT"
    if row["status"] == "ACKNOWLEDGED" and len(remaining) == 1 and remaining[0].kind == _ACK:
        receipt = remaining[0]
        status = receipt.payload.get("status")
        if (status in ("ACCEPTED", "REFUSED")
                and earliest_ack <= receipt.at_ms == row["updated_ms"]
                and receipt.payload == identity | {"status": status}
                and digest(receipt.payload) == row["result_digest"]):
            return status
    raise HandoffConflict("invalid handoff receipt")


def _observe(port: Callable, data: dict, identity: dict) -> str | None:
    try:
        # Never pass a mutable reference to our proof, ledger or request snapshot.
        receipt = _snapshot(port(_snapshot(data)))
        status = receipt.get("status")
        if status in ("ACCEPTED", "REFUSED") and receipt == identity | {"status": status}:
            return status
    except Exception:
        # Do not echo port errors or treat them as evidence of non-delivery.
        pass
    return None


def _result(identity: dict, status: str) -> dict:
    receipt = identity | {"status": status}
    return receipt | {"receipt_digest": None if status == "NEEDS_INPUT" else digest(receipt)}


def handoff_reference(receipt: Mapping) -> dict:
    """Project a trusted accepted A033/A042 receipt onto A034/A041's five fields.

    Verify the A033 checksum, not a signature. A042 destination evidence and
    A041 correlation remain separate prerequisites; this is not a result.
    """
    row = _snapshot(receipt)
    fields = {*_IDS, "status", "receipt_digest"}
    if row.keys() not in (fields, fields | {"sent_message_id"}):
        raise HandoffError("invalid handoff receipt fields")
    if row["status"] != "ACCEPTED":
        raise HandoffDenied("no confirmed acceptance")
    identity = {key: row[key] for key in _IDS}
    if (not all(_matches(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", identity[key])
                for key in _IDS[:-1]) or not _matches(r"[0-9a-f]{64}", row["input_digest"])):
        raise HandoffError("invalid handoff reference")
    if "sent_message_id" in row and (
        not _matches(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", row["sent_message_id"])
        or row["sent_message_id"] == row["request_id"]
    ):
        raise HandoffConflict("invalid direct message reference")
    if row["receipt_digest"] != digest(identity | {"status": "ACCEPTED"}):
        raise HandoffConflict("inconsistent handoff receipt")
    return identity


def _handoff(
    db: sqlite3.Connection, fence: Fence, version: int, ids: dict, policy: dict,
    proofs: dict, now: int, submit: Callable, reconcile: Callable,
) -> dict:
    def checked_status(identity: dict) -> str:
        # Recheck the fence, binding and journal even after database triggers.
        current, events, _ = _packet(db, fence, version, ids, policy, proofs, now)
        if current["input_digest"] != identity["input_digest"]:
            raise HandoffConflict("inputs changed during handoff")
        return _ledger(db, identity, events, now)

    with transaction(db):
        packet, events, state = _packet(db, fence, version, ids, policy, proofs, now)
        identity = {k: packet[k] for k in _IDS}
        prior = _ledger(db, identity, events, now)
        if prior in ("ACCEPTED", "REFUSED"):
            return _result(identity, prior)
        if prior == "NEW":
            if state != State.RUNNING:
                raise HandoffDenied("recovery cannot authorize a fresh handoff")
            # A new attempt ID cannot clear an older ambiguous submission.
            if db.execute(
                """SELECT 1 FROM requests r JOIN attempts a ON a.attempt_id = r.attempt_id
                   WHERE a.task_id = ? AND r.action = ?
                     AND (r.status != 'ACKNOWLEDGED' OR r.result_digest IS NULL) LIMIT 1""",
                (fence.task_id, _ACTION),
            ).fetchone() is not None:
                raise HandoffConflict("reconcile the earlier stage handoff first")
            # A016.reserve allocates a random ID. Use the same A012 constraints
            # with a coordinator-supplied stable ID under A014 BEGIN IMMEDIATE.
            db.execute(
                """INSERT INTO requests
                   (request_id, attempt_id, action, input_digest, status, result_digest,
                    created_ms, updated_ms) VALUES (?, ?, ?, ?, 'INTENT', NULL, ?, ?)""",
                (ids["request_id"], ids["attempt_id"], _ACTION,
                 identity["input_digest"], now, now),
            ).fetchall()
            append_event(db, fence.task_id, _INTENT, identity, now)
            if checked_status(identity) != "INTENT":
                raise HandoffConflict("intent was not recorded")

    # The only permission to submit is local to the successful first commit.
    outcome = _observe(submit, packet, identity) if prior == "NEW" else None
    if outcome is None:
        outcome = _observe(reconcile, identity, identity)

    with transaction(db):
        recorded = checked_status(identity)
        if recorded in ("ACCEPTED", "REFUSED"):
            if outcome is not None and outcome != recorded:
                raise HandoffConflict("conflicting handoff receipts")
            return _result(identity, recorded)
        if recorded == "NEW":
            raise HandoffConflict("handoff intent disappeared")
        if outcome is None:
            if recorded == "INTENT":
                append_event(db, fence.task_id, _HOLD, identity, now)
            outcome = "NEEDS_INPUT"
        else:
            receipt = identity | {"status": outcome}
            acknowledge(db, ids["request_id"], identity["input_digest"], digest(receipt), now)
            append_event(db, fence.task_id, _ACK, receipt, now)
        if checked_status(identity) != outcome:
            raise HandoffConflict("handoff outcome was not recorded")
    return _result(identity, outcome)


def handoff_stage(
    db: sqlite3.Connection, fence: Fence, *, expected_version: int, stage_id: str,
    attempt_id: str, request_id: str, policy: Mapping, proofs: Mapping, now_ms: int,
    submit: Callable[[dict], object], reconcile: Callable[[dict], object],
) -> dict:
    """Offer one A025-shaped stage to an offline test port, at most once.

    Supply an idle A012 connection, A017 fence and trusted coordinator facts.
    The OPEN attempt's A015 binding must contain task_id, stage_id, attempt_id,
    chat_key, workspace_key, source_commit and plan_digest plus A009 digests
    stage_digest (stored spec) and policy_digest (A018 policy with path lists).
    Proofs: binding_digest of that full stored binding, bool approval_required,
    approved_plan_digest (None only when approval is not needed), cancelled=False
    and true dependencies_verified, workspace_verified, scope_verified and
    budget_available. Never derive these from executor text. Keep the owner
    and budget valid through each operation; now_ms is a supplied snapshot.
    The latest attempts of dependencies must have succeeded before this one.
    For each allowed path only named operations in access are granted;
    an empty access map grants nothing. Text never expands these permissions.

    submit(packet) receives a detached, direct-only request; its input_digest
    covers every other packet field. reconcile(identity) is read-only. Each
    port may return exactly task_id, stage_id, attempt_id, request_id,
    input_digest and status (ACCEPTED or REFUSED). An unknown outcome requires
    reconciliation, never resubmission. Return these fields plus receipt_digest
    (None for NEEDS_INPUT). The coordinator must pause on NEEDS_INPUT, and must
    not treat an accepted handoff as stage success. Use the same request_id
    and inputs for recovery. No caller-owned transaction is committed.

    Raises HandoffError for malformed data, HandoffDenied for missing grants,
    HandoffConflict for stale or inconsistent state, HandoffStorageError for
    ledger failures. An exception after intent commit is not a retry grant.
    """
    if not isinstance(db, sqlite3.Connection) or type(fence) is not Fence:
        raise HandoffError("expected an SQLite connection and a Fence")
    if not _integer(now_ms) or not _integer(expected_version) or not _integer(fence.generation, 1):
        raise HandoffError("invalid version, timestamp or generation")
    ids = {
        "task_id": fence.task_id, "stage_id": stage_id,
        "attempt_id": attempt_id, "request_id": request_id,
    }
    if not all(_matches(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", v) for v in ids.values()):
        raise HandoffError("invalid handoff identifier")
    if not callable(submit) or not callable(reconcile) or submit is reconcile:
        raise HandoffError("two distinct callable offline ports are required")
    try:
        return _handoff(
            db, fence, expected_version, ids, _snapshot(policy), _snapshot(proofs),
            now_ms, submit, reconcile,
        )
    except HandoffError:
        raise
    except PolicyError:
        raise HandoffDenied("policy or route does not permit handoff") from None
    except (ConflictError, sqlite3.IntegrityError):
        raise HandoffConflict("handoff conflicts with the current owner or ledger") from None
    except sqlite3.Error:
        raise HandoffStorageError("cannot read or persist handoff state") from None
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise HandoffError("invalid stored handoff data") from None
