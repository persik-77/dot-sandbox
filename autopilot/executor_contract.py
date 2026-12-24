"""Pure contract between the scheduler and the direct executor (A031).

The coordinator supplies a trusted stage projection, preparation context, A018
access policy and A019 configuration. Reserve ACTION against A009.digest of
execution_input() in A016, journal and commit before building a request. Pass
only the returned request to the adapter; never log its body. The caller owns
fencing, approval provenance, remaining budgets and A027 filesystem checks.
This module does not send anything, verify a candidate or complete a task.

ExecutorError denotes invalid data; ExecutorRefused a policy stop;
ExecutorConflict a stale or repeated request; ExecutorUncertain requires
reconciliation by request ID, then NEEDS_INPUT if evidence is unavailable.
"""

from collections.abc import Mapping
import json
import re
from typing import Protocol

from autopilot.contracts import (
    ConflictError, ContractError, PolicyError, State, canonical_json, digest,
)
from autopilot.state_guards import validate_context
from autopilot.access_rules import _snapshot_policy, authorize
from autopilot.direct_config import effective_limits, validate_config
from autopilot.plan_format import PlanError, validate_stage

__all__ = (
    "ACTION", "Executor", "ExecutorError", "ExecutorConflict", "ExecutorRefused",
    "ExecutorUncertain", "canonical_policy", "stage_scope", "execution_input", "build_request",
    "request_reference", "validate_result",
)

ACTION = "execute"
_GRANTS = (("read", "readable"), ("edit", "editable"), ("create", "creatable"))
_STAGE = frozenset({
    "stage_id", "goal", "dependencies", "allowed_paths", "expected_outputs",
    "required_checks", "completion_criteria", "max_attempts", "approval_required",
})
_CONTEXT = frozenset({
    "task_id", "stage_id", "attempt_id", "number", "workspace_id",
    "source_commit", "plan_digest",
})
_INTENT = frozenset({
    "request_id", "attempt_id", "action", "input_digest", "status",
    "result_digest", "created_ms", "updated_ms",
})
_RECEIPT = frozenset({
    "request_id", "attempt_id", "input_digest", "status", "candidate_digest",
})


class ExecutorError(ContractError):
    """The executor contract is malformed or incomplete."""


class ExecutorRefused(ExecutorError, PolicyError):
    """Execution is disallowed by policy, approval, cancellation or budget."""


class ExecutorConflict(ExecutorError, ConflictError):
    """Identity, input or reservation freshness does not match."""


class ExecutorUncertain(ExecutorError):
    """Delivery is unresolved. Do not acknowledge, retry or infer success."""


class Executor(Protocol):
    """Direct adapter. Neither method may infer permissions from task text."""

    def execute(self, request: Mapping) -> Mapping | None:
        """Submit once; return a receipt for validate_result, or None if unknown."""
        ...

    def lookup(self, request_id: str) -> Mapping | None:
        """Reconcile a prior send by ID without starting any new execution."""
        ...


def _snapshot(raw: Mapping, label: str, keys: frozenset[str] | None = None) -> dict:
    try:
        data = json.loads(canonical_json(raw))
    except Exception:
        # Do not expose mapping hooks, task text or internal paths in errors.
        raise ExecutorError(f"unreadable {label}") from None
    if type(data) is not dict or (keys is not None and data.keys() != keys):
        raise ExecutorError(f"invalid {label} fields")
    return data


def _text(value: object, label: str) -> None:
    if type(value) is not str or not value.strip() or "\0" in value:
        raise ExecutorError(f"invalid {label}")


def _sha(value: object, label: str, *, commit: bool = False) -> None:
    pattern = r"(?:[a-f0-9]{40}|[a-f0-9]{64})" if commit else r"[a-f0-9]{64}"
    if (type(value) is not str or not re.fullmatch(pattern, value)
            or (commit and not value.strip("0"))):
        raise ExecutorError(f"invalid {label}")


def _flag(value: object, label: str) -> None:
    if type(value) is not bool:
        raise ExecutorError(f"{label} must be a boolean")


def _list(values: object, label: str, *, empty: bool = False) -> None:
    if type(values) is not list or (not values and not empty):
        raise ExecutorError(f"invalid {label} list")
    for value in values:
        _text(value, label)
    if len(set(values)) != len(values):
        raise ExecutorError(f"duplicate {label}")


def canonical_policy(policy: Mapping) -> dict:
    """Return one A018 snapshot with A032's deterministic path ordering.

    Use this same value before pinning A031/A033 policy_digest and creating
    a workspace. Never normalize a previously reserved input during replay.
    """
    try:
        rules = _snapshot_policy(policy)
        for key in ("readable", "editable", "creatable", "protected"):
            values = rules[key]
            if len(values) != len(set(values)):
                raise PolicyError("duplicate policy entry")
            rules[key] = sorted(values)
        return rules
    except PolicyError:
        raise ExecutorRefused("invalid access policy") from None


def stage_scope(paths: list | tuple, policy: Mapping, *, mode: str) -> dict[str, list[str]]:
    """Project A025 names onto exact A018 operations for A031/A033/A036.

    An empty list grants nothing. Never infer read access from edit, ignore
    a denied operation, or pass through a grant for an unlisted name.
    """
    if type(paths) is not list and type(paths) is not tuple:
        raise ExecutorError("invalid stage path list")
    names = list(paths)
    _list(names, "path", empty=True)
    if any(set("*?[]").intersection(name) for name in names):
        raise ExecutorRefused("stage paths must be literal names")
    try:
        rules = canonical_policy(policy)
        if type(mode) is not str or rules["mode"] != mode:
            raise PolicyError("inconsistent access mode")
        if mode == "Research" and rules.get("readonly_verified") is not True:
            raise PolicyError("missing read-only proof")
        groups = ("readable", "editable", "creatable", "protected")
        granted = {key: frozenset(rules[key]) for key in groups}
        scope = {op: [] for op, _ in _GRANTS}
        for name in sorted(names):
            # A018 grants are exact, not prefixes. Keep protection and mode
            # in every decision, including for names with multiple operations.
            exact = rules | {k: (name,) if name in v else () for k, v in granted.items()}
            if not any(exact[field] for _, field in _GRANTS):
                raise PolicyError("ungranted stage path")
            for op, field in _GRANTS:
                if exact[field]:
                    authorize(op, name, exact)
                    scope[op].append(name)
        return scope
    except PolicyError:
        raise ExecutorRefused("stage access denied") from None


def _scope(paths: object, policy: dict) -> dict:
    operations = ("read", "edit", "create")
    if type(paths) is not dict or not paths.keys() <= set(operations):
        raise ExecutorError("invalid stage operations")
    scope = {}
    for operation in operations:
        values = paths.get(operation, [])
        _list(values, "path", empty=True)
        for path in values:
            if set("*?[]").intersection(path):
                raise ExecutorRefused("stage paths must be literal names")
            authorize(operation, path, policy)
        scope[operation] = sorted(values)
    if not any(scope.values()):
        raise ExecutorError("empty stage scope")
    return scope


def execution_input(stage: Mapping, context: Mapping, policy: Mapping, config: Mapping) -> dict:
    """Return a detached, normalized input for A016.reserve(..., ACTION, digest(input), ...).

    Accept an exact A025 stage (expected_results, allowed_paths list) or the
    original executor projection (expected_outputs, explicit operation map).
    A036's derived grants, if supplied with A025, must match A018 exactly.
    Never expand an explicit operation map. The outbound representation stays
    the original one; a direct execution requires a nonempty scope.
    context: task_id, stage_id, attempt_id, number (one-based),
    workspace_id, source_commit and plan_digest. Only stage grants are forwarded.
    The scheduler must already have checked dependencies and selected this stage.
    Raises ExecutorError on invalid input, ExecutorConflict on mismatched stages,
    or ExecutorRefused on denied access, route, mode or exhausted attempt limit.
    """
    step = _snapshot(stage, "stage")
    planned = step.keys() != _STAGE
    if planned:
        has_grants = "grants" in step
        grants = step.pop("grants", None)
        try:
            step = validate_stage(step)
        except PlanError:
            raise ExecutorError("invalid plan stage") from None
        step["expected_outputs"] = step.pop("expected_results")
    prepared = _snapshot(context, "context", _CONTEXT)
    rules = _snapshot(policy, "policy")
    for key in ("task_id", "stage_id", "attempt_id", "workspace_id"):
        _text(prepared[key], key)
    _sha(prepared["plan_digest"], "plan digest")
    _sha(prepared["source_commit"], "source commit", commit=True)
    _text(step["stage_id"], "stage_id")
    if step["stage_id"] != prepared["stage_id"]:
        raise ExecutorConflict("stage does not match preparation")
    _text(step["goal"], "goal")
    _flag(step["approval_required"], "approval_required")
    for name in ("dependencies", "expected_outputs", "required_checks", "completion_criteria"):
        _list(step[name], name, empty=name == "dependencies")
    if step["stage_id"] in step["dependencies"]:
        raise ExecutorError("stage cannot depend on itself")
    for value in (prepared["number"], step["max_attempts"]):
        if type(value) is not int or not 1 <= value < 2**63:
            raise ExecutorError("invalid attempt number or limit")

    try:
        settings = validate_config(config)
        limits = effective_limits(settings["profile"], settings["limits"])
        if settings["mode"] != rules.get("mode"):
            raise PolicyError("inconsistent access mode")
        if planned:
            scope = stage_scope(step["allowed_paths"], rules, mode=settings["mode"])
            if has_grants and grants != {key: scope[op] for op, key in _GRANTS}:
                raise ExecutorRefused("stage grants differ from access policy")
            if not any(scope.values()):
                raise ExecutorError("empty stage scope")
        else:
            scope = _scope(step["allowed_paths"], rules)
    except ExecutorError:
        raise
    except PolicyError:
        raise ExecutorRefused("route, limits or stage access denied") from None
    except ContractError:
        raise ExecutorError("invalid executor configuration") from None

    if prepared["number"] > min(step["max_attempts"], limits["attempts_per_stage"]):
        raise ExecutorRefused("attempt limit exhausted")
    settings["limits"] = limits
    step["allowed_paths"] = scope
    # Separate snapshots may each fit A009 but exceed its budget when combined.
    return _snapshot({
        "context": prepared, "stage": step, "config": settings,
        "policy_digest": digest(rules),
    }, "execution input")


def _intent(reservation: Mapping) -> dict:
    row = _snapshot(reservation, "reservation", _INTENT)
    _text(row["request_id"], "request_id")
    _text(row["attempt_id"], "attempt_id")
    _sha(row["input_digest"], "input digest")
    created, updated = row["created_ms"], row["updated_ms"]
    if type(created) is not int or type(updated) is not int or not 0 <= created <= updated < 2**63:
        raise ExecutorError("invalid reservation timestamps")
    if row["action"] != ACTION or row["status"] != "INTENT" or row["result_digest"] is not None:
        raise ExecutorConflict("expected an unacknowledged execution intent")
    return row


def build_request(
    stage: Mapping, context: Mapping, policy: Mapping, config: Mapping, *,
    reservation: Mapping, grant: tuple[str, bool], approved: bool, cancelled: bool,
) -> dict:
    """Bind the input to a newly committed A016 reservation, without sending.

    Pass the trusted lookup row and corresponding (request_id, fresh) returned
    by reserve, not agent-provided flags. A recovered INTENT is not a grant.
    Consume a fresh grant once: this pure function cannot persist its use.
    Raises ExecutorError on malformed proofs, ExecutorConflict on replay/drift
    and ExecutorRefused if cancelled, unapproved or outside policy.
    """
    row = _intent(reservation)
    if type(grant) is not tuple or len(grant) != 2 or type(grant[0]) is not str:
        raise ExecutorError("invalid reservation grant")
    _flag(grant[1], "fresh")
    if grant[0] != row["request_id"] or not grant[1]:
        raise ExecutorConflict("missing fresh grant; reconcile by request ID")
    _flag(approved, "approved")
    _flag(cancelled, "cancelled")
    if cancelled:
        raise ExecutorRefused("execution cancelled")
    body = execution_input(stage, context, policy, config)
    if row["attempt_id"] != body["context"]["attempt_id"] or row["input_digest"] != digest(body):
        raise ExecutorConflict("reservation does not match execution input")
    try:
        validate_context(State.RUNNING, {
            "approval_required": body["stage"]["approval_required"], "approved": approved,
        })
    except PolicyError:
        raise ExecutorRefused("execution requires approval") from None
    return {"request_id": row["request_id"], "input_digest": row["input_digest"], "input": body}


def request_reference(request: Mapping) -> dict:
    """Extract the five A034/A041 fields from a trusted build_request result.

    Check the original input digest before dropping the body. This projection
    neither authenticates the request nor converts a submission into a result.
    """
    row = _snapshot(request, "request", frozenset({"request_id", "input_digest", "input"}))
    fields = frozenset({"context", "stage", "config", "policy_digest"})
    body = _snapshot(row["input"], "input", fields)
    context = _snapshot(body["context"], "context", _CONTEXT)
    _sha(row["input_digest"], "input digest")
    stage = _snapshot(body["stage"], "stage", _STAGE)
    if row["input_digest"] != digest(body) or stage["stage_id"] != context["stage_id"]:
        raise ExecutorConflict("request binding mismatch")
    ref = {key: context[key] for key in ("task_id", "stage_id", "attempt_id")}
    ref["request_id"] = row["request_id"]
    if any(type(v) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", v)
           for v in ref.values()):
        raise ExecutorError("invalid result reference")
    return ref | {"input_digest": row["input_digest"]}


def validate_result(reservation: Mapping, result: Mapping | None, *, cancelled: bool) -> dict:
    """Validate a reply against trusted A016.lookup data; return a detached receipt.

    Require request_id, attempt_id, input_digest, status and candidate_digest.
    SUBMITTED identifies a candidate for independent verification, never success.
    REFUSED, FAILED and CANCELLED require a null candidate. Acknowledge only a
    returned receipt, using A009.digest(receipt). None/UNKNOWN raises
    ExecutorUncertain; malformed replies raise ExecutorError, stale or duplicate
    replies ExecutorConflict, and a late non-cancellation ExecutorRefused.
    """
    _flag(cancelled, "cancelled")
    row = _intent(reservation)
    if result is None:
        raise ExecutorUncertain("no receipt; reconcile before continuing")
    receipt = _snapshot(result, "receipt", _RECEIPT)
    for name in ("request_id", "attempt_id", "input_digest"):
        if receipt[name] != row[name]:
            raise ExecutorConflict("receipt does not match execution intent")
    status = receipt["status"]
    if status == "UNKNOWN":
        raise ExecutorUncertain("unresolved execution; reconcile before continuing")
    if status == "SUBMITTED":
        _sha(receipt["candidate_digest"], "candidate digest")
    elif status not in ("REFUSED", "FAILED", "CANCELLED") or receipt["candidate_digest"] is not None:
        raise ExecutorError("invalid status or unexpected candidate")
    if cancelled and status != "CANCELLED":
        raise ExecutorRefused("cannot accept a result after cancellation")
    return receipt
