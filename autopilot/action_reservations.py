"""Durable, input-bound action reservations (AP100 A016).

The coordinator owns BEGIN IMMEDIATE and the associated journal writes.
Only a *new* reservation whose transaction has committed permits a send.
A recovered INTENT is ambiguous: reconcile it by request ID, never resend.
This module neither performs external operations nor commits on its own.
"""

import re
import sqlite3

from autopilot.contracts import ConflictError, ContractError, new_id


def _require_transaction(db: sqlite3.Connection, now_ms: int) -> None:
    if not db.in_transaction:
        raise ContractError("a caller transaction is required")
    if type(now_ms) is not int or not 0 <= now_ms < 2**63:
        raise ContractError("expected nonnegative SQLite integer milliseconds")


def _affected(cursor: sqlite3.Cursor) -> int:
    # count_changes can return a row; rowcount is final only after draining it.
    if cursor.description is not None:
        cursor.fetchall()
    return cursor.rowcount


def _text(value: str) -> str:
    if not issubclass(type(value), str):
        raise ContractError("expected a nonempty identifier or action")
    exact = str.__str__(value)
    if not exact:
        raise ContractError("expected a nonempty identifier or action")
    try:
        exact.encode("utf-8", "strict")
    except UnicodeEncodeError:
        raise ContractError("invalid identifier or action encoding") from None
    return exact


def _digest(value: str) -> str:
    # Use one exact built-in value for validation, SQL binding and comparison.
    # In particular, do not call a subclass's formatting or comparison hooks.
    if issubclass(type(value), str):
        exact = str.__str__(value)
        if re.fullmatch(r"[a-f0-9]{64}", exact):
            return exact
    raise ContractError("expected a lowercase SHA-256 digest")


def _legacy_reservation(db, task_id, row, started):
    """Prove the reservation time of a zero-origin legacy send from A014.

    The legacy creation field is not itself proof of a send. Require a
    unique, ordered opening and reservation in the same task's validated
    journal; a pilot ISSUE_RESERVED is never a substitute.
    """
    from autopilot.task_journal import history

    try:
        events = history(db, task_id)
    except ContractError:
        raise ConflictError("invalid legacy request history") from None
    opened = [e for e in events if e.kind == "ATTEMPT_OPENED"
              and e.payload == {"attempt_id": row["attempt_id"]}]
    related = [e for e in events if e.payload.get("request_id") == row["request_id"]]
    reserved = [e for e in related if e.kind == "RESERVED"]
    if (len(opened) != 1 or len(reserved) != 1
            or reserved[0].payload != {"request_id": row["request_id"]}
            or opened[0].seq >= reserved[0].seq
            or any(e.kind == "ATTEMPT_OPENED" and opened[0].seq < e.seq < reserved[0].seq
                   for e in events)
            or any(e.kind not in {"RESERVED", "ACKNOWLEDGED"} for e in related)
            or not started <= opened[0].at_ms <= reserved[0].at_ms):
        raise ConflictError("missing or ambiguous legacy reservation")
    acks = [e for e in related if e.kind == "ACKNOWLEDGED"]
    # A caller appends the receipt event after the first ACK, in the same
    # transaction. An already-present contradictory receipt must not pass.
    if acks and (len(acks) != 1 or row["status"] != "ACKNOWLEDGED"
                 or acks[0].seq <= reserved[0].seq
                 or acks[0].payload != reserved[0].payload
                 or acks[0].at_ms != row["updated_ms"]):
        raise ConflictError("invalid legacy acknowledgement")
    return opened[0], reserved[0], tuple(acks)


def audit_request(db: sqlite3.Connection, request_id: str) -> dict:
    """Audit the stored request, not the age of a read-only replay.

    A closed attempt may still receive an independent receipt. The
    reservation must be provably inside that attempt. Never rewrite a
    creation clock or accept a receipt predating the reservation.
    """
    return _snapshot(db, request_id)[0]


def _snapshot(db: sqlite3.Connection, request_id: str) -> tuple[dict, tuple]:
    """Bind the row, attempt window and any legacy proof across the ACK."""
    if not db.in_transaction:
        raise ContractError("request audit requires a consistent transaction")
    request_id = _text(request_id)
    # Reject corrupt time storage in SQL before SQLite attempts to decode
    # a non-integer field as text. lookup() itself stays a raw diagnostic.
    summary = db.execute(
        "SELECT a.task_id,a.started_ms,a.ended_ms,a.status "
        "FROM requests r JOIN attempts a USING(attempt_id) "
        "WHERE r.request_id=? AND typeof(r.created_ms)='integer' "
        "AND typeof(r.updated_ms)='integer' AND typeof(a.started_ms)='integer' "
        "AND a.started_ms>=0 "
        "AND ((a.status='OPEN' AND a.ended_ms IS NULL) OR "
        "(a.status IN ('SUCCEEDED','FAILED','CANCELLED','UNKNOWN') "
        "AND typeof(a.ended_ms)='integer' AND a.ended_ms>=a.started_ms))",
        (request_id,),
    ).fetchone()
    if summary is None:
        raise ConflictError("missing request or invalid attempt window")
    row = lookup(db, request_id)
    if row is None:
        raise ConflictError("unknown request")
    created, updated = row["created_ms"], row["updated_ms"]
    status, result = row["status"], row["result_digest"]
    if (type(created) is not int or type(updated) is not int
            or not 0 <= created <= updated < 2**63
            or type(row["action"]) is not str or not row["action"]
            or type(row["attempt_id"]) is not str or not row["attempt_id"]
            or type(row["input_digest"]) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", row["input_digest"])
            or not ((status == "INTENT" and result is None)
                    or (status == "ACKNOWLEDGED" and type(result) is str
                        and re.fullmatch(r"[a-f0-9]{64}", result)))):
        raise ConflictError("invalid stored request")
    task_id, started, ended, _ = summary
    proof = ()
    reserved = created
    # The R6 send ledger can have a zero creation origin before the
    # attempt. Only its independently journaled reservation can supply
    # the clock in this case. All other actions, including ISSUE, use
    # the request's creation clock unconditionally.
    if row["action"] == "send" and created == 0 and started > 0:
        proof = _legacy_reservation(db, task_id, row, started)
        reserved = proof[1].at_ms
    if (not started <= reserved <= updated
            or (ended is not None and reserved > ended)
            or (status == "INTENT" and reserved != updated)):
        raise ConflictError("invalid reservation clock")
    return row, (tuple(summary), proof)


def reserve(
    db: sqlite3.Connection, attempt_id: str, action: str, input_digest: str, now_ms: int
) -> tuple[str, bool]:
    """Record an INTENT or return the original key without granting a retry."""
    _require_transaction(db, now_ms)
    attempt_id = _text(attempt_id)
    action = _text(action)
    input_digest = _digest(input_digest)

    # Read before allocating an ID. A014 serializes writers; the A012 unique
    # constraint on (attempt_id, action) also prevents a second durable intent.
    row = db.execute(
        "SELECT request_id FROM requests "
        "WHERE attempt_id = ? AND action = ?",
        (attempt_id, action),
    ).fetchone()
    if row is not None:
        saved = audit_request(db, row[0])
        if (saved["attempt_id"] != attempt_id or saved["action"] != action
                or saved["input_digest"] != input_digest):
            raise ConflictError("action already reserved with different inputs")
        return row[0], False

    # An old reservation may still be reconciled after its attempt closes.
    # A fresh INTENT requires a consistent open attempt already in progress.
    # Check the stored type and bounds in the same statement as the insert.
    request_id = new_id()
    inserted = db.execute(
        "INSERT INTO requests "
        "(request_id, attempt_id, action, input_digest, status, result_digest, "
        "created_ms, updated_ms) "
        "SELECT ?, attempt_id, ?, ?, 'INTENT', NULL, ?, ? FROM attempts "
        "WHERE attempt_id = ? AND status = 'OPEN' AND ended_ms IS NULL "
        "AND typeof(started_ms) = 'integer' AND started_ms BETWEEN 0 AND ?",
        (request_id, action, input_digest, now_ms, now_ms, attempt_id, now_ms),
    )
    if _affected(inserted) != 1:
        raise ConflictError("cannot reserve without a valid open attempt that has started")
    if audit_request(db, request_id) != {
        "request_id": request_id, "attempt_id": attempt_id, "action": action,
        "input_digest": input_digest, "status": "INTENT", "result_digest": None,
        "created_ms": now_ms, "updated_ms": now_ms,
    }:
        raise ConflictError("reservation changed before publication")
    return request_id, True


def acknowledge(
    db: sqlite3.Connection,
    request_id: str,
    input_digest: str,
    result_digest: str,
    now_ms: int,
) -> None:
    """Bind the first matching receipt. Identical replays leave all fields intact."""
    _require_transaction(db, now_ms)
    request_id = _text(request_id)
    input_digest = _digest(input_digest)
    result_digest = _digest(result_digest)

    # A replay is read-only, even when its timestamp predates the intent.
    original, evidence = _snapshot(db, request_id)
    if original["input_digest"] != input_digest:
        raise ConflictError("receipt conflicts with the stored request")
    if original["status"] == "ACKNOWLEDGED":
        if original["result_digest"] == result_digest:
            return
        raise ConflictError("receipt conflicts with the stored request")
    created_ms = original["created_ms"]
    if original["updated_ms"] > now_ms:
        raise ConflictError("receipt predates its request intent")

    # The write itself still verifies the exact input and eligible stored time.
    updated = db.execute(
        "UPDATE requests SET status = 'ACKNOWLEDGED', result_digest = ?, updated_ms = ? "
        "WHERE request_id = ? AND input_digest = ? AND status = 'INTENT' "
        "AND result_digest IS NULL AND typeof(created_ms) = 'integer' "
        "AND typeof(updated_ms) = 'integer' AND created_ms=? AND updated_ms=? "
        "AND attempt_id=? AND action=?",
        (result_digest, now_ms, request_id, input_digest, created_ms,
         original["updated_ms"], original["attempt_id"], original["action"]),
    )
    expected = {
        **original, "status": "ACKNOWLEDGED", "result_digest": result_digest, "updated_ms": now_ms,
    }
    if _affected(updated) != 1 or _snapshot(db, request_id) != (expected, evidence):
        raise ConflictError("receipt conflicts with the stored request")


def lookup(db: sqlite3.Connection, request_id: str) -> dict | None:
    """Return a detached snapshot, or None when no request exists."""
    request_id = _text(request_id)
    cursor = db.execute(
        "SELECT request_id, attempt_id, action, input_digest, status, result_digest, "
        "created_ms, updated_ms FROM requests WHERE request_id = ?",
        (request_id,),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return {col[0]: value for col, value in zip(cursor.description, row, strict=True)}
