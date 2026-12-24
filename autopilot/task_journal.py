"""SQLite transaction and per-task journal authority for Autopilot.

The coordinator must journal only vetted metadata, never request text,
credentials, raw output, or arbitrary executor-controlled fields. The
private names filter is a backstop, not a way to sanitize untrusted text.
This module owns no schema creation, migration, or external effects.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from autopilot.contracts import (
    CheckStatus, ConflictError, ContractError, Event, Fence, PolicyError, State, canonical_json,
)
from autopilot.transitions import validate_transition
from autopilot.task_ownership import assert_fence


# Mirror core.NAME without importing host-specific utilities into the journal.
_PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_MAX_INT = (1 << 63) - 1
_ATTEMPT_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_PRIVATE_SUFFIXES = (
    "prompt", "prompts", "output", "stdout", "stderr", "secret", "secrets",
    "password", "passwd", "credential", "credentials", "token", "authorization",
    "apikey", "accesskey", "privatekey", "cookie", "cookies", "agentresponse", "bearer",
)
_STATE_EVENT_KINDS = frozenset({"CREATED", "STATE_CHANGED"})
_BOOLEAN_RECOVERY_FACTS = frozenset({
    "cancelled", "approval_required", "approved", "review_required", "reviewed",
    "writers_stopped", "frozen", "binding_current", "source_unchanged", "scope_valid",
    "protected_unchanged", "suite_valid", "replay_passed", "artifacts_valid", "all_stages_done",
    "reconciled", "resume_existing_attempt", "retry_authorized", "next_stage_ready",
})
_OTHER_RECOVERY_FACTS = frozenset({"recovery_origin", "required_checks", "results"})
_RECONCILIATION_FIELDS = frozenset({
    "owner_id", "generation", "expires_ms", "writers_stopped", "reconciled",
})


_RECOVERY_CHAIN = frozenset({State.RECOVERING, State.PAUSED, State.NEEDS_INPUT})
_PRODUCTIVE_RECOVERY_TARGETS = frozenset({
    State.ANALYZING, State.PLANNING, State.PREPARING, State.VERIFYING,
    State.APPROVAL_REQUIRED, State.REVIEW_REQUIRED,
})
# Storage replay recognizes only the structural W2 graph. The public A011
# dictionary is diagnostic and may already have been replaced before import.
# A011.validate_transition alone decides the permissions of a new edge.
_TERMINAL = frozenset({State.COMPLETED, State.FAILED, State.CANCELLED})
_ACTIVE = frozenset({
    State.CREATED, State.ANALYZING, State.PLANNING, State.PREPARING, State.RUNNING, State.VERIFYING,
})
_JOURNAL_EDGES = frozenset({
    (State.CREATED, State.ANALYZING),
    (State.ANALYZING, State.PLANNING),
    (State.PLANNING, State.APPROVAL_REQUIRED),
    (State.PLANNING, State.PREPARING),
    (State.APPROVAL_REQUIRED, State.PREPARING),
    (State.PREPARING, State.RUNNING),
    (State.RUNNING, State.VERIFYING),
    (State.VERIFYING, State.PREPARING),
    (State.VERIFYING, State.REVIEW_REQUIRED),
    (State.VERIFYING, State.COMPLETED),
    (State.REVIEW_REQUIRED, State.PREPARING),
    (State.REVIEW_REQUIRED, State.COMPLETED),
    (State.PAUSED, State.RECOVERING),
    (State.NEEDS_INPUT, State.RECOVERING),
}) | frozenset(
    (source, target)
    for source in State if source not in _TERMINAL
    for target in (State.FAILED, State.CANCELLED)
) | frozenset(
    (source, target) for source in _ACTIVE for target in _RECOVERY_CHAIN
) | frozenset(
    (State.RECOVERING, target)
    for target in _PRODUCTIVE_RECOVERY_TARGETS | {State.PAUSED, State.NEEDS_INPUT}
)


@dataclass(frozen=True, slots=True)
class _Journal:
    state: State
    version: int
    next_seq: int
    recovery_origin: State | None
    attempt_before_recovery: str | None
    attempt_opened_during_recovery: bool
    events: list[Event]


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ContractError(f"{field} must be a nonempty string")
    identifier = str.__str__(value)
    if not identifier:
        raise ContractError(f"{field} must be a nonempty string")
    try:
        identifier.encode("utf-8")
    except UnicodeError:
        raise ContractError(f"invalid text for {field}") from None
    return identifier


def _integer(value: int, field: str) -> None:
    if type(value) is not int or not 0 <= value <= _MAX_INT:
        raise ContractError(f"{field} must be a nonnegative SQLite integer")


def _encode(value: Mapping) -> str:
    if not isinstance(value, Mapping):
        raise ContractError("expected an object")
    # Hand A009 the original mapping so it can reject duplicate items.
    return canonical_json(value)


def _check_metadata(value: object) -> None:
    """Reject obvious sensitive names; this cannot vet arbitrary text."""
    if isinstance(value, dict):
        for key, item in value.items():
            field = re.sub("[^a-z0-9]", "", key.casefold())
            field = re.sub(r"(?:raw|text|contents?|body|data|value|header)$", "", field)
            if field.endswith(_PRIVATE_SUFFIXES):
                raise PolicyError("private content is not journal metadata")
            _check_metadata(item)
    elif isinstance(value, list):
        for item in value:
            _check_metadata(item)


def _parse_pairs(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("duplicate field in journal payload")
        result[key] = value
    return result


def _reject_number(_: str) -> None:
    raise ContractError("non-integer number in journal payload")


def _decode_payload(encoded: str) -> dict:
    if type(encoded) is not str:
        raise ContractError("invalid journal payload")
    try:
        payload = json.loads(
            encoded, object_pairs_hook=_parse_pairs,
            parse_float=_reject_number, parse_constant=_reject_number,
        )
    except ContractError:
        raise
    except (ValueError, RecursionError):
        raise ContractError("invalid journal payload") from None
    if type(payload) is not dict:
        raise ContractError("invalid journal payload")

    # Parsing alone accepts escaped lone surrogates. Apply A009's whole-tree
    # value contract even on replay without Event construction, and on stored
    # bindings. Discard the rendering: existing JSON need not be key-sorted.
    try:
        canonical_json(payload)
    except (ValueError, RecursionError):
        raise ContractError("journal payload outside the supported canonical value or work domain") from None
    return payload


def _sqlite_encoding(db: sqlite3.Connection) -> str:
    row = db.execute("PRAGMA main.encoding").fetchone()
    name = None if row is None else row[0]
    if type(name) is bytes:
        try:
            name = name.decode("ascii")
        except UnicodeError:
            raise ContractError("invalid SQLite journal encoding") from None
    if type(name) is str:
        codec = {"utf-8": "utf-8", "utf-16le": "utf-16-le", "utf-16be": "utf-16-be"}.get(
            name.lower(),
        )
        if codec is not None:
            return codec
    raise ContractError("invalid SQLite journal encoding")


def _storage_type(value: object, expected: str) -> bool:
    if type(value) is bytes:
        return value == expected.encode("ascii")
    return type(value) is str and value == expected


def _stored_text(storage: object, raw: object, encoding: str, field: str) -> str:
    # CAST alone would make a BLOB with valid bytes look like a TEXT value.
    if not _storage_type(storage, "text") or type(raw) is not bytes:
        raise ContractError(f"invalid SQLite TEXT for {field}")
    try:
        return raw.decode(encoding, errors="strict")
    except UnicodeError:
        raise ContractError(f"unreadable SQLite TEXT for {field}") from None


def _journal_state(value: object) -> State:
    if type(value) is not str:
        raise ContractError("invalid state journal states")
    try:
        return State(value)
    except ValueError:
        raise ContractError("invalid state journal states") from None


def _state_event(payload: dict) -> tuple[State, State, int]:
    if set(payload) != {"from", "to", "version"}:
        raise ContractError("invalid state journal fields")
    old, new = _journal_state(payload["from"]), _journal_state(payload["to"])
    version = payload["version"]
    _integer(version, "state journal version")
    if version == 0 or old is new:
        raise ContractError("invalid edge or version in state journal")
    return old, new, version


def _reconciliation_payload(payload: dict) -> None:
    if set(payload) != _RECONCILIATION_FIELDS:
        raise ContractError("invalid owner reconciliation fields")
    _identifier(payload["owner_id"], "owner_id")
    _integer(payload["generation"], "generation")
    _integer(payload["expires_ms"], "expires_ms")
    if payload["generation"] == 0 or payload["expires_ms"] == 0:
        raise ContractError("invalid owner reconciliation generation or expiry")
    if payload["writers_stopped"] is not True or payload["reconciled"] is not True:
        raise ContractError("owner reconciliation requires explicit positive proofs")


def _opened_attempt(payload: dict) -> str:
    if set(payload) != {"attempt_id"}:
        raise ContractError("invalid ATTEMPT_OPENED fields")
    identifier = payload["attempt_id"]
    if type(identifier) is not str or not _ATTEMPT_ID.fullmatch(identifier):
        raise ContractError("invalid ATTEMPT_OPENED attempt_id")
    return identifier


def _validate_event_payload(kind: str, payload: dict) -> tuple[State, State, int] | None:
    if kind == "CREATED":
        if payload:
            raise ContractError("CREATED payload must be empty")
    elif kind == "STATE_CHANGED":
        return _state_event(payload)
    elif kind == "OWNER_RECONCILED":
        _reconciliation_payload(payload)
    elif kind == "ATTEMPT_OPENED":
        _opened_attempt(payload)
    else:
        _check_metadata(payload)
    return None


def _event_payload(kind: str, value: Mapping) -> tuple[str, dict]:
    encoded = _encode(value)
    payload = _decode_payload(encoded)
    _validate_event_payload(kind, payload)
    return encoded, payload


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Own a writer reservation including commit; never end a caller's tx."""
    if db.in_transaction:
        raise ConflictError("nested transaction")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        # COMMIT may itself fail, e.g. for deferred foreign keys. A trigger
        # using RAISE(ROLLBACK), on the other hand, has already rolled back.
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _affected(cursor: sqlite3.Cursor) -> bool:
    # count_changes can give DML its own result row. The count is final only
    # after that statement is exhausted, and is not the row's mere presence.
    if cursor.description is not None:
        cursor.fetchall()
    return cursor.rowcount == 1


def _insert_event(
    db: sqlite3.Connection, task_id: str, seq: int | None, kind: str,
    payload: Mapping, now_ms: int,
) -> Event:
    encoded, snapshot = _event_payload(kind, payload)
    if seq is None:
        journal = _read_journal(db, task_id)
        if journal is None:
            raise ConflictError("unknown task")
        seq = journal.next_seq
    _integer(seq, "event sequence")
    inserted = db.execute(
        "INSERT INTO events (task_id, seq, kind, at_ms, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (task_id, seq, kind, now_ms, encoded),
    )
    if not _affected(inserted):
        raise ConflictError("journal insert was ignored")
    return Event(task_id=task_id, seq=seq, kind=kind, at_ms=now_ms, payload=snapshot)


def _recovery_edge(origin: State | None, target: State) -> State:
    """Check what can be reconstructed without reassuming dynamic proofs."""
    if origin is None or (origin is not target and (origin, target) not in _JOURNAL_EDGES):
        raise ContractError("recovery exit incompatible with state journal origin")
    return origin


def _read_journal(
    db: sqlite3.Connection, task_id: str, *, collect: bool = False,
) -> _Journal | None:
    """Replay one SQLite statement snapshot; never trust the task row alone."""
    encoding = _sqlite_encoding(db)
    rows = db.execute(
        "SELECT typeof(t.state), CAST(t.state AS BLOB), "
        "CASE WHEN typeof(t.version) = 'integer' THEN t.version END, "
        "e.seq IS NULL, CASE WHEN typeof(e.seq) = 'integer' THEN e.seq END, "
        "typeof(e.kind), CAST(e.kind AS BLOB), "
        "CASE WHEN typeof(e.at_ms) = 'integer' THEN e.at_ms END, "
        "typeof(e.payload_json), CAST(e.payload_json AS BLOB) "
        "FROM tasks AS t LEFT JOIN events AS e ON e.task_id = t.task_id "
        "WHERE t.task_id = ? ORDER BY e.seq", (task_id,),
    )
    current = State.CREATED
    version = 0
    origin = None
    preparation_opening = None
    opened_attempts = set()
    attempt_opened_during_recovery = False
    next_seq = 1
    events = []
    for row in rows:
        (
            state_type, state_bytes, stored_version, seq_absent, seq, kind_type,
            kind_bytes, at_ms, payload_type, payload_bytes,
        ) = row
        if seq_absent:
            raise ContractError("missing initial CREATED event")
        if type(seq) is not int or seq != next_seq:
            raise ContractError("non-contiguous journal")
        kind = _stored_text(kind_type, kind_bytes, encoding, "journal event kind")
        if not kind:
            raise ContractError("invalid journal event kind")
        if (kind == "CREATED") != (seq == 1):
            raise ContractError("invalid initial CREATED event")
        _integer(at_ms, "journal event time")
        encoded = _stored_text(payload_type, payload_bytes, encoding, "journal payload")
        payload = _decode_payload(encoded)
        change = _validate_event_payload(kind, payload)
        if kind == "ATTEMPT_OPENED":
            attempt_id = payload["attempt_id"]
            # A repeated record is audit history, not a new attempt in this phase.
            if current is State.PREPARING and attempt_id not in opened_attempts:
                preparation_opening = attempt_id
            elif current in _RECOVERY_CHAIN:
                attempt_opened_during_recovery = True
            opened_attempts.add(attempt_id)
        if change is not None:
            old, new, event_version = change
            if (old, new) not in _JOURNAL_EDGES:
                raise ContractError("invalid historical edge in state journal")
            if old is not current or event_version != version + 1:
                raise ContractError("discontinuous state journal")
            if current is State.RECOVERING and new in _PRODUCTIVE_RECOVERY_TARGETS:
                # The event proves the phase path, not old approvals/retry facts.
                _recovery_edge(origin, new)
                if origin is State.PREPARING and new is State.PREPARING:
                    # Only replay provable facts, without requiring the old
                    # attempt to still be OPEN after the historical resume.
                    if preparation_opening is None or attempt_opened_during_recovery:
                        raise ContractError("state journal preparation resume lacks a stable prior opening")
            if new not in _RECOVERY_CHAIN:
                # An opening belongs to one preparation, in journal order.
                # Only a verified return to that same phase can carry it on.
                if new is not State.PREPARING or origin is not State.PREPARING:
                    preparation_opening = None
                origin = None
                attempt_opened_during_recovery = False
            elif current not in _RECOVERY_CHAIN:
                origin = current
                attempt_opened_during_recovery = False
            current, version = new, event_version
        if collect:
            events.append(Event(task_id=task_id, seq=seq, kind=kind, at_ms=at_ms, payload=payload))
        next_seq += 1
    if next_seq == 1:
        return None
    stored_state = _journal_state(_stored_text(state_type, state_bytes, encoding, "journal state"))
    if type(stored_version) is not int or stored_version != version or stored_state is not current:
        raise ContractError("state journal does not match task state and version")
    return _Journal(
        current, version, next_seq, origin,
        preparation_opening if origin is State.PREPARING else None,
        attempt_opened_during_recovery, events,
    )


def _fact_key(raw: object) -> str:
    if not isinstance(raw, str):
        raise ContractError("recovery facts need string keys")
    return str.__str__(raw)


def _fact_keys(keys: Iterator, size: int) -> dict:
    key_map = {}
    for raw in keys:
        key = _fact_key(raw)
        if key in key_map:
            raise ContractError("duplicate recovery fact key")
        if len(key_map) >= size:
            raise ContractError("inconsistent recovery fact keys or length")
        key_map[key] = raw
    return key_map


def _check_id(value: object) -> str:
    if not isinstance(value, str):
        raise ContractError("inconsistent recovery fact values: expected a check ID")
    exact = str.__str__(value)
    if not exact.strip():
        raise ContractError("inconsistent recovery fact values: empty check ID")
    return exact


def _proof_field(container: str, key: str) -> str:
    if container == "results":
        _check_id(key)
        return "status"
    if key in _BOOLEAN_RECOVERY_FACTS:
        return "resume-flag" if key == "resume_existing_attempt" else "flag"
    if key in _OTHER_RECOVERY_FACTS:
        return key
    raise ContractError("unsupported recovery fact")


def _proof_map(value: Mapping, kind: str) -> tuple[dict, tuple]:
    size = len(value)
    if kind == "facts" and size > len(_BOOLEAN_RECOVERY_FACTS) + len(_OTHER_RECOVERY_FACTS):
        raise ContractError("unsupported recovery facts")
    enumerated = _fact_keys(iter(value), size)
    declared = _fact_keys(iter(value.keys()), size)
    if len(enumerated) != size or declared.keys() != enumerated.keys():
        raise ContractError("inconsistent recovery fact keys or length")
    # Reject unsupported fields before requesting or traversing their values.
    fields = {key: _proof_field(kind, key) for key in enumerated}
    pairs = {}
    for raw, paired in value.items():
        key = _fact_key(raw)
        if key in pairs or key not in fields:
            raise ContractError("duplicate or synthesized recovery fact")
        exact, fingerprint = _proof_snapshot(paired, fields[key])
        pairs[key] = (raw, exact, fingerprint)
    if pairs.keys() != enumerated.keys():
        raise ContractError("missing recovery facts in items")
    result, signatures = {}, {}
    for key, enumerated_key in enumerated.items():
        pair_key, exact, paired = pairs[key]
        read = set()
        for original in (enumerated_key, declared[key], pair_key):
            key_identity = id(original)
            if key_identity in read:
                continue
            read.add(key_identity)
            _, indexed = _proof_snapshot(value[original], fields[key])
            if indexed != paired:
                raise ContractError("inconsistent recovery fact values")
        result[key] = exact
        signatures[key] = paired
    return result, (kind, tuple(sorted(signatures.items())))


def _proof_snapshot(value: object, kind: str) -> tuple[object, tuple]:
    """Capture only the finite recovery grammar, not arbitrary nesting."""
    if kind in ("facts", "results"):
        if not isinstance(value, Mapping):
            raise ContractError("inconsistent recovery fact values: expected Mapping")
        return _proof_map(value, kind)
    if kind in ("flag", "resume-flag"):
        if type(value) is not bool:
            if kind == "resume-flag":
                raise ContractError("resuming preparation requires explicit confirmation as bool")
            raise ContractError("inconsistent recovery fact values: expected bool")
        return value, ("bool", value)
    if kind == "recovery_origin":
        if type(value) is not State:
            raise ContractError("inconsistent recovery fact values: recovery_origin must be State")
        return value, ("state", value.value)
    if kind == "status":
        if type(value) is not CheckStatus:
            raise ContractError("inconsistent recovery fact values: expected CheckStatus")
        return value, ("check-status", value.value)
    if kind == "required_checks":
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray, memoryview)):
            raise ContractError("inconsistent recovery fact values: expected check sequence")
        size = len(value)
        seen = []
        for item in value:
            if len(seen) >= size:
                raise ContractError("inconsistent recovery fact sequence length")
            seen.append(_check_id(item))
        if len(seen) != size:
            raise ContractError("inconsistent recovery fact sequence length")
        for index, key in enumerate(seen):
            if _check_id(value[index]) != key:
                raise ContractError("inconsistent recovery fact sequence values")
        exact = tuple(seen)
        return exact, ("check-ids", exact)
    raise ContractError("unsupported recovery fact")


def _snapshot_recovery_facts(facts: Mapping) -> dict:
    # Validate the original values and containers before filling in origin.
    # Otherwise copying could turn one of two stories into trusted evidence.
    try:
        snapshot, _ = _proof_snapshot(facts, "facts")
    except ContractError:
        raise
    except Exception:
        raise ContractError("invalid recovery facts mapping") from None
    if type(snapshot) is not dict:
        raise ContractError("recovery facts must be a mapping")
    return snapshot


def _verify_preparation_attempt(
    db: sqlite3.Connection, task_id: str, journal: _Journal, now_ms: int,
) -> None:
    encoding = _sqlite_encoding(db)
    # Count before checking time so an invalid sibling cannot hide another OPEN.
    attempts = db.execute(
        "SELECT typeof(attempt_id), CAST(attempt_id AS BLOB), "
        "typeof(task_id), CAST(task_id AS BLOB), typeof(stage_id), CAST(stage_id AS BLOB), "
        "typeof(status), CAST(status AS BLOB), ended_ms IS NULL, "
        "CASE WHEN typeof(started_ms) = 'integer' THEN started_ms END, "
        "typeof(binding_json), CAST(binding_json AS BLOB) "
        "FROM attempts WHERE task_id = ? AND status = 'OPEN' LIMIT 2", (task_id,),
    ).fetchall()
    if len(attempts) != 1:
        raise ContractError("resuming preparation requires exactly one OPEN attempt")
    (
        attempt_type, attempt_bytes, task_type, task_bytes, stage_type, stage_bytes,
        status_type, status_bytes, no_end, started_ms, binding_type, binding_bytes,
    ) = attempts[0]
    status = _stored_text(status_type, status_bytes, encoding, "OPEN attempt status")
    if status != "OPEN" or not no_end:
        raise ContractError("resuming preparation requires an OPEN attempt with no end time")
    if type(started_ms) is not int or not 0 <= started_ms <= now_ms:
        raise ContractError("resuming preparation requires a valid OPEN attempt start time")
    attempt_id = _stored_text(attempt_type, attempt_bytes, encoding, "OPEN attempt ID")
    stage_id = _stored_text(stage_type, stage_bytes, encoding, "OPEN attempt stage ID")
    if not stage_id:
        raise ContractError("OPEN attempt stage ID must be nonempty")
    stored_task = _stored_text(task_type, task_bytes, encoding, "OPEN attempt task ID")
    if stored_task != task_id:
        raise ContractError("OPEN attempt task does not match task_id")
    if journal.attempt_opened_during_recovery or attempt_id != journal.attempt_before_recovery:
        raise ContractError("resuming preparation requires the same OPEN attempt recorded before recovery")
    try:
        encoded = _stored_text(binding_type, binding_bytes, encoding, "OPEN attempt binding")
        binding = _decode_payload(encoded)
    except ContractError:
        raise ContractError("invalid OPEN attempt binding") from None
    if type(binding.get("attempt_id")) is not str or binding["attempt_id"] != attempt_id:
        raise ContractError("OPEN attempt binding does not match attempt_id")
    for field, stored in (("task_id", task_id), ("stage_id", stage_id)):
        if field in binding and (type(binding[field]) is not str or binding[field] != stored):
            raise ContractError(f"OPEN attempt binding does not match {field}")


def _recovery_facts(
    db: sqlite3.Connection, task_id: str, journal: _Journal, target: State, facts: Mapping,
    now_ms: int,
) -> Mapping:
    if journal.state is not State.RECOVERING or target not in _PRODUCTIVE_RECOVERY_TARGETS:
        return facts
    snapshot = _snapshot_recovery_facts(facts)
    origin = journal.recovery_origin
    if origin is None:
        raise ContractError("recovery origin missing from the state journal")
    if "recovery_origin" in snapshot and snapshot["recovery_origin"] is not origin:
        raise ContractError("recovery_origin contradicts the state journal")
    snapshot["recovery_origin"] = origin
    resume = snapshot.get("resume_existing_attempt")
    if origin is State.PREPARING and target is State.PREPARING:
        if resume is not True:
            raise ContractError("resuming preparation requires explicit confirmation")
        _verify_preparation_attempt(db, task_id, journal, now_ms)
    elif resume is True:
        raise ContractError("resume_existing_attempt applies only to resuming preparation")
    return snapshot


def create_task(
    db: sqlite3.Connection, task_id: str, project: str, config: Mapping, now_ms: int,
) -> None:
    """Persist the task and its first event together, without logging config."""
    task_id = _identifier(task_id, "task_id")
    _integer(now_ms, "now_ms")
    project = _identifier(project, "project")
    if not _PROJECT.fullmatch(project):
        raise ContractError("invalid project name")
    config_json = _encode(config)
    with transaction(db):
        inserted = db.execute(
            "INSERT INTO tasks "
            "(task_id, project, state, version, created_ms, updated_ms, config_json) "
            "VALUES (?, ?, ?, 0, ?, ?, ?) ON CONFLICT(task_id) DO NOTHING",
            (task_id, project, State.CREATED.value, now_ms, now_ms, config_json),
        )
        if not _affected(inserted):
            raise ConflictError("task was not created")
        if db.execute("SELECT 1 FROM events WHERE task_id = ?", (task_id,)).fetchone() is not None:
            raise ContractError("new task unexpectedly has journal history")
        _insert_event(db, task_id, 1, "CREATED", {}, now_ms)


def append_event(
    db: sqlite3.Connection, task_id: str, kind: str, payload: Mapping, now_ms: int,
) -> Event:
    """Append trusted extension metadata within the caller's transaction.

    State events are private to the state operations. OWNER_RECONCILED and
    ATTEMPT_OPENED have closed schemas here; this does not authenticate the
    evidence. For other kinds, callers must define and validate their own schema
    before calling. Unknown kinds are not an ingress for executor data. Other
    state mutations and their journal writes require one caller-owned
    transaction; the caller must propagate append failures to its rollback.
    """
    if not db.in_transaction:
        raise ContractError("append_event requires a transaction")
    task_id = _identifier(task_id, "task_id")
    kind = _identifier(kind, "kind")
    _integer(now_ms, "now_ms")
    if kind in _STATE_EVENT_KINDS:
        raise PolicyError("reserved state event kind")
    return _insert_event(db, task_id, None, kind, payload, now_ms)


def transition(
    db: sqlite3.Connection, fence: Fence, expected_version: int, target: State,
    facts: Mapping, now_ms: int,
) -> int:
    """Compare and swap the fenced state, returning the committed version."""
    with transaction(db):
        return transition_locked(db, fence, expected_version, target, facts, now_ms)


def transition_locked(
    db: sqlite3.Connection, fence: Fence, expected_version: int, target: State,
    facts: Mapping, now_ms: int,
) -> int:
    """Same fenced edge and journal checks in a caller-owned write transaction.

    Only for atomic composition with related local records. The caller must
    propagate failures to transaction() and never act on an uncommitted edge.
    """
    if not db.in_transaction:
        raise ConflictError("state transition requires a transaction")
    if not isinstance(fence, Fence) or not isinstance(target, State):
        raise ContractError("expected a Fence and a State")
    if not isinstance(facts, Mapping):
        raise ContractError("expected transition facts")
    task_id = _identifier(fence.task_id, "task_id")
    owner_id = _identifier(fence.owner_id, "owner_id")
    generation = fence.generation
    _integer(generation, "generation")
    fence = Fence(task_id=task_id, owner_id=owner_id, generation=generation)
    _integer(expected_version, "expected_version")
    _integer(now_ms, "now_ms")
    assert_fence(db, fence, now_ms)
    journal = _read_journal(db, task_id)
    if journal is None or journal.version != expected_version:
        raise ConflictError("unknown task or stale version")
    current = journal.state
    checked_facts = _recovery_facts(db, task_id, journal, target, facts, now_ms)
    validate_transition(current, target, checked_facts)
    version = expected_version + 1
    _integer(version, "version")
    changed = db.execute(
        "UPDATE tasks SET state = ?, version = ?, updated_ms = ? "
        "WHERE task_id = ? AND version = ? AND state = ?",
        (target.value, version, now_ms, task_id, expected_version, current.value),
    )
    if not _affected(changed):
        raise ConflictError("state update lost")
    _insert_event(
        db, task_id, journal.next_seq, "STATE_CHANGED",
        {"from": current.value, "to": target.value, "version": version}, now_ms,
    )
    return version


def history(db: sqlite3.Connection, task_id: str) -> list[Event]:
    """Read one ordered snapshot; raise on inconsistent state or event history."""
    task_id = _identifier(task_id, "task_id")
    loaded = _read_journal(db, task_id, collect=True)
    return [] if loaded is None else loaded.events
