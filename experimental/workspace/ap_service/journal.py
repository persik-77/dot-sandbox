"""Local event ledger. The service holds the single writer for a private state directory.

A receipt attests a local SQLite commit/replay, never an external effect. No
worker, model, clock, network or delivery implementation is invoked here.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import json
import os
import sqlite3
import stat
from threading import RLock

try:
    import fcntl
except ImportError:  # Keep the pure service package importable without a lease.
    fcntl = None

from .contract import canonical_json, decision_shape, safe_id, snapshot_shape
from .storage import Storage, StorageError


_MAX_SQLITE_INT = (1 << 63) - 1
_MAX_EVENT_JSON = 2 * 1_048_576 + 256
_DB_ERRORS = (StorageError, sqlite3.Error, OSError)


class JournalError(RuntimeError):
    """Stable non-data-bearing error code; never includes snapshot or path bytes."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Receipt:
    project_id: str
    task_id: str
    prior_revision: int
    revision: int
    event_id: str
    replayed: bool


def _identifier(value, code):
    if not safe_id(value):
        raise JournalError(code)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise JournalError(code) from None
    return value


def _json_text(value, code, *, limit=1_048_576):
    try:
        return canonical_json(value, limit=limit)
    except (ValueError, TypeError, RecursionError, RuntimeError):
        raise JournalError(code) from None


def _snapshot(value):
    code = "INVALID_SNAPSHOT"
    if not snapshot_shape(value):
        raise JournalError(code)
    for name in ("project_id", "task_id"):
        _identifier(value[name], code)
    raw = _json_text(value, code)
    return json.loads(raw), raw


def _decision(value, snapshot):
    code = "INVALID_DECISION"
    if not decision_shape(value, snapshot):
        raise JournalError(code)
    return json.loads(_json_text(value, code))


def _event_row(db, project, task, event_id=None):
    if event_id is None:
        return db.execute(
            "SELECT revision, prior_revision, event_id, event_json FROM service_events "
            "WHERE project_id=? AND task_id=? ORDER BY revision DESC LIMIT 1",
            (project, task),
        ).fetchone()
    return db.execute(
        "SELECT revision, prior_revision, event_id, event_json FROM service_events "
        "WHERE project_id=? AND task_id=? AND event_id=?",
        (project, task, event_id),
    ).fetchone()


def _decode_event(row, project, task):
    try:
        revision, prior, event_id, raw = row
        if (type(revision) is not int or type(prior) is not int
                or not 0 <= prior < revision <= _MAX_SQLITE_INT or revision != prior + 1):
            raise ValueError
        _identifier(event_id, "JOURNAL_CORRUPT")
        value = json.loads(raw)
        if (type(value) is not dict or set(value) != {"version", "snapshot", "decision"}
                or type(value["version"]) is not int or value["version"] != 1
                or _json_text(value, "JOURNAL_CORRUPT", limit=_MAX_EVENT_JSON) != raw):
            raise ValueError
        before, _ = _snapshot(value["snapshot"])
        if (before["project_id"], before["task_id"], before["revision"]) != (project, task, prior):
            raise ValueError
        _decision(value["decision"], before)
        return {"project_id": project, "task_id": task, "revision": revision,
                "prior_revision": prior, "event_id": event_id, **value}
    except (ValueError, TypeError, RecursionError, JournalError):
        raise JournalError("JOURNAL_CORRUPT") from None


def _task_row(db, project, task):
    return db.execute(
        "SELECT revision, snapshot_json FROM service_tasks WHERE project_id=? AND task_id=?",
        (project, task),
    ).fetchone()


def _validated_tip(db, project, task, row):
    last = _event_row(db, project, task)
    if row is None:
        if last is not None:
            raise JournalError("JOURNAL_CORRUPT")
        return None, None
    try:
        revision, raw_snapshot = row
        value, raw = _snapshot(json.loads(raw_snapshot))
        if (type(revision) is not int or value["project_id"] != project
                or value["task_id"] != task or value["revision"] != revision
                or raw != raw_snapshot):
            raise ValueError
        if revision == 0:
            if last is not None:
                raise ValueError
            return value, None
        if last is None:
            raise ValueError
        event = _decode_event(last, project, task)
        if event["revision"] != revision:
            raise ValueError
        expected = {**event["snapshot"], "revision": revision}
        if _json_text(expected, "JOURNAL_CORRUPT") != raw_snapshot:
            raise ValueError
        return value, event
    except (ValueError, TypeError, RecursionError, JournalError):
        raise JournalError("JOURNAL_CORRUPT") from None


def _validated_history_event(db, project, task, event_id, tip):
    row = _event_row(db, project, task, event_id)
    if row is None:
        return None, None
    event = _decode_event(row, project, task)
    if tip is None or event["revision"] > tip["revision"] or event["event_id"] != event_id:
        raise JournalError("JOURNAL_CORRUPT")
    return event, row["event_json"]


def _keys(project_id, task_id):
    return (_identifier(project_id, "INVALID_TASK_KEY"), _identifier(task_id, "INVALID_TASK_KEY"))


class JournalReader:
    """Read-only committed view; no writer lease and no initialization."""

    def __init__(self, database_path):
        try:
            self._storage = Storage(database_path)
        except _DB_ERRORS:
            raise JournalError("JOURNAL_STORAGE_ERROR") from None

    @contextmanager
    def _read(self):
        try:
            with self._storage.read_transaction() as db:
                yield db
        except _DB_ERRORS:
            raise JournalError("JOURNAL_STORAGE_ERROR") from None

    def load(self, project_id, task_id):
        project, task = _keys(project_id, task_id)
        with self._read() as db:
            snapshot, _ = _validated_tip(db, project, task, _task_row(db, project, task))
            return snapshot

    def list_task_keys(self):
        """Stable key listing so a caller can isolate task-specific read failures."""
        with self._read() as db:
            rows = db.execute("SELECT project_id, task_id FROM service_tasks "
                              "ORDER BY project_id, task_id").fetchall()
            return [(row[0], row[1]) for row in rows]

    def list_snapshots(self):
        with self._read() as db:
            rows = db.execute(
                "SELECT project_id, task_id, revision, snapshot_json FROM service_tasks "
                "ORDER BY project_id, task_id"
            ).fetchall()
            return [_validated_tip(db, row[0], row[1], (row[2], row[3]))[0] for row in rows]

    def latest_event(self, project_id, task_id):
        project, task = _keys(project_id, task_id)
        with self._read() as db:
            _, event = _validated_tip(db, project, task, _task_row(db, project, task))
            return event

    def get_event(self, project_id, task_id, event_id):
        project, task = _keys(project_id, task_id)
        event_id = _identifier(event_id, "INVALID_EVENT_ID")
        with self._read() as db:
            tip, _ = _validated_tip(db, project, task, _task_row(db, project, task))
            event, _ = _validated_history_event(db, project, task, event_id, tip)
            return event


def _identity(info):
    return info.st_dev, info.st_ino


def _private_directory(info):
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def _private_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)


class JournalWriter(JournalReader):
    """Use one context for the service lifetime, even between transactions.

    Like the prior restart journal, locks the private directory inode before
    touching SQLite. This is a local, cooperative fence: do not rename/replace
    the state root/DB, share the euid with other writers, or fork holding it.
    """
    def __init__(self, database_path, *, initialize=False):
        if type(initialize) is not bool:
            raise JournalError("INVALID_INITIALIZE")
        super().__init__(database_path)
        self._initialize = initialize
        self._mutex = RLock()
        self._fd = None
        self._pid = None
        self._db_identity = None
        self._poisoned = False
        self._write_blocked = False

    def _same_process(self):
        if self._pid is not None and self._pid != os.getpid():
            raise JournalError("WRITER_FENCE_LOST")

    def _directory_ok(self, fd):
        root = self._storage.path.parent
        held = os.fstat(fd)
        current = root.lstat()
        return (_private_directory(held) and _private_directory(current)
                and _identity(held) == _identity(current)
                and root.resolve(strict=True) == root)

    def _db_stat(self, fd):
        return os.stat(self._storage.path.name, dir_fd=fd, follow_symlinks=False)

    def _startup_db_identity(self, fd, *, allow_missing=False):
        try:
            info = self._db_stat(fd)
        except FileNotFoundError:
            if allow_missing:
                return None
            raise JournalError("JOURNAL_STORAGE_ERROR") from None
        if not _private_file(info):
            raise JournalError("WRITER_FENCE_UNAVAILABLE")
        return _identity(info)

    def __enter__(self):
        self._same_process()
        with self._mutex:
            if self._fd is not None:
                raise JournalError("WRITER_ALREADY_ACTIVE")
            if fcntl is None or not all(hasattr(os, x) for x in ("O_DIRECTORY", "O_NOFOLLOW", "geteuid")):
                raise JournalError("WRITER_FENCE_UNAVAILABLE")
            fd = None
            installed = False
            try:
                root = self._storage.path.parent
                if root.resolve(strict=True) != root:
                    raise JournalError("WRITER_FENCE_UNAVAILABLE")
                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                             | getattr(os, "O_CLOEXEC", 0))
                if not self._directory_ok(fd):
                    raise JournalError("WRITER_FENCE_UNAVAILABLE")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                        raise JournalError("WRITER_BUSY") from None
                    raise
                before = self._startup_db_identity(fd, allow_missing=self._initialize)
                try:
                    if self._initialize:
                        self._storage.initialize()
                    else:
                        self._storage.prepare()
                except _DB_ERRORS:
                    raise JournalError("JOURNAL_STORAGE_ERROR") from None
                after = self._startup_db_identity(fd)
                if (before is not None and before != after) or not self._directory_ok(fd):
                    raise JournalError("WRITER_FENCE_UNAVAILABLE")
                self._fd, self._pid, self._db_identity = fd, os.getpid(), after
                self._poisoned = False
                self._write_blocked = False
                installed = True
                return self
            except JournalError:
                raise
            except (OSError, RuntimeError):
                raise JournalError("WRITER_FENCE_UNAVAILABLE") from None
            finally:
                if fd is not None and not installed:
                    os.close(fd)

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._same_process()
        with self._mutex:
            if self._fd is not None:
                fd, self._fd = self._fd, None
                self._pid, self._db_identity = None, None
                os.close(fd)

    def _active(self):
        self._same_process()
        if self._fd is None:
            raise JournalError("WRITER_CLOSED")
        if self._poisoned:
            raise JournalError("WRITER_FENCE_LOST")
        try:
            if self._directory_ok(self._fd):
                info = self._db_stat(self._fd)
                if _private_file(info) and _identity(info) == self._db_identity:
                    return
        except (OSError, RuntimeError):
            pass
        self._poisoned = True
        raise JournalError("WRITER_FENCE_LOST")

    @contextmanager
    def _read(self):
        self._same_process()
        with self._mutex:
            self._active()
            with super()._read() as db:
                yield db
                self._active()

    @contextmanager
    def _write(self):
        self._same_process()
        with self._mutex:
            self._active()
            if self._write_blocked:
                raise JournalError("JOURNAL_WRITE_UNCERTAIN")
            try:
                with self._storage.write_transaction() as db:
                    yield db
                    self._active()  # Change of path before commit forces rollback.
            except _DB_ERRORS:
                # The commit might have been durable. Do not retry an effect.
                # This handle may read committed evidence, but cannot write again.
                self._write_blocked = True
                raise JournalError("JOURNAL_WRITE_UNCERTAIN") from None

    def admit(self, snapshot) -> bool:
        """Explicit first state row, revision zero. No event or effects yet."""
        initial, raw = _snapshot(snapshot)
        project, task = initial["project_id"], initial["task_id"]
        if initial["revision"] != 0:
            raise JournalError("INVALID_ADMISSION_REVISION")
        with self._write() as db:
            existing, _ = _validated_tip(db, project, task, _task_row(db, project, task))
            if existing is not None:
                if existing["revision"] == 0 and _json_text(existing, "JOURNAL_CORRUPT") == raw:
                    return False
                raise JournalError("TASK_ALREADY_ADMITTED")
            db.execute("INSERT INTO service_tasks (project_id, task_id, revision, snapshot_json) "
                       "VALUES (?, ?, 0, ?)", (project, task, raw))
        return True

    def record(self, snapshot, decision, *, event_id) -> Receipt:
        """CAS and append one proposal; preserve canonical state apart from time/revision."""
        return self._append(snapshot, decision, event_id=event_id, expected=snapshot)

    def _append(self, snapshot, decision, *, event_id, expected) -> Receipt:
        """Internal CAS shared by observation and trusted receipt ingestion."""
        before, _ = _snapshot(snapshot)
        previous = before if expected is snapshot else _snapshot(expected)[0]
        project, task, prior = before["project_id"], before["task_id"], before["revision"]
        event_id = _identifier(event_id, "INVALID_EVENT_ID")
        proposal = _decision(decision, before)
        event_json = _json_text({"version": 1, "snapshot": before, "decision": proposal},
                                "INVALID_DECISION", limit=_MAX_EVENT_JSON)
        with self._write() as db:
            tip, _ = _validated_tip(db, project, task, _task_row(db, project, task))
            replay, raw = _validated_history_event(db, project, task, event_id, tip)
            if replay is not None:
                if raw != event_json:
                    raise JournalError("EVENT_ID_CONFLICT")
                return Receipt(project, task, replay["prior_revision"], replay["revision"],
                               event_id, True)
            if tip is None:
                raise JournalError("TASK_NOT_ADMITTED")
            if tip["revision"] != prior:
                raise JournalError("STALE_REVISION")
            if before["now_utc"] < tip["now_utc"]:
                raise JournalError("CLOCK_REGRESSION")
            comparable_tip = {**tip, "now_utc": before["now_utc"]}
            if (_json_text(previous, "INVALID_SNAPSHOT")
                    != _json_text(comparable_tip, "JOURNAL_CORRUPT")):
                raise JournalError("SNAPSHOT_CONFLICT")
            if prior == _MAX_SQLITE_INT:
                raise JournalError("REVISION_EXHAUSTED")
            revision = prior + 1
            snapshot_json = _json_text({**before, "revision": revision}, "INVALID_SNAPSHOT")
            changed = db.execute(
                "UPDATE service_tasks SET revision=?, snapshot_json=? "
                "WHERE project_id=? AND task_id=? AND revision=?",
                (revision, snapshot_json, project, task, prior),
            )
            if changed.rowcount != 1:
                raise JournalError("STALE_REVISION")
            db.execute(
                "INSERT INTO service_events "
                "(project_id, task_id, revision, prior_revision, event_id, event_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (project, task, revision, prior, event_id, event_json),
            )
        return Receipt(project, task, prior, revision, event_id, False)
