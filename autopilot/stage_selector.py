"""Choose one preparation at most, from a complete, trusted task snapshot.

The planner supplies stages in its chosen topological order (for instance,
the order from A028). A030 neither reorders ties nor consults an external
clock, database, model or executor. A decision is not a dispatch or a lease:
the coordinator must recheck the same task/version under its fence, apply
budget and transition guards and persist the attempt and intent before I/O.
"""

from dataclasses import dataclass
from enum import StrEnum

from autopilot.contracts import CheckStatus, ContractError, State


__all__ = (
    "ScheduleError", "PlanError", "SnapshotError", "Stage", "Attempt",
    "Action", "Decision", "next_stage",
)


class ScheduleError(ContractError):
    """Malformed inputs prevent a reliable scheduling decision."""


class PlanError(ScheduleError):
    """The stage projection is invalid or not in dependency-first order."""


class SnapshotError(ScheduleError):
    """Progress, verification evidence or control facts are inconsistent."""


@dataclass(frozen=True, slots=True)
class Stage:
    """Scheduling projection with effective policy and attempt limit applied."""

    stage_id: str
    dependencies: tuple[str, ...]
    required_checks: tuple[str, ...]
    max_attempts: int
    approval_required: bool


@dataclass(frozen=True, slots=True)
class Attempt:
    """Latest durable A015 attempt plus independent verification evidence.

    The caller must bind results to this task, plan, stage, attempt and
    candidate before asserting binding_current. SUCCEEDED alone is not proof.
    """

    stage_id: str
    attempt_id: str
    number: int
    status: str
    binding_current: bool = False
    results: tuple[tuple[str, CheckStatus], ...] = ()


class Action(StrEnum):
    START = "START"
    RETRY = "RETRY"
    WAIT = "WAIT"
    STOP = "STOP"
    ALL_VERIFIED = "ALL_VERIFIED"


@dataclass(frozen=True, slots=True)
class Decision:
    """Only START/RETRY propose a number. ALL_VERIFIED is not task completion."""

    action: Action
    reason: str
    stage_id: str | None = None
    number: int | None = None


def _identifier(value: object) -> bool:
    return (type(value) is str and bool(value) and value.isprintable()
            and value == value.strip())


def _ids(values: tuple[str, ...]) -> bool:
    return (type(values) is tuple and all(_identifier(v) for v in values)
            and len(set(values)) == len(values))


def _validate_plan(plan: tuple[Stage, ...]) -> set[str]:
    if not plan:
        raise PlanError("a sequential plan needs at least one stage")
    seen: set[str] = set()
    for stage in plan:
        if type(stage) is not Stage or not _identifier(stage.stage_id):
            raise PlanError("invalid stage or stage identifier")
        if stage.stage_id in seen:
            raise PlanError("duplicate stage identifier")
        # A topological witness rejects both unknown references and cycles.
        if not _ids(stage.dependencies) or not seen.issuperset(stage.dependencies):
            raise PlanError("dependencies must be unique and precede the stage")
        if not _ids(stage.required_checks) or not stage.required_checks:
            raise PlanError("mandatory checks must be nonempty and unique")
        if type(stage.max_attempts) is not int or not 1 <= stage.max_attempts < 2**63:
            raise PlanError("invalid stage attempt limit")
        if type(stage.approval_required) is not bool:
            raise PlanError("approval requirement must be a bool")
        seen.add(stage.stage_id)
    return seen


def _outcome(stage: Stage, attempt: Attempt) -> str:
    if (type(attempt) is not Attempt or not _identifier(attempt.stage_id)
            or attempt.stage_id != stage.stage_id or not _identifier(attempt.attempt_id)):
        raise SnapshotError("invalid attempt or incorrect stage binding")
    if type(attempt.number) is not int or not 1 <= attempt.number <= stage.max_attempts:
        raise SnapshotError("attempt number outside the stage budget")
    if type(attempt.status) is not str or attempt.status not in (
        "OPEN", "UNKNOWN", "FAILED", "CANCELLED", "SUCCEEDED"
    ):
        raise SnapshotError("invalid attempt status")
    if type(attempt.binding_current) is not bool or type(attempt.results) is not tuple:
        raise SnapshotError("invalid verification evidence")

    results: dict[str, CheckStatus] = {}
    for pair in attempt.results:
        if (type(pair) is not tuple or len(pair) != 2 or not _identifier(pair[0])
                or type(pair[1]) is not CheckStatus or pair[0] in results):
            raise SnapshotError("invalid or duplicate check result")
        results[pair[0]] = pair[1]

    if attempt.status != "SUCCEEDED":
        return attempt.status
    if not attempt.binding_current:
        return "STALE_BINDING"
    required = tuple(results.get(name) for name in stage.required_checks)
    if any(status not in (CheckStatus.PASSED, CheckStatus.FAILED) for status in required):
        return "UNVERIFIED"
    if CheckStatus.FAILED in required:
        return "FAILED"
    return "VERIFIED"


def _frontier(
    plan: tuple[Stage, ...], latest: dict[str, Attempt | None]
) -> tuple[Stage | None, str]:
    """Accept only a verified prefix, one frontier and untouched later stages."""
    frontier = None
    outcome = "VERIFIED"
    attempts: set[str] = set()
    for stage in plan:
        attempt = latest[stage.stage_id]
        if frontier is not None:
            if attempt is not None:
                raise SnapshotError("a later stage started before its predecessor passed")
            continue
        outcome = "PENDING" if attempt is None else _outcome(stage, attempt)
        if attempt is not None:
            if attempt.attempt_id in attempts:
                raise SnapshotError("duplicate attempt identifier")
            attempts.add(attempt.attempt_id)
        if outcome != "VERIFIED":
            frontier = stage
    return frontier, outcome


def next_stage(
    stages: list[Stage] | tuple[Stage, ...],
    latest: dict[str, Attempt | None],
    *,
    state: State,
    approved_for: str | None = None,
    retry_for: str | None = None,
    reviewed: bool = False,
) -> Decision:
    """Propose one sequential step or return a non-dispatching decision.

    Supply a plain list/tuple and a complete plain dict keyed by stage ID.
    Explicit None means never attempted; never omit a stage or reset a number
    after a restart. Supply the latest attempt, not a prior passing result.
    approved_for is the currently authorized stage ID, retry_for the failed
    attempt ID, and reviewed the current review proof. The coordinator derives
    these from trusted receipts, not from task text. Defaults grant nothing.

    Raises PlanError for a malformed plan, SnapshotError for invalid facts.
    Normal holds and refusals are decisions. Replaying an identical snapshot
    reproduces the same proposal, not a new attempt.
    """
    if type(stages) is not tuple and type(stages) is not list:
        raise PlanError("expected an ordered stage list or tuple")
    plan = tuple(stages)
    ids = _validate_plan(plan)
    if type(latest) is not dict:
        raise SnapshotError("expected a complete stage snapshot")
    progress = latest.copy()
    if not all(_identifier(k) for k in progress) or progress.keys() != ids:
        raise SnapshotError("snapshot must cover exactly the planned stages")
    if (type(state) is not State or type(reviewed) is not bool
            or (approved_for is not None and not _identifier(approved_for))
            or (retry_for is not None and not _identifier(retry_for))):
        raise SnapshotError("invalid scheduler control facts")

    stage, outcome = _frontier(plan, progress)
    if state in (State.FAILED, State.CANCELLED, State.COMPLETED):
        return Decision(Action.STOP, state.value)
    if state not in (State.PLANNING, State.APPROVAL_REQUIRED,
                     State.VERIFYING, State.REVIEW_REQUIRED):
        return Decision(Action.WAIT, state.value)
    if stage is not None and outcome == "CANCELLED":
        return Decision(Action.STOP, outcome, stage.stage_id)
    if stage is not None and outcome in ("OPEN", "UNKNOWN", "STALE_BINDING", "UNVERIFIED"):
        return Decision(Action.WAIT, outcome, stage.stage_id)

    initial = state in (State.PLANNING, State.APPROVAL_REQUIRED)
    if initial != (progress[plan[0].stage_id] is None):
        raise SnapshotError("task phase does not match the recorded attempts")
    if state is State.REVIEW_REQUIRED and not reviewed:
        return Decision(Action.WAIT, "REVIEW_REQUIRED")
    if stage is None:
        return Decision(Action.ALL_VERIFIED, "ALL_STAGES_PASSED")

    sid = stage.stage_id
    previous = progress[sid]
    if previous is not None:
        if previous.number >= stage.max_attempts:
            return Decision(Action.STOP, "ATTEMPTS_EXHAUSTED", sid)
        if retry_for != previous.attempt_id:
            return Decision(Action.WAIT, "RETRY_AUTHORIZATION_REQUIRED", sid)
    if (stage.approval_required or state is State.APPROVAL_REQUIRED) and approved_for != sid:
        return Decision(Action.WAIT, "APPROVAL_REQUIRED", sid)
    if previous is not None:
        return Decision(Action.RETRY, "RETRY_AUTHORIZED", sid, previous.number + 1)
    return Decision(Action.START, "READY", sid, 1)
