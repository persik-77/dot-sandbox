"""Fenced local controls for queued tasks. No execution or permission grants."""

from dataclasses import dataclass
import sqlite3

from autopilot.contracts import ConflictError, ContractError, Event, Fence, PolicyError, State
from autopilot.task_journal import history, transition
from autopilot.task_ownership import assert_fence

from .ledger import budget_window


_HOLDS = (State.PAUSED, State.RECOVERING, State.NEEDS_INPUT)


@dataclass(frozen=True)
class Snapshot:
    state: State
    origin: State
    created: int
    config: str
    events: list[Event]


def snapshot(db, fence, version, now_ms):
    """Read under the caller's lock, or before a version-fenced A014 transition."""
    if (type(fence) is not Fence or type(version) is not int or not 0 <= version < 2**63
            or type(now_ms) is not int or not 0 <= now_ms < 2**63):
        raise ContractError("invalid owner, version or clock")
    assert_fence(db, fence, now_ms)
    events = history(db, fence.task_id)
    row = db.execute(
        "SELECT state, version, created_ms, config_json, updated_ms FROM tasks WHERE task_id=?",
        (fence.task_id,),
    ).fetchone()
    if not events or row is None or row[1] != version:
        raise ConflictError("missing or stale task")
    state, _, created, config, updated = row
    if type(created) is not int or created != events[0].at_ms or type(updated) is not int:
        raise ConflictError("inconsistent task clock")
    origin = current = State.CREATED
    last = created
    changed = created
    changes = 0
    for event in events:
        if not last <= event.at_ms <= now_ms:
            raise ConflictError("clock regressed")
        last = event.at_ms
        if event.kind == "STATE_CHANGED":
            changes += 1
            changed = event.at_ms
            current = State(event.payload["to"])
            if current not in _HOLDS:
                origin = current
    if state != current.value or changes != version or updated != changed:
        raise ConflictError("task changed during inspection")
    return Snapshot(current, origin, created, config, events)


def control(
    db: sqlite3.Connection, fence: Fence, expected_version: int, action: str, *, now_ms: int,
) -> int:
    """Pause or cancel a local task; resume only an interrupted empty queue phase.

    Never convert a user resume into authority to send, acknowledge, approve or
    retry. A014 commits each edge with its event. A restart between the two
    resume edges can finish the interrupted resume, never skip reconciliation.
    """
    if db.in_transaction or type(action) is not str:
        raise ContractError("control requires an idle connection and a string action")
    job = snapshot(db, fence, expected_version, now_ms)
    if action == "cancel":
        return transition(db, fence, expected_version, State.CANCELLED, {}, now_ms)
    if action == "pause":
        return transition(db, fence, expected_version, State.PAUSED, {}, now_ms)
    if action != "resume":
        raise ContractError("unknown control")
    if (job.state not in (State.PAUSED, State.RECOVERING)
            or job.origin not in (State.CREATED, State.ANALYZING, State.PLANNING)):
        raise PolicyError("trusted recovery required")
    # Even a crash between resume edges cannot restart a task's wall clock.
    _, expires = budget_window(job)
    if now_ms >= expires:
        raise PolicyError("task deadline reached")
    # These are the only phases with no reserved work, no decisions or writer.
    # A NEEDS_INPUT task must never become runnable by toggling pause/resume.
    if any((e.kind == "STATE_CHANGED" and e.payload["to"] == "NEEDS_INPUT")
           or e.kind.startswith("R46_") or e.kind == "ATTEMPT_OPENED" for e in job.events):
        raise PolicyError("coordinator reconciliation required")
    if db.execute(
        "SELECT 1 FROM attempts WHERE task_id=? UNION ALL "
        "SELECT 1 FROM budgets WHERE task_id=? UNION ALL "
        "SELECT 1 FROM decisions WHERE task_id=? LIMIT 1", (fence.task_id,) * 3,
    ).fetchone():
        raise PolicyError("not a queued task")
    if job.state is State.RECOVERING:
        edge = next(e for e in reversed(job.events) if e.kind == "STATE_CHANGED")
        if edge.payload["from"] != "PAUSED":
            raise PolicyError("recovery is not a pending local resume")
    else:
        expected_version = transition(db, fence, expected_version, State.RECOVERING, {}, now_ms)
    target = State.PLANNING if job.origin is State.PLANNING else State.ANALYZING
    return transition(db, fence, expected_version, target, {"reconciled": True}, now_ms)
