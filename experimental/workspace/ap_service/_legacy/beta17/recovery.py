"""Read-only project recovery over curated local snapshots.

A match against an independently supplied checkpoint digest checks bytes, not
identity or consent. The surrounding fixture supplies all trust facts and time.
There are no file, clock, worker, transport, or provider hooks. A candidate and
the virtual RESERVED transition are neither permission nor a durable lock.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import re


_MAX_TICK = (1 << 63) - 1
_MAX_STEPS = 512
_EVIDENCE_TTL = 5
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MODES = ("RUN", "PAUSE", "STOP")
_PHASES = (
    "READY", "RESERVED", "UNKNOWN", "START", "FIX", "HOLD",
    "ACCEPT", "CANCELLED", "EXPIRED",
)


def _token(value: object, field_name: str) -> None:
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        raise ValueError(field_name)


def _sha(value: object, field_name: str) -> None:
    if type(value) is not str or _SHA.fullmatch(value) is None:
        raise ValueError(field_name)


def _tick(value: object, field_name: str, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= _MAX_TICK:
        raise ValueError(field_name)


def _optional_tick(value: object, field_name: str) -> None:
    if value is not None:
        _tick(value, field_name)


def _optional_bool(value: object, field_name: str) -> None:
    if value is not None and type(value) is not bool:
        raise ValueError(field_name)


def _digest(payload: object) -> str:
    packed = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    return sha256(packed.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Step:
    """One already scoped step with an immutable specification and parents."""

    step_id: str
    spec_sha256: str
    needs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _token(self.step_id, "step_id")
        _sha(self.spec_sha256, "spec_sha256")
        if type(self.needs) is not tuple or len(self.needs) > _MAX_STEPS:
            raise ValueError("needs")
        for parent in self.needs:
            _token(parent, "needs")
        if len(set(self.needs)) != len(self.needs) or self.step_id in self.needs:
            raise ValueError("needs")


@dataclass(frozen=True)
class AcceptedStep:
    """Result and unique, by-step review receipt digests in a checkpoint."""

    step_id: str
    result_sha256: str
    review_sha256: str

    def __post_init__(self) -> None:
        _token(self.step_id, "step_id")
        _sha(self.result_sha256, "result_sha256")
        _sha(self.review_sha256, "review_sha256")


@dataclass(frozen=True)
class Project:
    """Current fixture control and the original plan, in topological order.

    Deadline is an exclusive tick on the same timeline as the checkpoint;
    the checkpoint must carry that exact boundary. None is not permission.
    """

    project_id: str
    epoch: int
    mode: str | None = None
    deadline: int | None = None
    steps: tuple[Step, ...] | None = None
    allow_simulation: bool | None = None

    def __post_init__(self) -> None:
        _token(self.project_id, "project_id")
        _tick(self.epoch, "epoch", minimum=1)
        if self.mode is not None and (
            type(self.mode) is not str or self.mode not in _MODES
        ):
            raise ValueError("mode")
        _optional_tick(self.deadline, "deadline")
        _optional_bool(self.allow_simulation, "allow_simulation")
        if self.steps is None:
            return
        if type(self.steps) is not tuple or not 1 <= len(self.steps) <= _MAX_STEPS:
            raise ValueError("steps")
        seen: set[str] = set()
        for step in self.steps:
            if type(step) is not Step:
                raise ValueError("steps")
            if step.step_id in seen or not set(step.needs) <= seen:
                raise ValueError("plan order, duplicate, or unknown parent")
            seen.add(step.step_id)

    @property
    def plan_sha256(self) -> str | None:
        if self.steps is None:
            return None
        return _digest(["beta17/project-plan/v1", [
            [step.step_id, step.spec_sha256, step.needs] for step in self.steps
        ]])


@dataclass(frozen=True)
class Checkpoint:
    """Canonical checkpoint; accepted steps are in verified commit order.

    An empty tuple means independently known empty inventory; None means the
    inventory has not been supplied. No attempt is replayed from this record.
    """

    project_id: str
    epoch: int
    plan_sha256: str
    sequence: int
    saved_at: int
    phase: str | None
    deadline: int | None = None
    completed: tuple[AcceptedStep, ...] | None = None
    inflight_step: str | None = None

    def __post_init__(self) -> None:
        _token(self.project_id, "project_id")
        _tick(self.epoch, "epoch", minimum=1)
        _sha(self.plan_sha256, "plan_sha256")
        _tick(self.sequence, "sequence")
        _tick(self.saved_at, "saved_at")
        _optional_tick(self.deadline, "deadline")
        if self.phase is not None and (
            type(self.phase) is not str or self.phase not in _PHASES
        ):
            raise ValueError("phase")
        if self.inflight_step is not None:
            _token(self.inflight_step, "inflight_step")
        if self.completed is not None and (
            type(self.completed) is not tuple
            or len(self.completed) > _MAX_STEPS
            or any(type(item) is not AcceptedStep for item in self.completed)
        ):
            raise ValueError("completed")

    @property
    def sha256(self) -> str:
        inventory = None if self.completed is None else [
            [item.step_id, item.result_sha256, item.review_sha256]
            for item in self.completed
        ]
        return _digest([
            "beta17/project-checkpoint/v1", self.project_id, self.epoch,
            self.plan_sha256, self.sequence, self.saved_at, self.phase,
            self.deadline, inventory, self.inflight_step,
        ])


@dataclass(frozen=True)
class RecoveryEvidence:
    """Fixture assertion from a separate reconciliation of the journal tip.

    Copying a hash out of the checkpoint is not independent evidence. The
    source must cover all history through observed_at, including any previous
    unresolved effect. False for unresolved_effect is an explicit finding,
    never a default. This class does not authenticate the assertion.
    """

    checkpoint_sha256: str
    observed_at: int | None
    independent: bool | None = None
    history_complete: bool | None = None
    unresolved_effect: bool | None = None

    def __post_init__(self) -> None:
        _sha(self.checkpoint_sha256, "checkpoint_sha256")
        _optional_tick(self.observed_at, "observed_at")
        _optional_bool(self.independent, "independent")
        _optional_bool(self.history_complete, "history_complete")
        _optional_bool(self.unresolved_effect, "unresolved_effect")


@dataclass(frozen=True)
class RecoveryDecision:
    state: str
    reason: str
    next_step: str | None = None
    candidate_key: str | None = None
    expected_checkpoint_sha256: str | None = None
    lookup_only: bool = False
    external_action_allowed: bool = field(default=False, init=False)


def _hold(reason: str, *, lookup_only: bool = False) -> RecoveryDecision:
    return RecoveryDecision("HOLD", reason, lookup_only=lookup_only)


def recover(
    project: Project, checkpoint: Checkpoint | None,
    evidence: RecoveryEvidence | None = None, *, now: int | None,
) -> RecoveryDecision:
    """Propose at most one local candidate from a verified clean boundary.

    The inventory is not rebuilt from logs or timestamps. A lead to reconcile
    an ambiguous prior action (lookup_only) contains no instruction to issue a
    lookup, release a reservation, or retry. This API never chooses a worker.
    """
    if type(project) is not Project:
        raise ValueError("project")
    if checkpoint is not None and type(checkpoint) is not Checkpoint:
        raise ValueError("checkpoint")
    if evidence is not None and type(evidence) is not RecoveryEvidence:
        raise ValueError("evidence")
    _optional_tick(now, "now")

    if checkpoint is None:
        return _hold("CHECKPOINT_UNKNOWN")
    if (checkpoint.project_id, checkpoint.epoch) != (project.project_id, project.epoch):
        return _hold("PROJECT_SCOPE_MISMATCH")
    plan, plan_steps = project.plan_sha256, project.steps
    if plan is None or plan_steps is None:
        return _hold("PLAN_UNKNOWN")
    if checkpoint.plan_sha256 != plan:
        return _hold("PLAN_MISMATCH")
    deadline = project.deadline
    if deadline is None or checkpoint.deadline is None:
        return _hold("DEADLINE_UNKNOWN")
    if checkpoint.deadline != deadline:
        return _hold("DEADLINE_MISMATCH")
    if now is None:
        return _hold("TIME_UNKNOWN")
    if checkpoint.saved_at > now:
        return _hold("CHECKPOINT_TIME_CONFLICT")
    if evidence is None or evidence.independent is not True:
        return _hold("CHECKPOINT_NOT_ATTESTED")
    if evidence.checkpoint_sha256 != checkpoint.sha256:
        return _hold("CHECKPOINT_DIGEST_MISMATCH")
    if evidence.history_complete is not True:
        return _hold("JOURNAL_NOT_RECONCILED")
    observed = evidence.observed_at
    if observed is None:
        return _hold("EVIDENCE_TIME_UNKNOWN")
    if not checkpoint.saved_at <= observed <= now:
        return _hold("EVIDENCE_TIME_CONFLICT")
    if now - observed >= _EVIDENCE_TTL:
        return _hold("EVIDENCE_STALE")

    phase = checkpoint.phase
    if phase in ("UNKNOWN", "START") or evidence.unresolved_effect is True:
        return _hold("EFFECT_UNCERTAIN", lookup_only=True)
    if evidence.unresolved_effect is None:
        return _hold("EFFECT_STATUS_UNKNOWN")
    if phase is None:
        return _hold("PHASE_UNKNOWN")
    if phase == "RESERVED":
        return _hold("RESERVATION_RECONCILIATION_REQUIRED")
    if phase in ("FIX", "HOLD"):
        return _hold("MANUAL_REVIEW_REQUIRED")
    if checkpoint.inflight_step is not None:
        return _hold("PHASE_INFLIGHT_CONFLICT")
    if checkpoint.completed is None:
        return _hold("ACCEPTED_INVENTORY_UNKNOWN")

    steps = {step.step_id: step for step in plan_steps}
    seen: set[str] = set()
    review_receipts: set[str] = set()
    for item in checkpoint.completed:
        step = steps.get(item.step_id)
        if (
            step is None or item.step_id in seen or not set(step.needs) <= seen
            or item.review_sha256 in review_receipts
        ):
            return _hold("ACCEPTED_INVENTORY_CONFLICT")
        seen.add(item.step_id)
        review_receipts.add(item.review_sha256)

    if phase == "ACCEPT":
        if checkpoint.saved_at >= deadline:
            return _hold("ACCEPT_TIME_CONFLICT")
        if len(seen) != len(steps):
            return _hold("ACCEPT_NOT_COMPLETE")
        return RecoveryDecision("FINAL", "PROJECT_ACCEPTED")
    if phase == "CANCELLED":
        return RecoveryDecision("FINAL", "PROJECT_CANCELLED")
    if phase == "EXPIRED":
        if checkpoint.saved_at < deadline:
            return _hold("EXPIRED_TIME_CONFLICT")
        return RecoveryDecision("FINAL", "PROJECT_EXPIRED")

    if project.mode == "STOP":
        return _hold("PROJECT_STOPPED")
    if now >= deadline:
        return _hold("DEADLINE_REACHED")
    if project.mode == "PAUSE":
        return RecoveryDecision("WAIT", "PROJECT_PAUSED")
    if project.mode is None:
        return _hold("MODE_UNKNOWN")
    if project.allow_simulation is False:
        return _hold("SIMULATION_DENIED")
    if project.allow_simulation is None:
        return _hold("SIMULATION_PERMISSION_UNKNOWN")
    if checkpoint.sequence == _MAX_TICK:
        return _hold("CHECKPOINT_SEQUENCE_EXHAUSTED")

    for step in plan_steps:
        if step.step_id not in seen and set(step.needs) <= seen:
            # Independent of the observation tick and journal sequence:
            # rechecking the same logical step never generates a new key.
            key = _digest([
                "beta17/project-resume-candidate/v1", project.project_id,
                project.epoch, plan, step.step_id,
            ])
            return RecoveryDecision(
                "SIMULATE_ONLY", "CLEAN_CHECKPOINT", step.step_id,
                key, checkpoint.sha256,
            )
    # A full inventory does not imply a terminal project acceptance marker.
    return _hold("TERMINAL_REVIEW_REQUIRED")


def simulate_reservation(
    project: Project, checkpoint: Checkpoint, evidence: RecoveryEvidence | None,
    decision: RecoveryDecision, *, now: int | None,
) -> Checkpoint | None:
    """Compare the proposal to the current snapshot and return a virtual row.

    The caller must pass the latest snapshot; replaying the old arguments as a
    branch is still possible in a pure function. There is no storage/CAS here.
    Continuing with the returned row holds for reconciliation, not dispatch.
    """
    if type(decision) is not RecoveryDecision:
        raise ValueError("decision")
    actual = recover(project, checkpoint, evidence, now=now)
    if actual.state != "SIMULATE_ONLY" or actual != decision:
        return None
    assert now is not None and actual.next_step is not None
    return replace(
        checkpoint, sequence=checkpoint.sequence + 1, saved_at=now,
        phase="RESERVED", inflight_step=actual.next_step,
    )
