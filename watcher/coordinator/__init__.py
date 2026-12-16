"""Offline coordinator queue for R3 and the Dot 3 pilot. Python 3.10+, SQLite, POSIX.

Only an independent trusted operator provisions the v3 schema and grants.
The watcher has no bootstrap, approve, replay, shell or transport API. A row in
outbox is a permanent attempt fence, not a delivery. A matching receipt means
the injected peer acknowledged this exact request, not that any work ran.
The runner must have checked the manifest and consumed its single-use PASS.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Callable

if "." in __package__:
    from ..controller import NOTIFY_CODES, PilotTask, Task, _DISPATCH, _valid_scope
else:
    from controller import NOTIFY_CODES, PilotTask, Task, _DISPATCH, _valid_scope


PROFILE = "syntax-utf8-v1"
# A ceiling, never a default. The peer's three explicit phase budgets
# (or task.timeout for a legacy callback) supply the actual duration.
_ACK_SECONDS = 90.0
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,127}")

# No grants are implied by a plan. The route alone permits a fixed SIGNAL to
# the approved author, even after expiry; ISSUE additionally needs an approval.
_SCHEMA = (
    "CREATE TABLE routes(task_hash TEXT PRIMARY KEY NOT NULL, author TEXT NOT NULL)",
    """CREATE TABLE approvals(
        task_hash TEXT PRIMARY KEY NOT NULL, profile TEXT NOT NULL, next_id TEXT,
        expires NOT NULL CHECK(typeof(expires)='integer'))""",
    """CREATE TABLE outbox(
        request_key TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL,
        task_hash TEXT NOT NULL, author TEXT NOT NULL, code TEXT,
        next_id TEXT, digest TEXT, created INTEGER NOT NULL,
        UNIQUE(task_hash,kind),
        CHECK((kind='SIGNAL' AND code IS NOT NULL AND next_id IS NULL AND digest IS NULL)
           OR (kind='ISSUE' AND code IS NULL AND next_id IS NOT NULL AND digest IS NOT NULL)))""",
    "CREATE UNIQUE INDEX one_issue ON outbox(next_id) WHERE kind='ISSUE'",
    """CREATE TABLE receipts(
        request_key TEXT PRIMARY KEY NOT NULL REFERENCES outbox(request_key),
        status TEXT NOT NULL CHECK(status='ACCEPTED'), created INTEGER NOT NULL)""",
    """CREATE TABLE issue_windows(
        request_key TEXT PRIMARY KEY NOT NULL REFERENCES outbox(request_key),
        grant_expires INTEGER NOT NULL, opened REAL NOT NULL, started REAL NOT NULL,
        deadline REAL NOT NULL, cutoff REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)),
        CHECK(deadline>opened AND cutoff>started))""",
)
# A delete followed by identical re-grant is still a revocation. Include
# INSERT for SQLite REPLACE and both affected keys for a changing UPDATE.
_SCHEMA += tuple(
    f"CREATE TRIGGER invalidate_{table}_{event} AFTER {event} ON {table} "
    "BEGIN UPDATE issue_windows SET revoked=1 WHERE request_key IN "
    f"(SELECT request_key FROM outbox WHERE kind='ISSUE' AND task_hash IN ({keys})); END"
    for table in ("approvals", "routes")
    for event, keys in (("DELETE", "OLD.task_hash"), ("INSERT", "NEW.task_hash"),
                        ("UPDATE", "OLD.task_hash,NEW.task_hash"))
)
COORDINATOR_DDL = ("BEGIN IMMEDIATE;\n" + ";\n".join(_SCHEMA)
                   + ";\nPRAGMA user_version=3;\nCOMMIT;\n")


@dataclass(frozen=True, slots=True)
class Request:
    key: str
    kind: str
    task_hash: str
    author: str
    code: str | None
    next_id: str | None
    digest: str | None


@dataclass(frozen=True, slots=True)
class Ack:
    request: Request
    status: str


def _matches(ack: object, expected: Request) -> bool:
    if (type(ack) is not Ack or type(ack.status) is not str
            or ack.status != "ACCEPTED" or type(ack.request) is not Request):
        return False
    for field in fields(Request):
        actual = getattr(ack.request, field.name)
        required = getattr(expected, field.name)
        if type(actual) is not type(required) or actual != required:
            return False
    return True


def _identifier(value) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _hex(value) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def approval_id(task: Task) -> str:
    """A domain-separated commitment, never itself a grant or an address."""
    if (not _valid_scope(task) or type(task.root) is not str
            or task.root not in {"3", "4", "9"}
            or type(task.slot) is not int or not 1 <= task.slot <= 6
            or not _identifier(task.author)
            or (task.next_id is not None and not _identifier(task.next_id))
            or not task.expected
            or any(type(names) is not tuple or len(names) > 256
                   or any(type(name) is not str for name in names)
                   for names in (task.expected, task.cards))
            or any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0
                   for x in (task.deadline, task.timeout))):
        raise ValueError("invalid task")
    scope = [f"{task.project}/queue-v2", task.root, task.slot, task.author,
             sorted(task.expected), float(task.deadline), float(task.timeout),
             task.next_id, sorted(task.cards)]
    if type(task) is PilotTask:
        scope.append(task.challenge_sha256)
    data = json.dumps(scope, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _private(path: Path, *, directory: bool = False) -> tuple[int, int]:
    if not path.is_absolute() or path == path.parent or path.resolve(strict=True) != path:
        raise ValueError("physical, absolute control path required")
    info = path.lstat()
    correct = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if (not correct or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)):
        raise ValueError("private coordinator required")
    return info.st_dev, info.st_ino


@dataclass(frozen=True, slots=True)
class _Window:
    """Two exclusive deadlines. A restart can shorten, never renew, a grant."""
    opened: float
    started: float
    deadline: float
    cutoff: float

    @classmethod
    def begin(cls, seconds: float, limit: float, cutoff: float = math.inf):
        mono, wall = time.monotonic(), time.time()
        duration = min(seconds, limit - wall, cutoff - mono)
        return cls(float(wall), float(mono), float(min(limit, wall + duration)),
                   float(min(cutoff, mono + duration)))

    def intersect(self, other: _Window) -> _Window:
        return _Window(max(self.opened, other.opened), max(self.started, other.started),
                       min(self.deadline, other.deadline), min(self.cutoff, other.cutoff))

    def remaining(self) -> float:
        wall, mono = time.time(), time.monotonic()
        if (not 0 <= self.opened <= wall < self.deadline
                or not 0 <= self.started <= mono < self.cutoff
                or self.deadline - self.opened > 90.001
                or self.cutoff - self.started > 90.001):
            return 0.0
        return min(self.deadline - wall, self.cutoff - mono)


# A single watchdog covers the coordinator and every receiver phase, even
# through a synchronous callback wrapper. The context is set IN the worker,
# not implicitly copied across threads. No inline fallback on spawn failure.
_OFFER: ContextVar[_Call | None] = ContextVar("watcher_offer", default=None)


class _Call:
    def __init__(self, request: Request, window: _Window, source: str,
                 authorized: Callable[[], bool]):
        self.request, self.window, self.source = request, window, source
        self._authorized = authorized
        self._condition = threading.Condition()
        self._closed = False
        self._host = None
        self.phase = window

    def claim_host(self, host, request: Request) -> bool:
        # A reentrant host would otherwise reset the current send budget to
        # readiness before its duplicate INSERT failed. Claim exactly once.
        with self._condition:
            if (self._closed or self._host is not None or not self.phase.remaining()
                    or not _matches(Ack(request, "ACCEPTED"), self.request)):
                return False
            self._host = host
            return True

    def advance(self, host, window: _Window) -> None:
        with self._condition:
            if self._host is not host or self._closed or not self.phase.remaining():
                raise TimeoutError
            self.phase = self.window.intersect(window)
            self._condition.notify_all()

    def current(self) -> bool:
        with self._condition:
            return not self._closed and self.phase.remaining() > 0

    def allowed(self) -> bool:
        return self.current() and self._authorized() is True and self.current()

    def run(self, callback):
        result, interrupted, finished = None, None, False

        def invoke():
            nonlocal result, interrupted, finished
            context = _OFFER.set(self)
            try:
                if self.allowed():
                    result = callback(replace(self.request))
            except Exception:
                result = None
            except BaseException as exc:
                interrupted = exc
            finally:
                _OFFER.reset(context)
                with self._condition:
                    finished = True
                    self._condition.notify_all()

        if not self.current():
            return None
        try:
            worker = threading.Thread(target=invoke, daemon=True)
            worker.start()
            with self._condition:
                while not finished:
                    remaining = self.phase.remaining()
                    if not remaining:
                        return None
                    self._condition.wait(remaining)
            # The target notifies before its thread releases the worker slot.
            # Join outside the condition, charging teardown to the same phase.
            remaining = self.phase.remaining()
            if remaining:
                worker.join(remaining)
            if interrupted is not None:
                raise interrupted
            if not remaining or worker.is_alive() or not self.phase.remaining():
                return None
            return result
        finally:
            with self._condition:
                self._closed = True


def _receiver_host(receiver) -> bool:
    # Only the actual local host can expose trusted configuration and the
    # read-only second phase. Do not discover adapters or poll arbitrary peers.
    if "." in __package__:
        from ..receiver_host import ReceiverHost
    else:
        from receiver_host import ReceiverHost
    return type(receiver) is ReceiverHost


class SQLiteCoordinator:
    """Reserve once before contacting a trusted, explicitly injected peer.

    A timeout, missing receiver, storage error, duplicate or unbound answer
    returns False (HOLD at the controller). Never drain or retry outbox rows.
    Only an explicitly pending delivery can enter reconcile(), which never
    calls the sending callback. Unknown and late results stay fenced.
    """

    def __init__(self, directory: Path, *, receiver: Callable[[Request], Ack] | None = None,
                 successor: Task | None = None):
        self.directory = Path(directory)
        self._receiver = receiver
        # The paired launcher supplies the independently approved terminal
        # task. A recovered first-slot issue must never imply its admission.
        if successor is not None:
            if not _valid_scope(successor) or successor.next_id is not None:
                raise ValueError("invalid terminal task")
            approval_id(successor)
        self._successor = successor
        self._lock = threading.Lock()
        self._identity = None

    def _verify_path(self, path: Path) -> None:
        identity = (_private(self.directory, directory=True), _private(path))
        if self._identity is not None and self._identity != identity:
            raise ValueError("coordinator replaced")
        self._identity = identity

    @contextmanager
    def _db(self, *, write: bool = False):
        # The operator owns the private directory, its ancestors and the clock.
        # Never create a database, upgrade prior schemas, or trust a missing dedup index.
        path = self.directory / "coordinator.sqlite3"
        with self._lock:
            self._verify_path(path)
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                         timeout=0.25, isolation_level=None)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                schema = db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
                if ({sql for sql, in schema} != set(_SCHEMA)
                        or db.execute("PRAGMA trusted_schema").fetchone() != (0,)
                        or db.execute("PRAGMA foreign_keys").fetchone() != (1,)
                        or db.execute("PRAGMA synchronous").fetchone() != (2,)
                        or db.execute("PRAGMA user_version").fetchone() != (3,)
                        or db.execute("PRAGMA journal_mode").fetchone()[0]
                        not in {"delete", "wal", "truncate", "persist"}):
                    raise ValueError("unsupported coordinator")
                self._verify_path(path)
                yield db
                self._verify_path(path)
                db.commit()

    @staticmethod
    def _route(db, task, token) -> bool:
        row = db.execute("SELECT author FROM routes WHERE task_hash=?", (token,)).fetchone()
        return row == (task.author,)

    @classmethod
    def _approval(cls, db, task, token):
        row = db.execute("SELECT profile,next_id,expires FROM approvals WHERE task_hash=?",
                         (token,)).fetchone()
        if (row is None or row[:2] != (PROFILE, task.next_id) or type(row[2]) is not int
                or not cls._route(db, task, token)
                or db.execute("SELECT 1 FROM outbox WHERE task_hash=? OR "
                              "(kind='ISSUE' AND next_id=?) LIMIT 1",
                              (token, task.next_id)).fetchone() is not None):
            return None
        return row[2] if 0 <= time.time() < min(row[2], task.deadline) else None

    def _successor_limit(self, db):
        """Read under the same queue lock as the ISSUE reservation or receipt."""
        task = self._successor
        if task is None:
            return math.inf
        expires = self._approval(db, task, approval_id(task))
        return 0 if expires is None else min(expires, task.deadline)

    def admitted(self, task: Task) -> bool:
        """Permission to check locally, independent of receiver availability."""
        try:
            token = approval_id(task)
            with self._db() as db:
                return self._approval(db, task, token) is not None
        except (OSError, sqlite3.Error, ValueError, OverflowError, RuntimeError):
            return False

    def issue(self, task: Task, key: str, digest: str) -> bool:
        if not _valid_scope(task) or task.next_id is None or not _hex(key) or not _hex(digest):
            return False
        return self._submit(task, key, "ISSUE", None, task.next_id, digest)

    def signal(self, task: Task, code: str, key: str) -> bool:
        if type(code) is not str or code not in NOTIFY_CODES or not _hex(key):
            return False
        return self._submit(task, key, "SIGNAL", code, None, None)

    @staticmethod
    def _values(request: Request):
        return (request.key, request.kind, request.task_hash, request.author,
                request.code, request.next_id, request.digest)

    @staticmethod
    def _scope(task, request):
        scope = _DISPATCH.get() if request.kind == "ISSUE" else None
        if type(task) is PilotTask and request.kind == "ISSUE" and scope is None:
            raise ValueError("pilot requires a bound controller dispatch")
        if scope is not None and (scope.task != task or scope.key != request.key
                                  or scope.digest != request.digest):
            raise ValueError("different dispatch")
        return scope

    def _submit(self, task, key, kind, code, next_id, digest) -> bool:
        try:
            token = approval_id(task)
            request = Request(key, kind, token, task.author, code, next_id, digest)
            scope = self._scope(task, request)
            seconds = min(_ACK_SECONDS, task.timeout)
            limit = cutoff = math.inf
            if kind == "ISSUE":
                limit = task.deadline
                if scope is not None:
                    limit, cutoff = min(limit, scope.deadline), scope.cutoff
                if _receiver_host(self._receiver):
                    seconds = min(seconds, self._receiver.ack_seconds)
            with self._db(write=True) as db:
                if kind == "ISSUE":
                    grant = self._approval(db, task, token)
                    if grant is None:
                        return False
                    limit = min(limit, grant, self._successor_limit(db))
                elif not self._route(db, task, token):
                    return False
                window = _Window.begin(seconds, limit, cutoff)
                if not window.remaining():
                    return False
                db.execute("INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?)",
                           (*self._values(request), int(window.opened)))
                if kind == "ISSUE":
                    db.execute("INSERT INTO issue_windows(request_key, grant_expires, "
                               "opened, started, deadline, cutoff) VALUES(?,?,?,?,?,?)",
                               (key, grant, window.opened, window.started,
                                window.deadline, window.cutoff))
            # The UNIQUE fences are durable before the one possible offer.
            return self._accepted(request, window, scope, self._receiver)
        except Exception:
            return False

    def _live(self, db, request: Request, window: _Window) -> bool:
        """Read inside the receipt's write transaction as well as before effects."""
        row = db.execute(
            "SELECT o.request_key,o.kind,o.task_hash,o.author,o.code,o.next_id,o.digest "
            "FROM outbox o JOIN routes r ON r.task_hash=o.task_hash AND r.author=o.author "
            "WHERE o.request_key=? AND NOT EXISTS "
            "(SELECT 1 FROM receipts WHERE request_key=o.request_key)", (request.key,)
        ).fetchone()
        if row != self._values(request) or not window.remaining():
            return False
        if request.kind == "SIGNAL":
            return True
        row = db.execute(
            "SELECT w.opened,w.started,w.deadline,w.cutoff FROM issue_windows w "
            "JOIN approvals a ON a.task_hash=? AND a.expires=w.grant_expires "
            "WHERE w.request_key=? AND w.revoked=0 AND a.profile=? AND a.next_id=? "
            "AND w.deadline<=a.expires AND NOT EXISTS "
            "(SELECT 1 FROM outbox WHERE kind='SIGNAL' AND task_hash=a.task_hash)",
            (request.task_hash, request.key, PROFILE, request.next_id)
        ).fetchone()
        return (row == (window.opened, window.started, window.deadline, window.cutoff)
                and window.deadline <= self._successor_limit(db))

    def _source(self, window):
        # A standalone host call, another database and a different reservation
        # can never supply an existing coordinated request's second phase.
        return hashlib.sha256(json.dumps([
            "queue-v3", self._identity, window.opened, window.started,
            window.deadline, window.cutoff
        ], allow_nan=False).encode("ascii")).hexdigest()

    def _accepted(self, request, window, scope, callback) -> bool:
        if not callable(callback):
            return False

        def authorized():
            if scope is not None and scope.valid() is not True:
                return False
            with self._db() as db:
                return self._live(db, request, window)

        effective = window
        if scope is not None:
            effective = replace(window, deadline=min(window.deadline, scope.deadline),
                                cutoff=min(window.cutoff, scope.cutoff))
        call = _Call(request, effective, self._source(window), authorized)
        if not _matches(call.run(callback), request) or not call.phase.remaining():
            return False
        if scope is not None and scope.valid() is not True:
            return False
        with self._db(write=True) as db:
            if not self._live(db, request, window) or not call.phase.remaining():
                return False
            db.execute("INSERT INTO receipts VALUES(?,'ACCEPTED',?)",
                       (request.key, int(time.time())))
            if not call.phase.remaining():
                raise TimeoutError
        # COMMIT may itself consume the last of the phase budget. Preserve
        # the receipt as evidence, never turn a late return into permission.
        return call.phase.remaining() > 0

    def pending(self, task: Task, key: str, digest: str) -> bool:
        """An exact, still eligible PENDING record; no transport interaction."""
        return self._resume(task, key, digest, check_only=True)

    def reconcile(self, task: Task, key: str, digest: str) -> bool:
        """One read-only confirmation attempt. Never calls issue or __call__."""
        return self._resume(task, key, digest, check_only=False)

    def _resume(self, task, key, digest, *, check_only):
        try:
            if (not _receiver_host(self._receiver) or not _valid_scope(task)
                    or task.next_id is None or not _hex(key) or not _hex(digest)):
                return False
            request = Request(key, "ISSUE", approval_id(task), task.author,
                              None, task.next_id, digest)
            scope = self._scope(task, request)
            with self._db() as db:
                row = db.execute(
                    "SELECT opened,started,deadline,cutoff FROM issue_windows "
                    "WHERE request_key=? AND revoked=0", (key,)
                ).fetchone()
                if row is None:
                    return False
                window = _Window(*row)
                if window.deadline > task.deadline or not self._live(db, request, window):
                    return False
            if self._receiver._pending(request, self._source(window)) is None:
                return False
            if check_only:
                return window.remaining() > 0 and (scope is None or scope.valid() is True)
            return self._accepted(request, window, scope, self._receiver.reconcile)
        except Exception:
            return False
