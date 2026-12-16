"""Fail-closed local ISSUE receiver, Python 3.10+ / POSIX.

No transport discovery, queue draining, creation of state or automatic retries.
The trusted operator supplies private control files, a pre-provisioned database
and an independently verified, bounded Transport. See RECEIVER.md.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

if __package__:
    from .coordinator import Ack, Request, _Call, _matches, _OFFER, _Window
else:
    from coordinator import Ack, Request, _Call, _matches, _OFFER, _Window


@dataclass(frozen=True, slots=True)
class Lane:
    dot: str
    window: str
    chat_title: str
    plugin: str


@dataclass(frozen=True, slots=True)
class Readiness:
    """Observed facts, never inferred from the requested destination."""
    dot: str
    window: str
    chat_title: str
    plugin: str
    input_empty: bool
    has_draft: bool
    busy: bool


@dataclass(frozen=True, slots=True)
class Delivery:
    confirmed: bool
    message_id: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class Pending:
    """An identified send, not a delivery. Never inferred from an error."""
    message_id: str


@dataclass(frozen=True, slots=True)
class Confirmation:
    request: Request
    message_id: str


class Transport(Protocol):
    """Trusted bounded port; no background queues or internal retries.

    readiness must not modify the chat. send must recheck the same context
    atomically at the point of action, respect the configured deadlines and
    return fresh evidence for THIS lane/text only. A timeout cannot stop an
    in-flight external action. A click, OCR guess or local enqueue is not proof.
    """
    def readiness(self, lane: Lane) -> Readiness: ...
    def send(self, lane: Lane, text: str) -> Delivery | Pending: ...

    # Required only when returning Pending. Read-only and single-use: return
    # fresh evidence for this exact request, ID, context and text, or None.
    def confirm(self, request: Request, lane: Lane, text: str,
                message_id: str) -> Confirmation | None: ...


@dataclass(frozen=True, slots=True)
class _Route:
    lane: Lane
    task_hash: str
    author: str
    next_id: str
    folder: str
    title: str
    expires: int


# Even INTENT on its own is a permanent fence. A confirmed local delivery is
# not a coordinator receipt. The operator runs this DDL once, never on restart.
_TABLE = """CREATE TABLE intents(
    request_key TEXT PRIMARY KEY NOT NULL,
    task_hash TEXT NOT NULL UNIQUE,
    next_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'INTENT',
    message_id TEXT UNIQUE,
    digest TEXT, binding TEXT,
    opened REAL, started REAL, confirm_by REAL, confirm_cutoff REAL,
    CHECK((state='INTENT' AND message_id IS NULL) OR
          (state IN ('PENDING','CHECKING','CONFIRMED') AND message_id IS NOT NULL
           AND digest IS NOT NULL AND binding IS NOT NULL)),
    CHECK(state NOT IN ('PENDING','CHECKING') OR
          (opened IS NOT NULL AND started IS NOT NULL AND confirm_by IS NOT NULL
           AND confirm_cutoff IS NOT NULL AND confirm_by>opened AND confirm_cutoff>started)))"""
RECEIVER_DDL = "BEGIN IMMEDIATE;\n" + _TABLE + ";\nPRAGMA user_version=2;\nCOMMIT;\n"

_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,127}")
_LABEL = re.compile(r"[A-Za-z0-9\u0410-\u042f\u0430-\u044f\u0401\u0451][A-Za-z0-9\u0410-\u042f\u0430-\u044f\u0401\u0451 _.,():-]{0,127}")
_FOLDER = re.compile(r"AP100/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/[1-6]")
_LAB = re.compile(r"(?:dot[-_]?)?lab[0-9]*", re.I | re.ASCII)
_DOTS = {"1", "3", "4", "9"}
_MAX_BYTES = 64 * 1024


def _match(pattern, value) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _label(value) -> bool:
    return _match(_LABEL, value) and not value.endswith(" ")


def _require(test) -> None:
    if not test:
        raise ValueError("invalid receiver configuration or storage")


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _parse(data: bytes):
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    _require(type(doc) is dict and type(doc.get("version")) is int
             and doc["version"] in (1, 2))
    names = {"version", "ready_timeout_ms", "send_timeout_ms", "lanes", "mapping"}
    if doc["version"] == 2:
        names.add("confirm_timeout_ms")
    _require(doc.keys() == names)
    ready, send = doc["ready_timeout_ms"], doc["send_timeout_ms"]
    _require(all(type(ms) is int and 1 <= ms <= 30_000 for ms in (ready, send)))
    if doc["version"] == 2:
        confirm = doc["confirm_timeout_ms"]
        _require(type(confirm) is int and 1 <= confirm <= 30_000)
    else:
        # Legacy syntax enables only the original synchronous protocol.
        # It never infers a budget or enables the confirmation port.
        _require(ready + send <= 1500)
        confirm = None
    _require(type(doc["lanes"]) is list and len(doc["lanes"]) <= 4)
    _require(type(doc["mapping"]) is list and len(doc["mapping"]) <= 128)

    lanes, contexts = {}, set()
    for entry in doc["lanes"]:
        _require(type(entry) is dict and entry.keys() == {
            "dot", "window", "chat_title", "plugin"})
        lane = Lane(**entry)
        _require(type(lane.dot) is str and lane.dot in _DOTS and lane.dot not in lanes
                 and all(map(_label, (lane.window, lane.chat_title, lane.plugin))))
        context = (lane.window, lane.chat_title)
        _require(context not in contexts)
        contexts.add(context)
        lanes[lane.dot] = lane

    routes, ids, folders = {}, set(), set()
    for entry in doc["mapping"]:
        _require(type(entry) is dict and entry.keys() == {
            "task_hash", "author", "next_id", "dot", "folder", "title", "expires"})
        dot = entry.pop("dot")
        _require(type(dot) is str and dot in lanes)
        route = _Route(lanes[dot], **entry)
        _require(_match(_HEX, route.task_hash) and _match(_ID, route.author)
                 and _match(_ID, route.next_id) and _label(route.title)
                 and type(route.expires) is int and 0 < route.expires <= 253402300799)
        folder = _FOLDER.fullmatch(route.folder) if type(route.folder) is str else None
        _require(folder and not _LAB.fullmatch(folder[1]))
        _require(route.task_hash not in routes and route.next_id not in ids
                 and (dot, route.folder) not in folders)
        routes[route.task_hash] = route
        ids.add(route.next_id)
        folders.add((dot, route.folder))
    return ready / 1000, send / 1000, None if confirm is None else confirm / 1000, routes


def _identity(path: Path, *, config=False):
    """Reject links and replacements. Ancestors and effective UID are trusted."""
    _require(path.anchor == "/" and len(path.parts) >= 3 and ".." not in path.parts
             and not any(_LAB.fullmatch(part) for part in path.parts))
    for parent in reversed(path.parents):
        directory = parent.lstat()
        _require(stat.S_ISDIR(directory.st_mode))
    info = path.lstat()
    _require(directory.st_uid == info.st_uid == os.geteuid()
             and stat.S_IMODE(directory.st_mode) == 0o700
             and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600)
    key = directory.st_dev, directory.st_ino, info.st_dev, info.st_ino
    return key + (info.st_ctime_ns, info.st_mtime_ns, info.st_size) if config else key


def _bound(request, route: _Route) -> bool:
    # approval_id already commits to the source root, slot and exact Task.
    # Neither the source nor a destination is inferred from paths or free text.
    return (type(request) is Request and type(request.kind) is str
            and request.kind == "ISSUE" and request.code is None
            and _match(_HEX, request.key) and _match(_HEX, request.digest)
            and _match(_HEX, request.task_hash) and request.task_hash == route.task_hash
            and type(request.author) is str and request.author == route.author
            and type(request.next_id) is str and request.next_id == route.next_id)


def _ready(observed, expected: Lane) -> bool:
    return (type(observed) is Readiness and observed.input_empty is True
            and observed.has_draft is False and observed.busy is False
            and all(type(getattr(observed, name)) is str
                    and getattr(observed, name) == getattr(expected, name)
                    for name in ("dot", "window", "chat_title", "plugin")))


class ReceiverHost:
    """Explicit, single-use ISSUE mappings; all other requests return None.

    A coordinated call rechecks the reservation, task and grant before
    transport effects. A route alone is never a coordinator approval. Direct
    calls require an independently trusted caller and are not interchangeable
    with coordinated ones, including after a restart.
    """

    def __init__(self, config_path: Path, db_path: Path, transport: Transport):
        self._transport = transport
        self._guard = threading.Lock()
        self._seen: set[str] = set()
        try:
            self._config, self._path = Path(config_path), Path(db_path)
            self._config_id = _identity(self._config, config=True)
            self._db_id = _identity(self._path)
            _require(self._path != self._config)
            with self._config.open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
            _require(len(data) <= _MAX_BYTES)
            self._ready_s, self._send_s, self._confirm_s, self._routes = _parse(data)
            self._policy = hashlib.sha256(data).hexdigest()
            with self._db(write=False):
                pass
        except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError, OverflowError):
            raise ValueError("invalid receiver configuration or storage") from None

    def _verify(self):
        _require(_identity(self._config, config=True) == self._config_id
                 and _identity(self._path) == self._db_id)

    @contextmanager
    def _db(self, *, write: bool):
        self._verify()
        with closing(sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True,
                                     timeout=0.05, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            _require(db.execute("PRAGMA trusted_schema").fetchone() == (0,)
                     and db.execute("PRAGMA synchronous").fetchone() == (2,)
                     and db.execute("PRAGMA user_version").fetchone() == (2,)
                     and db.execute("PRAGMA journal_mode").fetchone()[0]
                     in {"delete", "wal", "truncate", "persist"}
                     and db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
                     .fetchall() == [(_TABLE,)])
            self._verify()
            yield db
            self._verify()
            db.commit()

    @contextmanager
    def _exclusive(self):
        # Serialize access to the same operator's transport across processes.
        # Keep the lease until the actual call returns, even after a timeout.
        fd = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            _require((info.st_dev, info.st_ino) == self._db_id[:2])
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    @property
    def ack_seconds(self) -> float:
        total = self._ready_s + self._send_s
        return total if self._confirm_s is None else total + self._confirm_s

    def _route(self, request):
        if type(request) is not Request or not _match(_HEX, request.task_hash):
            return None
        route = self._routes.get(request.task_hash)
        if route is None or not _bound(request, route) or not 0 <= time.time() < route.expires:
            return None
        return route

    def _keys(self, request, source):
        data = [source, self._policy, self._db_id, request.key, request.kind,
                request.task_hash, request.author, request.code, request.next_id,
                request.digest]
        binding = hashlib.sha256(json.dumps(data).encode("ascii")).hexdigest()
        return request.key, request.task_hash, request.next_id, request.digest, binding

    def __call__(self, request: Request) -> Ack | None:
        return self._invoke(request, second=False)

    def reconcile(self, request: Request) -> Ack | None:
        """Check only a durable identified send. Never probe or send again."""
        return self._invoke(request, second=True)

    def _invoke(self, request, *, second):
        try:
            route = self._route(request)
            if route is None:
                return None
            active = _OFFER.get()
            if active is None:
                # Direct calls still require a watchdog and a separate binding.
                window = _Window.begin(self.ack_seconds, route.expires)
                call = _Call(replace(request), window, "standalone", lambda: True)
            else:
                call = active
            if not call.claim_host(self, request):
                return None
            if not second:
                with self._guard:
                    if route.next_id in self._seen:
                        return None
                    self._seen.add(route.next_id)
            operation = self._confirm if second else self._send
            if active is not None:
                return operation(replace(request), route, call)
            return call.run(lambda copy: operation(copy, route, call))
        except Exception:
            return None

    @staticmethod
    def _text(route):
        return f"Задание {route.next_id}: {route.title}\nПапка: {route.folder}"

    def _send(self, request: Request, route: _Route, call: _Call):
        call.advance(self, _Window.begin(self._ready_s, route.expires))
        keys = self._keys(request, call.source)
        with self._db(write=True) as db:
            db.execute("INSERT INTO intents(request_key,task_hash,next_id,digest,binding) "
                       "VALUES(?,?,?,?,?)", keys)
        # No transaction or SQLite write lock spans either transport call.
        # The lease remains held until the actual call returns, even on timeout.
        with self._exclusive():
            lane = replace(route.lane)
            readiness, send = self._transport.readiness, self._transport.send
            self._verify()
            if not callable(send) or not call.allowed():
                return None
            if not _ready(readiness(lane), route.lane) or lane != route.lane:
                return None
            with self._db(write=False) as db:
                _require(db.execute(
                    "SELECT state,message_id FROM intents WHERE request_key=? "
                    "AND task_hash=? AND next_id=? AND digest=? AND binding=?", keys
                ).fetchone() == ("INTENT", None))
            if not call.allowed():
                return None
            self._verify()
            call.advance(self, _Window.begin(self._send_s, route.expires))
            if not call.current():
                return None
            proof = send(lane, self._text(route))
            if lane != route.lane or not call.current():
                return None
            if type(proof) is Pending and self._confirm_s is not None:
                if not _match(_ID, proof.message_id):
                    return None
                # Start the confirmation clock NOW, not at the next invocation.
                window = call.window.intersect(_Window.begin(self._confirm_s, route.expires))
                if not call.allowed():
                    return None
                with self._db(write=True) as db:
                    _require(call.current() and window.remaining())
                    changed = db.execute(
                        "UPDATE intents SET state='PENDING',message_id=?,opened=?,started=?,"
                        "confirm_by=?,confirm_cutoff=? WHERE request_key=? AND task_hash=? "
                        "AND next_id=? AND digest=? AND binding=? AND state='INTENT' "
                        "AND message_id IS NULL",
                        (proof.message_id, window.opened, window.started, window.deadline,
                         window.cutoff, *keys))
                    _require(changed.rowcount == 1 and call.current() and window.remaining())
                return None
            if (type(proof) is not Delivery or proof.confirmed is not True
                    or proof.error is not None or not _match(_ID, proof.message_id)):
                return None
            return self._confirmed(request, call, keys, proof.message_id, second=False)

    def _pending(self, request: Request, source: str):
        route = self._route(request)
        if route is None or self._confirm_s is None:
            return None
        with self._db(write=False) as db:
            row = db.execute(
                "SELECT message_id,opened,started,confirm_by,confirm_cutoff FROM intents "
                "WHERE request_key=? AND task_hash=? AND next_id=? AND digest=? "
                "AND binding=? AND state='PENDING'", self._keys(request, source)
            ).fetchone()
        if row is None or not _match(_ID, row[0]):
            return None
        window = _Window(*row[1:])
        if (not window.remaining() or window.deadline > route.expires
                or window.deadline - window.opened > self._confirm_s + 0.000001
                or window.cutoff - window.started > self._confirm_s + 0.000001):
            return None
        return row[0], window

    def _confirm(self, request: Request, route: _Route, call: _Call):
        pending = self._pending(request, call.source)
        if pending is None:
            return None
        message_id, window = pending
        call.advance(self, window)
        keys = self._keys(request, call.source)
        with self._exclusive():
            # CHECKING is a second permanent fence. An interruption, timeout,
            # missing method or bad proof cannot re-open this read-only attempt.
            with self._db(write=True) as db:
                _require(call.current())
                changed = db.execute(
                    "UPDATE intents SET state='CHECKING' WHERE request_key=? "
                    "AND task_hash=? AND next_id=? AND digest=? AND binding=? "
                    "AND state='PENDING' AND message_id=? AND opened=? AND started=? "
                    "AND confirm_by=? AND confirm_cutoff=?",
                    (*keys, message_id, window.opened, window.started,
                     window.deadline, window.cutoff))
                _require(changed.rowcount == 1 and call.current())
            lane = replace(route.lane)
            confirm = self._transport.confirm
            self._verify()
            if not call.allowed():
                return None
            proof = confirm(replace(request), lane, self._text(route), message_id)
            if (lane != route.lane or type(proof) is not Confirmation
                    or not _match(_ID, proof.message_id) or proof.message_id != message_id
                    or not _matches(Ack(proof.request, "ACCEPTED"), request)):
                return None
            return self._confirmed(request, call, keys, message_id, second=True)

    def _confirmed(self, request, call, keys, message_id, *, second):
        if not call.allowed():
            return None
        previous = ("CHECKING", message_id) if second else ("INTENT", None)
        with self._db(write=True) as db:
            _require(call.current())
            changed = db.execute(
                "UPDATE intents SET state='CONFIRMED',message_id=? WHERE request_key=? "
                "AND task_hash=? AND next_id=? AND digest=? AND binding=? "
                "AND state=? AND message_id IS ?", (message_id, *keys, *previous))
            _require(changed.rowcount == 1 and call.current())
        return Ack(request, "ACCEPTED") if call.allowed() else None
