"""Atomic migration of the dedicated Autopilot database (contract AP100-W2)."""

import sqlite3
from contextlib import closing

import autopilot.db_schema as schema
from autopilot.contracts import ContractError


_DURABLE_JOURNAL_MODES = frozenset({"delete", "truncate", "persist", "wal"})


def schema_version(db: sqlite3.Connection) -> int:
    """Read the persisted application version, even if unsupported, without DDL."""
    return db.execute("PRAGMA main.user_version").fetchone()[0]


def _require_safe_connection(db: sqlite3.Connection) -> None:
    # Connections may be supplied directly, or changed after A012.connect().
    # Reject unsafe settings; do not silently repair them in the migration.
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()
    if foreign_keys is None or foreign_keys[0] != 1:
        raise ContractError("migration requires foreign_keys=ON")

    checks_ignored = db.execute("PRAGMA ignore_check_constraints").fetchone()
    if checks_ignored is None or checks_ignored[0] != 0:
        raise ContractError("migration requires enforced CHECK constraints")

    synchronous = db.execute("PRAGMA main.synchronous").fetchone()
    if synchronous is None or synchronous[0] not in (2, 3):  # FULL or EXTRA
        raise ContractError("migration requires synchronous=FULL or EXTRA")

    journal_mode = db.execute("PRAGMA main.journal_mode").fetchone()
    if journal_mode is None or not isinstance(journal_mode[0], str):
        raise ContractError("migration could not determine the main rollback journal mode")
    mode = journal_mode[0].lower()
    if mode in _DURABLE_JOURNAL_MODES:
        return
    if mode == "memory":
        # An unnamed main (e.g. :memory:) has no durable file to recover.
        # It can still roll back in memory; a named file must survive a crash.
        for _, name, filename in db.execute("PRAGMA database_list"):
            if name == "main" and filename == "":
                return
    raise ContractError("migration requires rollback journaling, durable for file-backed main")


def _require_expected_application_id(db: sqlite3.Connection) -> None:
    # A012 does not stamp an application ID. A nonzero ID signals a
    # foreign database even if user_version and the whole catalog match.
    application_id = db.execute("PRAGMA main.application_id").fetchone()
    if application_id is None or application_id[0] != 0:
        raise ContractError("Autopilot database application_id must be 0")


def _catalog(db: sqlite3.Connection) -> tuple:
    # Ignore physical page placement and SQLite's optional ANALYZE statistics.
    # Include autoindexes, views and triggers; matching column names alone would
    # not attest to CHECK, UNIQUE, FK, default and conflict clauses.
    rows = db.execute(
        "SELECT type, name, tbl_name, sql FROM main.sqlite_schema "
        "WHERE NOT (type = 'table' AND name IN "
        "('sqlite_stat1', 'sqlite_stat2', 'sqlite_stat3', 'sqlite_stat4')) "
        "ORDER BY type, name"
    )
    return tuple(tuple(row) for row in rows)


def _validate_v1(db: sqlite3.Connection) -> None:
    if schema_version(db) != 1:
        raise ContractError("migration did not stamp Autopilot version 1")
    _require_expected_application_id(db)

    # Use only the trusted schema module's statements, never SQL from the
    # candidate catalog. SQLite itself normalizes CREATE statements. Fail closed
    # on noncanonical definitions, even if superficially similar to v1.
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as reference:
        for statement in schema.DDL:
            reference.execute(statement)
        expected = _catalog(reference)
    if not expected or _catalog(db) != expected:
        raise ContractError("unrecognized Autopilot v1 schema")

    # integrity_check also checks constraints and index consistency, but it
    # deliberately omits foreign keys. Do not copy row data into diagnostics.
    result = db.execute("PRAGMA main.integrity_check(1)").fetchone()
    if result is None or result[0] != "ok":
        raise ContractError("Autopilot database failed integrity check")
    if db.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
        raise ContractError("Autopilot database contains orphaned records")


def migrate(db: sqlite3.Connection, target: int = 1) -> None:
    """Install v1 on empty main or validate existing v1 under a writer lock.

    Version 0 denotes an uninitialized database, not an installable schema.
    Caller transactions are never adopted. SQLite errors (including contention)
    propagate so callers can distinguish operational failures from rejections.
    """
    if type(target) is not int:
        raise ContractError("target must be an integer schema version")
    if db.in_transaction:
        raise ContractError("migration requires its own transaction")

    # Decide only after acquiring the lock: a peer may have just migrated.
    # Keep BEGIN outside the handler so a failed BEGIN owns nothing to roll back.
    db.execute("BEGIN IMMEDIATE")
    try:
        # Even a v1 no-op is an entry point for using the database. Validate
        # safety on the current connection before accepting either version.
        _require_safe_connection(db)
        current = schema_version(db)
        if current not in (0, 1):
            raise ContractError("unsupported database version")
        if target < current:
            raise ContractError("schema downgrade is not supported")
        if target != 1 or schema.SCHEMA_VERSION != 1:
            raise ContractError("only migration to version 1 is supported")

        if current == 0:
            _require_expected_application_id(db)
            if db.execute("SELECT 1 FROM main.sqlite_schema LIMIT 1").fetchone() is not None:
                raise ContractError("refusing to adopt a nonempty unversioned database")
            schema.create_schema(db)

        _validate_v1(db)
        db.execute("COMMIT")
    except BaseException:
        # COMMIT may itself fail, or SQLite may already have rolled back.
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
