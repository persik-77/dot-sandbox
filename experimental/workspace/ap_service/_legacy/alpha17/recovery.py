"""Pure recovery decisions for an explicitly synthetic orchestrator.

Times are integer ticks on one monotonic fixture timeline. This module does
not read clocks, collect evidence, alter capacity, reserve or dispatch work.
A simulation candidate is not an authorization or an independent receipt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re


_MAX_TICK = (1 << 63) - 1
_MAX_ATTEMPTS = 4
_MAX_HARD_TIMEOUT = 900
_MAX_CAPACITY_TTL = 5
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


class Outcome(str, Enum):
    RUNNING = "RUNNING"
    UNKNOWN = "UNKNOWN"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    NO_EFFECT = "NO_EFFECT"


def _identifier(value: object, name: str) -> None:
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        raise ValueError(name)


def _integer(value: object, name: str, *, lower: int = 0,
             upper: int = _MAX_TICK) -> None:
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(name)


def _optional_integer(value: object, name: str, *, lower: int = 0) -> None:
    if value is not None:
        _integer(value, name, lower=lower)


def _optional_bool(value: object, name: str) -> None:
    if value is not None and type(value) is not bool:
        raise ValueError(name)


@dataclass(frozen=True)
class NoEffectProof:
    """Synthetic evidence; independence is an explicit input, not inferred."""

    attempt_id: str
    observed_at: int | None
    independent: bool | None = None
    task_id: str | None = None
    number: int | None = None
    worker_id: str | None = None
    pool_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.attempt_id, "attempt_id")
        _optional_integer(self.observed_at, "observed_at")
        _optional_bool(self.independent, "independent")
        for name in ("task_id", "worker_id", "pool_id"):
            value = getattr(self, name)
            if value is not None:
                _identifier(value, name)
        _optional_integer(self.number, "number", lower=1)


@dataclass(frozen=True)
class Attempt:
    """One attempt on a fixed worker and shared quota pool.

    progress_at is the last verified *meaningful* progress or an explicitly
    known start baseline; heartbeat/receipt traffic is not progress. None is
    unknown. deadline is the end of the task's overall opportunity window,
    not a timeout for a single attempt. Carry prior_uncertain forward once
    this attempt has been put on hold for an uncertain effect.
    """

    task_id: str
    attempt_id: str
    worker_id: str
    pool_id: str
    number: int
    started_at: int | None
    progress_at: int | None
    deadline: int | None
    outcome: Outcome = Outcome.RUNNING
    outcome_at: int | None = None
    proof: NoEffectProof | None = None
    retry_not_before: int | None = None
    prior_uncertain: bool = False

    def __post_init__(self) -> None:
        for name in ("task_id", "attempt_id", "worker_id", "pool_id"):
            _identifier(getattr(self, name), name)
        _integer(self.number, "number", lower=1)
        for name in ("started_at", "progress_at", "deadline",
                     "outcome_at", "retry_not_before"):
            _optional_integer(getattr(self, name), name)
        if type(self.outcome) is not Outcome:
            raise ValueError("outcome")
        if self.proof is not None and type(self.proof) is not NoEffectProof:
            raise ValueError("proof")
        if type(self.prior_uncertain) is not bool:
            raise ValueError("prior_uncertain")


@dataclass(frozen=True)
class Policy:
    """Limits on proposals, including the initial attempt in max_attempts."""

    max_attempts: int = 1
    idle_timeout: int = 60
    hard_timeout: int = _MAX_HARD_TIMEOUT
    base_backoff: int = 1
    max_backoff: int = 32
    capacity_ttl: int = _MAX_CAPACITY_TTL

    def __post_init__(self) -> None:
        _integer(self.max_attempts, "max_attempts", lower=1, upper=_MAX_ATTEMPTS)
        _integer(self.hard_timeout, "hard_timeout", lower=1, upper=_MAX_HARD_TIMEOUT)
        _integer(self.idle_timeout, "idle_timeout", lower=1, upper=self.hard_timeout)
        _integer(self.max_backoff, "max_backoff", lower=1)
        _integer(self.base_backoff, "base_backoff", lower=1, upper=self.max_backoff)
        _integer(self.capacity_ttl, "capacity_ttl", lower=1, upper=_MAX_CAPACITY_TTL)


@dataclass(frozen=True)
class Capacity:
    """Fresh, net lower bounds for the same worker and pool as the attempt.

    Account for held work and unresolved consumption before making a complete
    snapshot. Pools shared by workers must supply one common remaining bound,
    not a separate replenished budget per worker. Reset timestamps are hints;
    only a fresh confirmed snapshot can establish capacity in the next window.
    """

    worker_id: str
    pool_id: str
    observed_at: int | None
    valid_until: int | None
    complete: bool | None
    local_remaining: int | None
    pool_remaining: int | None
    worker_slots: int | None
    global_slots: int | None
    local_reset_at: int | None = None
    pool_reset_at: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.worker_id, "worker_id")
        _identifier(self.pool_id, "pool_id")
        _optional_bool(self.complete, "complete")
        for name in ("observed_at", "valid_until", "local_remaining",
                     "pool_remaining", "worker_slots", "global_slots",
                     "local_reset_at", "pool_reset_at"):
            _optional_integer(getattr(self, name), name)


@dataclass(frozen=True)
class Decision:
    state: str
    reason: str
    next_check_at: int | None = None
    next_attempt_number: int | None = None
    candidate_key: tuple[str, int] | None = None
    external_action_allowed: bool = field(default=False, init=False)

    @property
    def retry_eligible(self) -> bool:
        """A plan candidate for simulation only, not a reservation."""
        return self.state == "SIMULATE_ONLY" and self.candidate_key is not None


def _hold(reason: str) -> Decision:
    return Decision("HOLD", reason)


def _wait(reason: str, at: int | None = None) -> Decision:
    return Decision("WAIT", reason, next_check_at=at)


def _capacity_gate(
    snapshot: Capacity | None, attempt: Attempt, policy: Policy,
    *, proof_at: int, now: int, deadline: int,
) -> Decision | None:
    if snapshot is None:
        return _hold("CAPACITY_UNKNOWN")
    if (snapshot.worker_id, snapshot.pool_id) != (attempt.worker_id, attempt.pool_id):
        return _hold("CAPACITY_SCOPE_MISMATCH")
    observed, expiry = snapshot.observed_at, snapshot.valid_until
    local_reset, pool_reset = snapshot.local_reset_at, snapshot.pool_reset_at
    if observed is None or expiry is None:
        return _hold("CAPACITY_UNKNOWN")
    if observed > now or expiry <= observed or any(
        reset is not None and reset <= observed for reset in (local_reset, pool_reset)
    ):
        return _hold("CAPACITY_TIME_CONFLICT")
    horizon = min(expiry, observed + policy.capacity_ttl, *(
        reset for reset in (local_reset, pool_reset) if reset is not None
    ))
    if now >= horizon:
        return _hold("CAPACITY_STALE")
    if observed < proof_at:
        return _hold("CAPACITY_PRECEDES_EVIDENCE")
    if snapshot.complete is not True:
        return _hold("CAPACITY_UNKNOWN")

    remaining = (snapshot.local_remaining, snapshot.pool_remaining)
    slots = (snapshot.worker_slots, snapshot.global_slots)
    blocked = [reset for left, reset in zip(remaining, (local_reset, pool_reset))
               if left == 0]
    if blocked:
        # All depleted windows must have a known boundary before suggesting
        # any check based on a reset. The boundary never restores quota here.
        known = [reset for reset in blocked if reset is not None]
        at = max(known) if len(known) == len(blocked) else None
        return _wait("QUOTA_EXHAUSTED", at if at is not None and at < deadline else None)
    if 0 in slots:
        return _wait("NO_FREE_SLOT")
    if None in (*remaining, *slots):
        return _hold("CAPACITY_UNKNOWN")
    return None


def evaluate(
    attempt: Attempt, policy: Policy, capacity: Capacity | None = None,
    *, now: int | None,
) -> Decision:
    """Classify a snapshot; repeated evaluation never consumes capacity.

    The caller of a local simulation must deduplicate candidates by
    candidate_key, record each simulated attempt, and pass a fresh net
    snapshot before a later proposal. An ambiguous attempt is never replayed;
    there is no mechanism to rebind an attempt to a different worker/pool.
    """
    if type(attempt) is not Attempt or type(policy) is not Policy:
        raise ValueError("attempt/policy")
    if capacity is not None and type(capacity) is not Capacity:
        raise ValueError("capacity")
    _optional_integer(now, "now")

    outcome = attempt.outcome
    if outcome is Outcome.UNKNOWN or attempt.prior_uncertain:
        return _hold("AMBIGUOUS_RESULT")
    if now is None:
        return _hold("TIME_UNKNOWN")

    started, progress = attempt.started_at, attempt.progress_at
    deadline, terminal = attempt.deadline, attempt.outcome_at
    if any(tick is not None and tick > now for tick in (started, progress, terminal)):
        return _hold("ATTEMPT_TIME_CONFLICT")
    if started is not None and any(
        tick is not None and tick < started for tick in (progress, terminal)
    ):
        return _hold("ATTEMPT_TIME_CONFLICT")
    if started is not None and deadline is not None and deadline <= started:
        return _hold("ATTEMPT_TIME_CONFLICT")
    if progress is not None and terminal is not None and progress > terminal:
        return _hold("ATTEMPT_TIME_CONFLICT")
    if outcome is Outcome.RUNNING and terminal is not None:
        return _hold("OUTCOME_CONFLICT")
    if outcome is not Outcome.NO_EFFECT and (
        attempt.proof is not None or attempt.retry_not_before is not None
    ):
        return _hold("OUTCOME_CONFLICT")

    if outcome is Outcome.SUCCEEDED:
        return Decision("FINAL", "SUCCESS_REPORTED")
    if outcome is Outcome.CANCELLED:
        return Decision("FINAL", "CANCELLED")
    if outcome is Outcome.FAILED:
        return Decision("FINAL", "FAILED_NOT_RETRYABLE")
    if deadline is None:
        return _hold("DEADLINE_UNKNOWN")
    if now >= deadline:
        return _hold("DEADLINE_REACHED")
    if started is None:
        return _hold("START_TIME_UNKNOWN")
    hard_at = started + policy.hard_timeout
    idle_at = None if progress is None else progress + policy.idle_timeout

    if outcome is Outcome.RUNNING:
        if now >= hard_at:
            return _hold("ATTEMPT_TIMEOUT")
        if idle_at is None:
            return _hold("PROGRESS_UNKNOWN")
        if now >= idle_at:
            return _hold("HUNG")
        return _wait("IN_PROGRESS", min(deadline, hard_at, idle_at))

    if terminal is None:
        return _hold("OUTCOME_TIME_UNKNOWN")
    proof = attempt.proof
    if proof is None or proof.independent is not True or proof.observed_at is None:
        return _hold("NO_EFFECT_UNCONFIRMED")
    if (proof.task_id, proof.attempt_id, proof.number, proof.worker_id, proof.pool_id) != (
        attempt.task_id, attempt.attempt_id, attempt.number, attempt.worker_id, attempt.pool_id
    ):
        return _hold("EVIDENCE_MISMATCH")
    proof_at = proof.observed_at
    if not terminal <= proof_at <= now:
        return _hold("EVIDENCE_TIME_CONFLICT")
    if proof_at >= hard_at:
        return _hold("ATTEMPT_TIMEOUT")
    if idle_at is not None and proof_at >= idle_at:
        return _hold("HUNG")
    if attempt.number >= policy.max_attempts:
        return _hold("ATTEMPT_LIMIT")

    # Exponent bounded by max_attempts before computing it; retries never
    # consume a slot or move the original task's deadline here.
    delay = min(policy.max_backoff, policy.base_backoff << (attempt.number - 1))
    earliest = proof_at + delay
    if attempt.retry_not_before is not None:
        earliest = max(earliest, attempt.retry_not_before)
    if earliest >= deadline:
        return _hold("RETRY_AFTER_DEADLINE")
    if now < earliest:
        return _wait("RETRY_NOT_BEFORE", earliest)

    gated = _capacity_gate(
        capacity, attempt, policy, proof_at=proof_at, now=now, deadline=deadline,
    )
    if gated is not None:
        return gated
    number = attempt.number + 1
    return Decision(
        "SIMULATE_ONLY", "RETRY_ELIGIBLE", next_attempt_number=number,
        candidate_key=(attempt.task_id, number),
    )
