"""Durable per-stage attempt history. The caller owns the transaction and journal."""

import json
import sqlite3
from collections.abc import Mapping

from autopilot.contracts import ConflictError, ContractError, canonical_json, new_id


_MAX_INTEGER = (1 << 63) - 1
_TERMINAL = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN"})


def _require_write(db: sqlite3.Connection, now_ms: int) -> None:
    if not db.in_transaction:
        raise ContractError("attempt mutations require a caller transaction")
    if type(now_ms) is not int or not 0 <= now_ms <= _MAX_INTEGER:
        raise ContractError("expected nonnegative integer milliseconds")


def _identifier(value: str) -> str:
    if not issubclass(type(value), str):
        raise ContractError("expected a nonempty identifier")
    text = str.__str__(value)
    if not text:
        raise ContractError("expected a nonempty identifier")
    try:
        text.encode("utf-8", "strict")
    except UnicodeEncodeError:
        raise ContractError("invalid identifier encoding") from None
    return text


def _affected(cursor: sqlite3.Cursor) -> int:
    # With PRAGMA count_changes enabled, SQLite emits a result row before
    # finalizing the DML statement. Do not report a conflict after a valid write.
    if cursor.description is not None:
        cursor.fetchall()
    return cursor.rowcount


def _binding_snapshot(binding: Mapping) -> dict:
    try:
        if isinstance(binding, Mapping):
            # A009 owns both the observation of the original Mapping and the
            # canonical interpretation of values such as list/tuple subclasses.
            snapshot = json.loads(canonical_json(binding))
            if type(snapshot) is dict:
                return snapshot
    except Exception:
        # Keep input errors sanitized without masking interrupts or DB errors.
        raise ContractError("invalid preparation binding") from None
    raise ContractError("invalid preparation binding")


def begin_attempt(
    db: sqlite3.Connection,
    task_id: str,
    stage_id: str,
    binding: Mapping,
    now_ms: int,
) -> str:
    """Snapshot preparation inputs and allocate a fresh attempt, without committing."""
    _require_write(db, now_ms)
    task_id = _identifier(task_id)
    stage_id = _identifier(stage_id)
    snapshot = _binding_snapshot(binding)
    if "attempt_id" in snapshot:
        raise ContractError("attempt_id is assigned by begin_attempt")
    if snapshot.get("task_id", task_id) != task_id or snapshot.get("stage_id", stage_id) != stage_id:
        raise ConflictError("binding refers to a different task or stage")

    attempt_id = _identifier(new_id())
    snapshot["attempt_id"] = attempt_id
    encoded = canonical_json(snapshot)

    # Guard the entire task, but advance only this stage's durable high-water mark.
    # A single write statement also covers callers using a deferred transaction.
    try:
        inserted = db.execute(
            """
            INSERT INTO attempts
                (attempt_id, task_id, stage_id, number, status, binding_json,
                 started_ms, ended_ms)
            SELECT :attempt, :task, :stage, last_number + 1, 'OPEN', :binding, :now, NULL
            FROM (
                SELECT COALESCE(MAX(number), 0) AS last_number FROM attempts
                WHERE task_id = :task AND stage_id = :stage
            )
            WHERE typeof(last_number) = 'integer' AND last_number < :max_integer
              AND NOT EXISTS (
                  SELECT 1 FROM attempts WHERE task_id = :task AND status = 'OPEN'
              )
            """,
            {
                "attempt": attempt_id,
                "task": task_id,
                "stage": stage_id,
                "binding": encoded,
                "now": now_ms,
                "max_integer": _MAX_INTEGER,
            },
        )
    except sqlite3.IntegrityError as exc:
        raise ConflictError("attempt identity or stage constraint violated") from exc
    if _affected(inserted) != 1:
        raise ConflictError("task already has an open attempt or numbering is unavailable")
    return attempt_id


def finish_attempt(
    db: sqlite3.Connection, attempt_id: str, status: str, now_ms: int
) -> None:
    """Close exactly one open attempt. Even an identical second close is a conflict."""
    _require_write(db, now_ms)
    attempt_id = _identifier(attempt_id)
    if not isinstance(status, str):
        raise ContractError("invalid terminal attempt status")
    # Validate exactly the built-in string SQLite will receive.
    status_text = str.__str__(status)
    if status_text not in _TERMINAL:
        raise ContractError("invalid terminal attempt status")
    closed = db.execute(
        """
        UPDATE attempts SET status = ?, ended_ms = ?
        WHERE attempt_id = ? AND status = 'OPEN'
          AND ended_ms IS NULL
          AND typeof(started_ms) = 'integer'
          AND started_ms BETWEEN 0 AND ?
        """,
        (status_text, now_ms, attempt_id, now_ms),
    )
    if _affected(closed) != 1:
        raise ConflictError("attempt is missing, closed or has an invalid start")


def attempt_history(
    db: sqlite3.Connection, task_id: str, stage_id: str
) -> list[dict]:
    """Return fresh row dictionaries in attempt order, preserving canonical binding_json."""
    task_id = _identifier(task_id)
    stage_id = _identifier(stage_id)
    rows = db.execute(
        """
        SELECT attempt_id, task_id, stage_id, number, status, binding_json,
               started_ms, ended_ms
        FROM attempts WHERE task_id = ? AND stage_id = ?
        ORDER BY number ASC
        """,
        (task_id, stage_id),
    )
    names = [column[0] for column in rows.description]
    return [dict(zip(names, row, strict=True)) for row in rows]
