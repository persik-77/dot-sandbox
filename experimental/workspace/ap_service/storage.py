"""SQLite state for the single, local ap_service writer (Python 3.11 stdlib).

JournalWriter owns the lifetime writer lease; SQLite serializes transactions and
enforces state/journal atomicity, not process ownership or external exactly-once.
The dedicated state directory must already exist and must not be shared. This
module never adopts legacy wave/fixture databases, even if they look empty.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from typing import Iterator


APPLICATION_ID = 0x41505356  # APSV, separate from the public envelope version.
SCHEMA_VERSION = 2


class StorageError(RuntimeError):
    """Stable local refusal; it grants no authority to retry external effects."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


# Frozen, service-owned v1. No previous wave/lanes/fixture schema is a v1 source.
_V1 = {
    "service_tasks": """CREATE TABLE service_tasks (
    project_id TEXT NOT NULL CHECK(length(project_id)>0 AND instr(project_id,char(0))=0),
    task_id TEXT NOT NULL CHECK(length(task_id)>0 AND instr(task_id,char(0))=0),
    revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=0),
    snapshot_json TEXT NOT NULL CHECK(typeof(snapshot_json)='text' AND length(snapshot_json)>0),
    PRIMARY KEY(project_id, task_id)
)""",
    "service_events": """CREATE TABLE service_events (
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>0),
    prior_revision INTEGER NOT NULL CHECK(typeof(prior_revision)='integer'
        AND prior_revision=revision-1),
    event_id TEXT NOT NULL CHECK(length(event_id)>0 AND instr(event_id,char(0))=0),
    event_json TEXT NOT NULL CHECK(typeof(event_json)='text' AND length(event_json)>0),
    PRIMARY KEY(project_id, task_id, revision),
    UNIQUE(project_id, task_id, event_id),
    FOREIGN KEY(project_id, task_id) REFERENCES service_tasks(project_id, task_id)
)""",
}

# The deferred head FK rejects a commit that advanced a task without its event,
# while permitting "CAS task, then append event" in one transaction. Revision
# zero is an admitted task with no event and no head.
_V2 = {
    "service_heads": """CREATE TABLE service_heads (
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>0),
    PRIMARY KEY(project_id, task_id),
    FOREIGN KEY(project_id, task_id) REFERENCES service_tasks(project_id, task_id),
    FOREIGN KEY(project_id, task_id, revision)
        REFERENCES service_events(project_id, task_id, revision)
        DEFERRABLE INITIALLY DEFERRED
)""",
    "aps_task_bootstrap": """CREATE TRIGGER aps_task_bootstrap
BEFORE INSERT ON service_tasks WHEN NEW.revision<>0
BEGIN
    SELECT RAISE(ABORT, 'APS_TASK_BOOTSTRAP');
END""",
    "aps_task_cas": """CREATE TRIGGER aps_task_cas
BEFORE UPDATE ON service_tasks
WHEN NEW.project_id<>OLD.project_id OR NEW.task_id<>OLD.task_id OR NEW.revision<>OLD.revision+1
BEGIN
    SELECT RAISE(ABORT, 'APS_TASK_CAS');
END""",
    "aps_task_advance": """CREATE TRIGGER aps_task_advance
AFTER UPDATE ON service_tasks
BEGIN
    INSERT OR REPLACE INTO service_heads(project_id, task_id, revision)
    VALUES(NEW.project_id, NEW.task_id, NEW.revision);
END""",
    "aps_task_no_delete": """CREATE TRIGGER aps_task_no_delete
BEFORE DELETE ON service_tasks
BEGIN
    SELECT RAISE(ABORT, 'APS_TASK_IMMUTABLE_IDENTITY');
END""",
    "aps_event_append": """CREATE TRIGGER aps_event_append
BEFORE INSERT ON service_events
WHEN NOT EXISTS (
    SELECT 1 FROM service_tasks AS t WHERE t.project_id=NEW.project_id
        AND t.task_id=NEW.task_id AND t.revision=NEW.revision
) OR (NEW.prior_revision>0 AND NOT EXISTS (
    SELECT 1 FROM service_events AS e WHERE e.project_id=NEW.project_id
        AND e.task_id=NEW.task_id AND e.revision=NEW.prior_revision
))
BEGIN
    SELECT RAISE(ABORT, 'APS_EVENT_CHAIN');
END""",
    "aps_event_no_update": """CREATE TRIGGER aps_event_no_update
BEFORE UPDATE ON service_events
BEGIN
    SELECT RAISE(ABORT, 'APS_EVENT_IMMUTABLE');
END""",
    "aps_event_no_delete": """CREATE TRIGGER aps_event_no_delete
BEFORE DELETE ON service_events
BEGIN
    SELECT RAISE(ABORT, 'APS_EVENT_IMMUTABLE');
END""",
}


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise StorageError(code)


def _file_info(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _check_file(info: os.stat_result, code: str) -> None:
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1, code)


def _check_header(path: Path, info: os.stat_result) -> None:
    # Validate ownership/identity before allowing an rw open and a possible
    # SQLite hot rollback. Mutable schema versions are verified inside SQLite.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        actual = os.fstat(source.fileno())
        _check_file(actual, "PRIVATE_DATABASE_REQUIRED")
        _require((actual.st_dev, actual.st_ino) == (info.st_dev, info.st_ino),
                 "DATABASE_CHANGED")
        header = source.read(100)
    _require(len(header) == 100 and header[:16] == b"SQLite format 3\x00"
             and int.from_bytes(header[68:72], "big") == APPLICATION_ID,
             "FOREIGN_OR_INCOMPLETE_DATABASE")
    _require(int.from_bytes(header[60:64], "big") in (1, SCHEMA_VERSION),
             "UNSUPPORTED_SCHEMA_VERSION")
    _require(header[18:20] == b"\x01\x01", "UNSUPPORTED_JOURNAL_MODE")


def _version(db: sqlite3.Connection) -> int:
    _require(db.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID,
             "FOREIGN_DATABASE")
    return db.execute("PRAGMA user_version").fetchone()[0]


def _schema(db: sqlite3.Connection, version: int) -> None:
    _require(version in (1, SCHEMA_VERSION), "UNSUPPORTED_SCHEMA_VERSION")
    expected = _V1 if version == 1 else {**_V1, **_V2}
    actual = dict(db.execute(
        "SELECT name, sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"
    ).fetchall())
    _require(actual == expected, "SCHEMA_MISMATCH")


def _current(db: sqlite3.Connection) -> None:
    version = _version(db)
    _require(version == SCHEMA_VERSION, "CURRENT_SCHEMA_REQUIRED")
    _schema(db, version)


def _pairs(items: list) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def _float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("nonfinite number")
    return value


def _object(raw: str) -> dict:
    try:
        obj = json.loads(raw, object_pairs_hook=_pairs, parse_float=_float, parse_constant=_float)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise StorageError("STORED_JSON_INVALID") from exc
    _require(type(obj) is dict, "STORED_JSON_INVALID")
    return obj


def _one(value: object) -> bool:
    return type(value) is int and value == 1


def _bound_snapshot(obj: object, project: str, task: str, revision: int) -> bool:
    return (type(obj) is dict and _one(obj.get("version")) and obj.get("project_id") == project
            and obj.get("task_id") == task and type(obj.get("revision")) is int
            and obj["revision"] == revision)


def _integrity(db: sqlite3.Connection, version: int) -> None:
    _require([row[0] for row in db.execute("PRAGMA integrity_check")] == ["ok"],
             "SQLITE_INTEGRITY_FAILED")
    _require(db.execute("PRAGMA foreign_key_check").fetchone() is None,
             "FOREIGN_KEY_CHECK_FAILED")
    broken = db.execute("""
        SELECT 1 FROM service_tasks AS t LEFT JOIN service_events AS e
        ON t.project_id=e.project_id AND t.task_id=e.task_id
        GROUP BY t.project_id, t.task_id, t.revision
        HAVING COUNT(e.revision)<>t.revision OR COALESCE(MAX(e.revision),0)<>t.revision
        LIMIT 1
    """).fetchone()
    _require(broken is None, "EVENT_CHAIN_INVALID")
    if version == SCHEMA_VERSION:
        broken = db.execute("""
            SELECT 1 FROM service_tasks AS t LEFT JOIN service_heads AS h
            USING(project_id,task_id)
            WHERE (t.revision=0 AND h.revision IS NOT NULL)
               OR (t.revision>0 AND (h.revision IS NULL OR h.revision<>t.revision))
            LIMIT 1
        """).fetchone()
        _require(broken is None, "HEAD_MISMATCH")
    for project, task, revision, raw in db.execute(
        "SELECT project_id, task_id, revision, snapshot_json FROM service_tasks"
    ):
        _require(_bound_snapshot(_object(raw), project, task, revision), "SNAPSHOT_BINDING_INVALID")
    for project, task, prior, raw in db.execute(
        "SELECT project_id, task_id, prior_revision, event_json FROM service_events"
    ):
        event = _object(raw)
        decision = event.get("decision")
        _require(_one(event.get("version")) and _bound_snapshot(event.get("snapshot"), project, task, prior)
                 and type(decision) is dict and _one(decision.get("version"))
                 and decision.get("task_id") == task and type(decision.get("revision")) is int
                 and decision["revision"] == prior, "EVENT_BINDING_INVALID")


def _install_v2(db: sqlite3.Connection) -> None:
    for ddl in _V2.values():
        db.execute(ddl)
    db.execute("""
        INSERT INTO service_heads(project_id,task_id,revision)
        SELECT project_id,task_id,revision FROM service_tasks WHERE revision>0
    """)
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


@contextmanager
def _transaction(db: sqlite3.Connection, *, writable: bool) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                # The connection closes below; preserve the primary failure.
                pass
        raise


def _public_policy(writable: bool):
    reads = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE)
    writes = (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)

    def authorize(op, table, column, database, source):
        if op in reads and database in (None, "main"):
            return sqlite3.SQLITE_OK
        if writable and op in writes and database == "main":
            if table in ("service_tasks", "service_events"):
                return sqlite3.SQLITE_OK
            if table == "service_heads" and source == "aps_task_advance":
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorize


class Storage:
    """Lazy path handle; call mutators only under the service writer lease.

    The file policy follows the private local journals in the previous inputs:
    existing canonical 0700 euid-owned directory, regular 0600 euid-owned DB,
    no symlink or hard-link alias. Directory replacement by the owning user,
    hostile SQLite files in that directory, and distributed locks are outside
    the trust model. A read handle cannot create, migrate or attach databases.
    """

    def __init__(self, path: str | os.PathLike[str], *, timeout: float = 5.0):
        name = os.fspath(path)
        _require(type(name) is str and bool(name) and "\x00" not in name
                 and ".." not in Path(name).parts and bool(Path(name).name),
                 "INVALID_DATABASE_PATH")
        _require(type(timeout) in (int, float) and 0 <= timeout <= 30, "INVALID_TIMEOUT")
        self._path = Path(os.path.abspath(name))
        self._timeout = float(timeout)

    @property
    def path(self) -> Path:
        return self._path

    def _guard(self, *, allow_missing: bool = False) -> os.stat_result | None:
        directory = self.path.parent
        info = _file_info(directory)
        _require(info is not None and stat.S_ISDIR(info.st_mode)
                 and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700
                 and directory.resolve(strict=True) == directory, "PRIVATE_STATE_DIRECTORY_REQUIRED")
        for suffix in ("-wal", "-shm"):
            _require(_file_info(self.path.with_name(self.path.name + suffix)) is None,
                     "UNSUPPORTED_JOURNAL_MODE")
        journal = _file_info(self.path.with_name(self.path.name + "-journal"))
        if journal is not None:
            _check_file(journal, "PRIVATE_ROLLBACK_JOURNAL_REQUIRED")
        file_info = _file_info(self.path)
        if file_info is None:
            _require(journal is None, "ORPHAN_ROLLBACK_JOURNAL")
            _require(allow_missing, "DATABASE_MISSING")
            return None
        _check_file(file_info, "PRIVATE_DATABASE_REQUIRED")
        _check_header(self.path, file_info)
        return file_info

    @contextmanager
    def _connect(self, path: Path, *, writable: bool) -> Iterator[sqlite3.Connection]:
        mode = "rw" if writable else "ro"
        db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None,
                             timeout=self._timeout)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            fk = db.execute("PRAGMA foreign_keys").fetchone()
            _require(fk is not None and fk[0] == 1, "FOREIGN_KEYS_REQUIRED")
            if writable:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA recursive_triggers=ON")
                _require(db.execute("PRAGMA synchronous").fetchone()[0] == 2, "FULL_SYNC_REQUIRED")
                _require(db.execute("PRAGMA recursive_triggers").fetchone()[0] == 1,
                         "RECURSIVE_TRIGGERS_REQUIRED")
            else:
                db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    def initialize(self) -> int:
        """Explicit setup: create v2, or transactionally migrate own v1 to v2."""
        if self._guard(allow_missing=True) is None:
            self._create()
            return SCHEMA_VERSION
        with self._connect(self.path, writable=True) as db, _transaction(db, writable=True):
            version = _version(db)
            _schema(db, version)
            _integrity(db, version)
            if version == 1:
                _install_v2(db)
                _current(db)
                _integrity(db, SCHEMA_VERSION)
        return SCHEMA_VERSION

    def _create(self) -> None:
        # Prepare a complete same-filesystem file first. The destination appears
        # only after the commit and cannot overwrite a concurrent destination.
        with TemporaryDirectory(prefix=".aps-init-", dir=self.path.parent) as scratch:
            staged = Path(scratch) / "database.sqlite"
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            with self._connect(staged, writable=True) as db, _transaction(db, writable=True):
                for ddl in _V1.values():
                    db.execute(ddl)
                db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                _install_v2(db)
                _current(db)
            with staged.open("r+b") as source:
                os.fsync(source.fileno())
            try:
                os.link(staged, self.path, follow_symlinks=False)
            except FileExistsError as exc:
                raise StorageError("DATABASE_APPEARED") from exc
            staged.unlink()
            parent_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)

    def prepare(self) -> int:
        """Open an existing current DB under lease; allow SQLite hot-journal rollback."""
        self._guard()
        with self._connect(self.path, writable=True) as db, _transaction(db, writable=True):
            _current(db)
        return SCHEMA_VERSION

    def check(self) -> int:
        """Read-only current schema, storage integrity, and basic persisted bindings."""
        self._guard()
        with self._connect(self.path, writable=False) as db, _transaction(db, writable=False):
            _current(db)
            _integrity(db, SCHEMA_VERSION)
        return SCHEMA_VERSION

    @contextmanager
    def _public(self, *, writable: bool) -> Iterator[sqlite3.Connection]:
        self._guard()
        with self._connect(self.path, writable=writable) as db, _transaction(db, writable=writable):
            _current(db)
            # Guard against accidental connection-level commits, attaches,
            # schema changes, and direct changes to the internal head table.
            # Not a security sandbox for callers that replace the authorizer.
            db.set_authorizer(_public_policy(writable))
            try:
                yield db
            finally:
                db.set_authorizer(None)

    def read_transaction(self):
        """One consistent, read-only snapshot of a current database."""
        return self._public(writable=False)

    def write_transaction(self):
        """One atomic service transaction. Caller supplies a trusted lease."""
        return self._public(writable=True)
