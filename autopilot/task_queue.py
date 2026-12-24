"""Pure FIFO selection of independent Autopilot tasks (A035).

An immutable TaskQueue belongs to one (project, queue_id). Enqueue in the
desired order. select_next is only a peek; reserve_next projects the selected
CREATED task to ANALYZING once. Carry the returned snapshot forward. Only
the head progresses; approval, review, recovery and other holds block the
queue. After a terminal result the next independent task is eligible without
a separate resume command. Pending tasks may be cancelled out of order.

This is a projection for a trusted coordinator, not a second store, lock or
authorization service. Restore only from a validated journal in FIFO order.
Use trusted facts for this task and version, never executor text. Serialize
queue updates, enforce unique task membership, acquire A017 ownership, and
commit the corresponding A014 transition before publishing a new projection
or acting on it. Competing callers using an old snapshot are not synchronized
here. Unknown outcomes must stay on hold for reconciliation, not be retried.

QueueError covers invalid inputs, QueueConflict duplicate or stale entries,
and QueueDenied policy, sequencing and transition refusals.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import re

from autopilot.contracts import ConflictError, ContractError, PolicyError, State
from autopilot.transitions import validate_transition

__all__ = [
    "QueueError", "QueueConflict", "QueueDenied", "QueueEntry", "TaskQueue",
    "enqueue", "select_next", "reserve_next", "advance_task",
]

_PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_TERMINAL = frozenset({State.COMPLETED, State.CANCELLED, State.FAILED})
_HOLD = frozenset({State.PAUSED, State.NEEDS_INPUT, State.RECOVERING})
_ORIGINS = frozenset({
    State.ANALYZING, State.PLANNING, State.PREPARING, State.RUNNING, State.VERIFYING,
})
_MAX_VERSION = (1 << 63) - 1


class QueueError(ContractError):
    """Malformed queue, identifier, task version or transition evidence."""


class QueueConflict(QueueError, ConflictError):
    """Duplicate task, scope mismatch, stale selection or repeated update."""


class QueueDenied(QueueError, PolicyError):
    """The operation would bypass FIFO, policy or a workflow guard."""


def _scope(project: str, queue_id: str) -> None:
    if type(project) is not str or not _PROJECT.fullmatch(project):
        raise QueueError("invalid project name")
    if type(queue_id) is not str or not _ID.fullmatch(queue_id):
        raise QueueError("invalid queue ID")


@dataclass(frozen=True, slots=True)
class QueueEntry:
    """Scoped task snapshot; version tracks A014 state changes, not queue length."""

    project: str
    queue_id: str
    task_id: str
    state: State = State.CREATED
    version: int = 0
    recovery_origin: State | None = None

    def __post_init__(self) -> None:
        _scope(self.project, self.queue_id)
        if type(self.task_id) is not str or not _ID.fullmatch(self.task_id):
            raise QueueError("invalid task ID")
        if type(self.state) is not State:
            raise QueueError("expected an exact State member")
        if type(self.version) is not int or not 0 <= self.version <= _MAX_VERSION:
            raise QueueError("invalid task version")
        if (self.state is State.CREATED) != (self.version == 0):
            raise QueueError("only CREATED has version zero")
        if self.state in _HOLD:
            if type(self.recovery_origin) is not State or self.recovery_origin not in _ORIGINS:
                raise QueueError("missing or invalid recovery origin")
        elif self.recovery_origin is not None:
            raise QueueError("unexpected recovery origin")


@dataclass(frozen=True, slots=True)
class TaskQueue:
    """Ordered immutable entries. Terminal IDs remain reserved against replay."""

    project: str
    queue_id: str
    entries: tuple[QueueEntry, ...] = ()

    def __post_init__(self) -> None:
        _scope(self.project, self.queue_id)
        if type(self.entries) is not tuple:
            raise QueueError("expected a tuple of queue entries")
        seen = set()
        unfinished = False
        for entry in self.entries:
            if type(entry) is not QueueEntry:
                raise QueueError("expected a QueueEntry")
            if entry.project != self.project or entry.queue_id != self.queue_id:
                raise QueueConflict("entry belongs to a different queue")
            if entry.task_id in seen:
                raise QueueConflict("duplicate task ID")
            seen.add(entry.task_id)
            if unfinished and entry.state not in (State.CREATED, State.CANCELLED):
                raise QueueConflict("only the first unfinished task may have started")
            if entry.state not in _TERMINAL:
                unfinished = True

    @property
    def head(self) -> QueueEntry | None:
        """First unfinished task, including a busy or blocked one; None if drained."""
        return next((e for e in self.entries if e.state not in _TERMINAL), None)


def _require_queue(queue: TaskQueue) -> None:
    if type(queue) is not TaskQueue:
        raise QueueError("expected a TaskQueue")


def enqueue(queue: TaskQueue, task_id: str) -> TaskQueue:
    """Append a fresh CREATED task; raise QueueConflict on any ID reuse."""
    _require_queue(queue)
    entry = QueueEntry(queue.project, queue.queue_id, task_id)
    return replace(queue, entries=queue.entries + (entry,))


def select_next(queue: TaskQueue) -> QueueEntry | None:
    """Return a candidate, not an execution grant. Idle and blocked return None."""
    _require_queue(queue)
    head = queue.head
    return head if head is not None and head.state is State.CREATED else None


def _position(queue: TaskQueue, expected: QueueEntry) -> int:
    _require_queue(queue)
    if type(expected) is not QueueEntry:
        raise QueueError("expected a scoped task snapshot")
    for pos, entry in enumerate(queue.entries):
        if entry == expected and entry.state not in _TERMINAL:
            return pos
    raise QueueConflict("unknown, stale, terminal or foreign task")


def _transition(queue: TaskQueue, pos: int, target: State, facts: dict) -> TaskQueue:
    current = queue.entries[pos]
    if current.version == _MAX_VERSION:
        raise QueueConflict("task version exhausted")
    try:
        validate_transition(current.state, target, facts)
    except PolicyError:
        raise QueueDenied("transition or its evidence was refused") from None
    except ContractError:
        raise QueueError("invalid transition facts") from None

    origin = None
    if target in _HOLD:
        origin = current.recovery_origin if current.state in _HOLD else current.state
    updated = replace(current, state=target, version=current.version + 1,
                      recovery_origin=origin)
    entries = queue.entries
    return replace(queue, entries=entries[:pos] + (updated,) + entries[pos + 1:])


def reserve_next(queue: TaskQueue, expected: QueueEntry, *, allowed: bool) -> TaskQueue:
    """Project the selected head to ANALYZING after an explicit policy grant.

    Raise QueueConflict on stale selections; QueueDenied on refusal or FIFO
    violation. Does not dispatch work, acquire a lock or mutate the input.
    """
    pos = _position(queue, expected)
    if type(allowed) is not bool:
        raise QueueError("expected an explicit boolean policy decision")
    if not allowed or select_next(queue) != expected:
        raise QueueDenied("task is not authorized or not the next candidate")
    return _transition(queue, pos, State.ANALYZING, {})


def advance_task(
    queue: TaskQueue, expected: QueueEntry, target: State, facts: dict[str, object],
) -> TaskQueue:
    """Project one guarded A011 edge using a trusted task/version snapshot.

    CREATED may only be cancelled here; starting requires reserve_next.
    A started task cannot free the queue on failure or cancellation until the
    coordinator confirms writers_stopped. Recovery uses the preserved origin.
    Raise QueueConflict on replay, QueueDenied on blocked edges, QueueError
    on malformed data. No facts or task payloads are stored on the queue.
    """
    pos = _position(queue, expected)
    if type(target) is not State or type(facts) is not dict:
        raise QueueError("expected a State and a plain facts dictionary")
    evidence = facts.copy()
    if any(type(key) is not str for key in evidence):
        raise QueueError("expected plain string fact names")
    if expected.state is State.CREATED:
        if target is not State.CANCELLED:
            raise QueueDenied("use reserve_next to start a pending task")
    elif target in _TERMINAL and evidence.get("writers_stopped") is not True:
        raise QueueDenied("terminal handoff requires stopped writers")

    if expected.state is State.RECOVERING and target not in _HOLD | _TERMINAL:
        origin = expected.recovery_origin
        if evidence.get("recovery_origin", origin) is not origin:
            raise QueueDenied("recovery origin conflicts with queue history")
        evidence["recovery_origin"] = origin
    return _transition(queue, pos, target, evidence)
