"""SQLite task, chat and workspace ownership. No operation commits a transaction.

Use BEGIN IMMEDIATE in the trusted coordinator, journal changes in the same
transaction and never act on an uncommitted fence. assert_fence is a snapshot
check; it cannot prove that a stale external writer has stopped.

Ordinary release never accepts an expired fence or any journal record as
authority. The trusted coordinator's release_reconciled protocol performs
a fresh independent writer check, appends the proof using A014.append_event,
and releases exactly the checked generation and deadline in one transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from autopilot.contracts import ConflictError, ContractError, Event, Fence, canonical_json, new_id

__all__ = ["claim", "assert_fence", "renew", "release", "release_reconciled"]

_MAX = (1 << 63) - 1
_CURRENT = """
    task_id = ? AND owner_id = ? AND generation = ?
    AND typeof(expires_ms) = 'integer' AND expires_ms > 0
    AND chat_key IS NOT NULL AND workspace_key IS NOT NULL
"""


def _transaction(db: sqlite3.Connection) -> None:
    if not db.in_transaction:
        raise ContractError("ownership mutation requires a caller transaction")


def _affected(cursor: sqlite3.Cursor) -> int:
    # count_changes can emit a result row even for plain DML. Exhaust this
    # statement before reading its rowcount; the row itself proves nothing.
    if cursor.description is not None:
        cursor.fetchall()
    return cursor.rowcount


def _text(value: str) -> None:
    if type(value) is not str or not value:
        raise ContractError("expected a nonempty identifier")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ContractError("identifier is not valid UTF-8") from exc


def _integer(value: int, minimum: int) -> None:
    if type(value) is not int or not minimum <= value <= _MAX:
        raise ContractError("invalid SQLite integer for lease or generation")


def _deadline(now_ms: int, ttl_ms: int) -> int:
    _integer(now_ms, 0)
    _integer(ttl_ms, 1)
    _integer(now_ms + ttl_ms, 1)
    return now_ms + ttl_ms


def _identity(fence: Fence) -> tuple[str, str, int]:
    if not isinstance(fence, Fence):
        raise ContractError("expected a Fence")
    _text(fence.task_id)
    _text(fence.owner_id)
    _integer(fence.generation, 1)
    return fence.task_id, fence.owner_id, fence.generation


def claim(
    db: sqlite3.Connection,
    task_id: str,
    owner_id: str,
    chat_key: str,
    workspace_key: str,
    now_ms: int,
    ttl_ms: int,
) -> Fence:
    """Acquire all three resources or none. Even the same owner must renew."""
    _transaction(db)
    for value in (task_id, owner_id, chat_key, workspace_key):
        _text(value)
    expires = _deadline(now_ms, ttl_ms)

    # The task PK serializes reacquisition. Independent UNIQUE constraints
    # cover both resources, including leases expired but not yet reconciled.
    # Never use INSERT OR REPLACE: it can evict an unrelated task's owner.
    try:
        cursor = db.execute(
            """
            INSERT INTO owners
                (task_id, owner_id, generation, chat_key, workspace_key, expires_ms)
            VALUES (?, ?, 1, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                owner_id = excluded.owner_id,
                generation = owners.generation + 1,
                chat_key = excluded.chat_key,
                workspace_key = excluded.workspace_key,
                expires_ms = excluded.expires_ms
            WHERE owners.expires_ms = 0 AND owners.chat_key IS NULL
              AND owners.workspace_key IS NULL
              AND typeof(owners.generation) = 'integer'
              AND owners.generation BETWEEN 1 AND ?
            """,
            (task_id, owner_id, chat_key, workspace_key, expires, _MAX - 1),
        )
        affected = _affected(cursor)
    except sqlite3.IntegrityError as exc:
        raise ConflictError("unknown task or reserved resource") from exc
    if affected != 1:
        raise ConflictError("task unavailable for acquisition")
    # The caller still holds the SQLite writer lock.
    generation = db.execute(
        "SELECT generation FROM owners WHERE task_id = ?", (task_id,)
    ).fetchone()[0]
    return Fence(task_id=task_id, owner_id=owner_id, generation=generation)


def _expiry(db: sqlite3.Connection, fence: Fence, now_ms: int) -> int:
    _integer(now_ms, 0)
    row = db.execute(
        "SELECT expires_ms FROM owners WHERE " + _CURRENT, _identity(fence)
    ).fetchone()
    if row is None:
        raise ConflictError("missing, released or superseded owner")
    return row[0]


def assert_fence(db: sqlite3.Connection, fence: Fence, now_ms: int) -> None:
    """Check current authority; the exact deadline is already expired."""
    if _expiry(db, fence, now_ms) <= now_ms:
        raise ConflictError("expired fence")


def renew(
    db: sqlite3.Connection, fence: Fence, now_ms: int, ttl_ms: int
) -> None:
    """Set a new deadline only while this generation still has authority."""
    _transaction(db)
    expires = _deadline(now_ms, ttl_ms)
    cursor = db.execute(
        "UPDATE owners SET expires_ms = ? WHERE " + _CURRENT + " AND expires_ms > ?",
        (expires, *_identity(fence), now_ms),
    )
    if _affected(cursor) != 1:
        raise ConflictError("cannot renew stale or expired fence")


def _clear(db: sqlite3.Connection, fence: Fence, expires: int) -> None:
    cursor = db.execute(
        "UPDATE owners SET chat_key = NULL, workspace_key = NULL, expires_ms = 0 "
        "WHERE " + _CURRENT + " AND expires_ms = ?",
        (*_identity(fence), expires),
    )
    if _affected(cursor) != 1:
        raise ConflictError("owner changed before release")


def release(db: sqlite3.Connection, fence: Fence, now_ms: int) -> None:
    """Free both keys without erasing the durable generation counter."""
    _transaction(db)
    expires = _expiry(db, fence, now_ms)
    if expires <= now_ms:
        raise ConflictError("expired claim requires fresh coordinator reconciliation")
    _clear(db, fence, expires)


def release_reconciled(
    db: sqlite3.Connection,
    fence: Fence,
    now_ms: int,
    *,
    observed_expiry_ms: int,
    verify_stopped: Callable[[Fence, int], bool],
    append_event: Callable[[sqlite3.Connection, str, str, dict, int], Event],
) -> None:
    """Release an expired claim after fresh trusted-coordinator reconciliation.

    Call inside A014.transaction (BEGIN IMMEDIATE). verify_stopped must
    independently check the exact owner/generation/deadline now, keep both
    writers and restart mechanisms stopped through commit, and return True
    only with positive proof. It must not write or change transactions.
    Pass A014.append_event itself, which appends without changing the caller
    transaction. Neither callback may manage the transaction. Stop and roll
    back the outer transaction on any failure. A saved event never substitutes
    for the check. The module cannot itself establish stopped writer processes.
    """
    _transaction(db)
    _integer(observed_expiry_ms, 1)
    expires = _expiry(db, fence, now_ms)
    if expires != observed_expiry_ms:
        raise ConflictError("claim deadline changed before reconciliation")
    if expires > now_ms:
        raise ConflictError("reconciliation is only for an expired claim")

    payload = {
        "owner_id": fence.owner_id,
        "generation": fence.generation,
        "expires_ms": expires,
        "writers_stopped": True,
        "reconciled": True,
    }
    expected_json = canonical_json(payload)
    kind = "OWNER_RECONCILED"
    savepoint = "a017_reconciled_" + new_id()
    db.execute(f"SAVEPOINT {savepoint}")
    try:
        previous = db.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE task_id = ?",
            (fence.task_id,),
        ).fetchone()[0]
        if verify_stopped(fence, expires) is not True:
            raise ConflictError("writer stop is not independently confirmed")
        event = append_event(db, fence.task_id, kind, payload, now_ms)
        expected = (previous + 1, kind, now_ms, expected_json)
        current = db.execute(
            "SELECT seq, kind, at_ms, payload_json FROM events "
            "WHERE task_id = ? ORDER BY seq DESC LIMIT 1",
            (fence.task_id,),
        ).fetchone()
        if (
            not isinstance(event, Event)
            or event.task_id != fence.task_id
            or (event.seq, event.kind, event.at_ms, canonical_json(event.payload))
            != expected
            or current is None
            or tuple(current) != expected
        ):
            raise ConflictError("reconciliation event was not appended atomically")
        _clear(db, fence, expires)
        db.execute(f"RELEASE {savepoint}")
    except BaseException as exc:
        try:
            db.execute(f"ROLLBACK TO {savepoint}")
            db.execute(f"RELEASE {savepoint}")
        except sqlite3.Error:
            exc.add_note("ownership savepoint unavailable; roll back the outer transaction")
        raise
