"""Pure plan-approval gate for the planner and executor (A029).

The coordinator supplies the current validated plan, trusted policy and all
authenticated decisions for this task and plan revision. Never take policy,
approver identity or decision records from a task description or agent output.
Persist the revision and first decision under the coordinator's transaction;
recompute this gate against the current inputs before preparing or resuming.
This module neither authenticates callers nor issues an execution permit.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import json
import re

from autopilot.contracts import (
    ConflictError, ContractError, PolicyError, State, canonical_json, digest,
)
from autopilot.plan_format import PlanError, validate_plan


__all__ = (
    "ApprovalError", "ApprovalConflict", "ApprovalDenied", "ApprovalStatus",
    "PlanApproval", "evaluate_plan_approval",
)


class ApprovalError(ContractError):
    """Invalid or incomplete approval inputs."""


class ApprovalConflict(ApprovalError, ConflictError):
    """A stale, unsolicited or conflicting decision cannot be applied."""


class ApprovalDenied(ApprovalError, PolicyError):
    """Approval is pending, was refused, or came from the wrong principal."""


class ApprovalStatus(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class PlanApproval:
    """Detached gate result, not a credential. Only the evaluator consumes receipts."""

    task_id: str
    plan_digest: str
    binding_digest: str
    status: ApprovalStatus
    decision_id: str | None

    @property
    def target(self) -> State:
        """Desired state, not an instruction to re-enter an existing state."""
        if self.status is ApprovalStatus.REJECTED:
            return State.CANCELLED
        if self.status is ApprovalStatus.APPROVED or self.status is ApprovalStatus.NOT_REQUIRED:
            return State.PREPARING
        return State.APPROVAL_REQUIRED

    def facts(self) -> dict[str, bool]:
        """Fresh A010/A011 facts. A waiver is never recorded as user consent."""
        return {
            "approval_required": self.status is not ApprovalStatus.NOT_REQUIRED,
            "approved": self.status is ApprovalStatus.APPROVED,
        }

    def require_preparation(self) -> None:
        """Raise ApprovalDenied if the plan gate blocks preparation."""
        if self.target is State.CANCELLED:
            raise ApprovalDenied("Plan approval was rejected")
        if self.target is not State.PREPARING:
            raise ApprovalDenied("Explicit plan approval is required")


def _identifier(value: object, field: str) -> str:
    if (type(value) is not str or not value or value != value.strip()
            or not value.isprintable()):
        raise ApprovalError(f"Invalid {field}")
    return value


def _flag(value: object) -> bool:
    if type(value) is not bool:
        raise ApprovalError("An explicit boolean approval requirement is required")
    return value


def _sha(value: object, *, commit: bool = False) -> str:
    sizes = (40, 64) if commit else (64,)
    if (type(value) is not str or len(value) not in sizes
            or not re.fullmatch("[0-9a-f]+", value) or (commit and not value.strip("0"))):
        raise ApprovalError("Expected a full lowercase commit or SHA-256 digest")
    return value


def _snapshot(value: object):
    # Check all mapping views using A009 and detach before interpreting the
    # flags. The hashed plan and the inspected plan must be the same object.
    try:
        return json.loads(canonical_json(value))
    except Exception:
        raise ApprovalError("Expected consistent canonical JSON data") from None


def _requires_approval(plan: dict, context: dict) -> bool:
    if type(plan) is not dict:
        raise ApprovalError("Expected a plan object")
    for field in ("task_id", "source_commit", "revision", "policy_digest"):
        if field in plan and (
            type(plan[field]) is not type(context[field]) or plan[field] != context[field]
        ):
            raise ApprovalConflict("Plan metadata does not match the current context")

    stages = plan.get("stages")
    if type(stages) is not list or not stages:
        raise ApprovalError("Expected at least one plan stage")
    required = _flag(plan.get("approval_required", False))
    seen = set()
    for stage in stages:
        if type(stage) is not dict:
            raise ApprovalError("Expected a stage object")
        name = _identifier(stage.get("stage_id", stage.get("id")), "stage ID")
        if "id" in stage and stage["id"] != name:
            raise ApprovalError("Conflicting stage identifiers")
        if name in seen:
            raise ApprovalError("Duplicate stage ID")
        seen.add(name)
        # Do not short-circuit: malformed later stages must still fail.
        required |= _flag(stage.get("approval_required"))
    return required or context["policy_requires_approval"]


def _resolve(
    records: list, task_id: str, approver_id: str, binding: str, required: bool,
) -> tuple[ApprovalStatus, str | None]:
    fields = {"task_id", "decision_id", "kind", "binding_digest", "approver_id", "outcome"}
    if type(records) is not list:
        raise ApprovalError("Expected a sequence of plan decisions")
    if not required:
        if records:
            raise ApprovalConflict("Unexpected decision for a plan without an approval gate")
        return ApprovalStatus.NOT_REQUIRED, None

    first = None
    for row in records:
        if type(row) is not dict or row.keys() != fields:
            raise ApprovalError("Expected a complete plan decision")
        _identifier(row["task_id"], "decision task ID")
        _identifier(row["decision_id"], "decision ID")
        _identifier(row["approver_id"], "approver ID")
        _sha(row["binding_digest"])
        if row["kind"] != "PLAN_APPROVAL" or row["outcome"] not in ("APPROVED", "REJECTED"):
            raise ApprovalError("Invalid plan decision kind or outcome")
        if row["task_id"] != task_id or row["binding_digest"] != binding:
            raise ApprovalConflict("Decision does not match the current plan")
        if row["approver_id"] != approver_id:
            raise ApprovalDenied("Plan decision is not from the designated approver")
        if first is not None and row != first:
            raise ApprovalConflict("Multiple distinct decisions for one approval request")
        first = row

    if first is None:
        return ApprovalStatus.PENDING, None
    return ApprovalStatus(first["outcome"]), first["decision_id"]


def evaluate_plan_approval(
    task_id: str,
    plan: Mapping,
    *,
    revision: int,
    source_commit: str,
    policy_digest: str,
    policy_requires_approval: bool,
    approver_id: str,
    decisions: Sequence[Mapping] = (),
) -> PlanApproval:
    """Bind the whole plan and reduce its authenticated receipts without I/O.

    Use a positive, never-reused plan revision, a full lowercase Git SHA and
    the current policy's lowercase SHA-256. The JSON plan contains nonempty
    stages with a unique id (or stage_id) and a boolean approval_required.
    The optional top-level approval_required and any stage can add a gate;
    neither can waive the coordinator's policy. A versioned plan must pass
    A025. For unversioned approval projections, structural and dependency
    checks remain the planner's responsibility. Check all grants separately.

    With no decision, return PENDING or NOT_REQUIRED. Present the returned
    binding_digest alongside the reviewed plan. A trusted adapter supplies
    a list or tuple of records with exactly these fields: task_id, decision_id,
    kind="PLAN_APPROVAL", binding_digest, approver_id, outcome="APPROVED" or
    "REJECTED". The approver must come from the authenticated channel. Exact
    replays collapse to the same result, never to another action. Rejection
    targets CANCELLED; changes require a fresh request, not a changed receipt.

    Raise ApprovalError on malformed data, ApprovalConflict on stale or
    competing decisions, and ApprovalDenied for an unauthorized principal.
    """
    if type(revision) is not int or not 1 <= revision < 2**63:
        raise ApprovalError("Expected a positive SQLite plan revision")
    context = {
        "kind": "PLAN_APPROVAL/v1",
        "task_id": _identifier(task_id, "task ID"),
        "revision": revision,
        "source_commit": _sha(source_commit, commit=True),
        "policy_digest": _sha(policy_digest),
        "policy_requires_approval": _flag(policy_requires_approval),
        "approver_id": _identifier(approver_id, "approver ID"),
    }
    snapshot = _snapshot(plan)
    required = _requires_approval(snapshot, context)
    # Legacy approval projections need not be complete plans. A versioned
    # document, however, must match the exact A025 data the executor binds.
    if "version" in snapshot:
        try:
            snapshot = validate_plan(snapshot)
        except PlanError:
            raise ApprovalError("Invalid versioned approval plan") from None
    try:
        plan_digest = digest(snapshot)
        binding = digest({**context, "plan_digest": plan_digest})
    except ContractError:
        raise ApprovalError("Cannot bind plan approval inputs") from None
    status, decision_id = _resolve(
        _snapshot(decisions), task_id, approver_id, binding, required,
    )
    return PlanApproval(task_id, plan_digest, binding, status, decision_id)
