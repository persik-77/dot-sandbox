"""Version-one Autopilot storage. Transaction and migration policy live elsewhere."""

import sqlite3
from pathlib import Path

from autopilot.contracts import ContractError


SCHEMA_VERSION = 1

# Plain INTEGER affinity alone would admit non-numeric TEXT and fractional REAL
# values. Check the stored type as well; do not require SQLite's STRICT extension.
DDL: tuple[str, ...] = (
    """CREATE TABLE tasks (
        task_id TEXT NOT NULL PRIMARY KEY,
        project TEXT NOT NULL,
        state TEXT NOT NULL,
        version INTEGER NOT NULL CHECK (typeof(version) = 'integer' AND version >= 0),
        created_ms INTEGER NOT NULL CHECK (typeof(created_ms) = 'integer'),
        updated_ms INTEGER NOT NULL CHECK (typeof(updated_ms) = 'integer'),
        config_json TEXT NOT NULL
    )""",
    """CREATE TABLE stages (
        task_id TEXT NOT NULL REFERENCES tasks(task_id),
        stage_id TEXT NOT NULL,
        spec_json TEXT NOT NULL,
        PRIMARY KEY (task_id, stage_id)
    )""",
    """CREATE TABLE attempts (
        attempt_id TEXT NOT NULL PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(task_id),
        stage_id TEXT NOT NULL,
        number INTEGER NOT NULL CHECK (typeof(number) = 'integer' AND number > 0),
        status TEXT NOT NULL,
        binding_json TEXT NOT NULL,
        started_ms INTEGER NOT NULL CHECK (typeof(started_ms) = 'integer'),
        ended_ms INTEGER CHECK (ended_ms IS NULL OR typeof(ended_ms) = 'integer'),
        FOREIGN KEY (task_id, stage_id) REFERENCES stages(task_id, stage_id),
        UNIQUE (task_id, stage_id, number)
    )""",
    """CREATE TABLE events (
        task_id TEXT NOT NULL REFERENCES tasks(task_id),
        seq INTEGER NOT NULL CHECK (typeof(seq) = 'integer' AND seq >= 0),
        kind TEXT NOT NULL,
        at_ms INTEGER NOT NULL CHECK (typeof(at_ms) = 'integer'),
        payload_json TEXT NOT NULL,
        PRIMARY KEY (task_id, seq)
    )""",
    """CREATE TABLE budgets (
        task_id TEXT NOT NULL REFERENCES tasks(task_id),
        metric TEXT NOT NULL,
        limit_value INTEGER NOT NULL
            CHECK (typeof(limit_value) = 'integer' AND limit_value >= 0),
        used_value INTEGER CHECK (
            used_value IS NULL OR (typeof(used_value) = 'integer' AND used_value >= 0)
        ),
        PRIMARY KEY (task_id, metric)
    )""",
    """CREATE TABLE requests (
        request_id TEXT NOT NULL PRIMARY KEY,
        attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
        action TEXT NOT NULL,
        input_digest TEXT NOT NULL,
        status TEXT NOT NULL,
        result_digest TEXT,
        created_ms INTEGER NOT NULL CHECK (typeof(created_ms) = 'integer'),
        updated_ms INTEGER NOT NULL CHECK (typeof(updated_ms) = 'integer'),
        UNIQUE (attempt_id, action)
    )""",
    """CREATE TABLE owners (
        task_id TEXT NOT NULL PRIMARY KEY REFERENCES tasks(task_id),
        owner_id TEXT NOT NULL,
        generation INTEGER NOT NULL
            CHECK (typeof(generation) = 'integer' AND generation > 0),
        chat_key TEXT UNIQUE,
        workspace_key TEXT UNIQUE,
        expires_ms INTEGER NOT NULL CHECK (typeof(expires_ms) = 'integer')
    )""",
    """CREATE TABLE artifacts (
        attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
        name TEXT NOT NULL,
        digest TEXT NOT NULL,
        path TEXT NOT NULL,
        PRIMARY KEY (attempt_id, name)
    )""",
    """CREATE TABLE decisions (
        task_id TEXT NOT NULL REFERENCES tasks(task_id),
        decision_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        binding_digest TEXT NOT NULL,
        outcome TEXT NOT NULL,
        at_ms INTEGER NOT NULL CHECK (typeof(at_ms) = 'integer'),
        PRIMARY KEY (task_id, decision_id)
    )""",
)


_FILE_JOURNAL_MODES = frozenset({"delete", "truncate", "persist", "wal"})


def connect(path: Path) -> sqlite3.Connection:
    """Open and verify a SQLite connection without applying any migration."""
    db = sqlite3.connect(path, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        if db.row_factory is not sqlite3.Row:
            raise ContractError("SQLite row_factory must be sqlite3.Row")
        if db.isolation_level is not None or db.in_transaction:
            raise ContractError("SQLite explicit transaction control is required")

        db.execute("PRAGMA busy_timeout = 5000")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA main.synchronous = FULL")
        for pragma, expected in (
            ("busy_timeout", 5000),
            ("foreign_keys", 1),
            ("main.synchronous", 2),
        ):
            actual = db.execute(f"PRAGMA {pragma}").fetchone()
            if actual is None or actual[0] != expected:
                raise ContractError(f"SQLite did not enable the required {pragma} setting")

        # Never silently change journal mode. OFF has no rollback journal;
        # MEMORY does not provide crash recovery for a file-backed database.
        row = db.execute("PRAGMA main.journal_mode").fetchone()
        mode = row[0].lower() if row is not None and isinstance(row[0], str) else None
        in_memory = str(path) == ":memory:" and mode == "memory"
        if mode not in _FILE_JOURNAL_MODES and not in_memory:
            raise ContractError("SQLite journal_mode must support durable rollback")
    except BaseException:
        db.close()
        raise
    return db


def create_schema(db: sqlite3.Connection) -> None:
    """Install v1 in the caller's transaction; the caller commits or rolls back."""
    if not db.in_transaction:
        raise ContractError("create_schema requires an active transaction")
    for statement in DDL:
        db.execute(statement)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
