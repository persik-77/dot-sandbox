"""Opt-in 0.8.0 host-only scheduler. No discovery, account switching or transport defaults.

A channel is a physically distinct, already authorized disposable parent on the ONE
configured account. Client strings cannot select a transport or create authority.
All data is in memory. An indeterminate exchange permanently fences the lane.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, ContextManager, Iterator, Protocol


class Refused(RuntimeError):
    """Fixed diagnostic. No untrusted text, paths or credentials in messages."""


def _need(ok: object) -> None:
    if not ok:
        raise Refused("session operation refused")


def _id(x: object) -> bool:
    return type(x) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", x) is not None


def _hex(x: object) -> bool:
    return type(x) is str and re.fullmatch("[0-9a-f]{64}", x) is not None


def _path(x: object) -> bool:
    if type(x) is not str or len(x) > 1024:
        return False
    parts = x.split("/")
    return len(parts) <= 32 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith(".")
        and p.split(".")[0].upper() not in ("CON", "NUL", "AUX", "PRN")
        and not re.fullmatch(r"(COM|LPT)[1-9]", p.split(".")[0], re.I) for p in parts)


def _json(x: object) -> bytes:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _sha(x: bytes) -> str:
    return hashlib.sha256(x).hexdigest()


def _utc() -> int:
    return int(time.time())


def _text(x: object) -> bool:
    if type(x) is not str or not (0 < len(x) <= 32768):
        return False
    try:
        return len(x.encode("utf-8")) <= 32768
    except UnicodeError:
        return False


@dataclass(frozen=True, slots=True)
class Route:
    account: str
    channel: str
    parent: str


@dataclass(frozen=True, slots=True, repr=False)
class Scope:
    grant: bytes
    request: bytes
    task: str
    path: str
    expires: int


def _scope(grant: dict, request: dict) -> Scope:
    """Snapshot without retaining mutable caller dictionaries. One pinned read scope."""
    identity = ("owner", "actor", "task", "project", "revision")
    _need(type(grant) is dict and type(request) is dict)
    try:
        # Only known primitive fields are serialized; reject non-data and subclasses.
        _need(set(grant) == {*identity, "expires", "operations", "paths"})
        _need(set(request) == {*identity, "operation", "path"})
        g, r = dict(grant), dict(request)
        for k in ("operations", "paths"):
            _need(type(g[k]) is list and 0 < len(g[k]) <= 256)
            g[k] = list(g[k])
        _need(all(_id(g[k]) and _id(r[k]) for k in identity[:-1]))
        _need(_hex(g["revision"]) and _hex(r["revision"]))
        _need(all(g[k] == r[k] for k in identity))
        _need(type(g["expires"]) is int and 0 <= g["expires"] < 2**63)
        _need(all(type(v) is str and v in ("read", "write") for v in g["operations"]))
        _need(all(_path(v) for v in g["paths"]))
        _need(all(g[k] == sorted(set(g[k])) for k in ("operations", "paths")))
        _need(type(r["operation"]) is str and r["operation"] == "read" and "read" in g["operations"])
        _need(_path(r["path"]) and r["path"] in g["paths"])
        return Scope(_json(g), _json(r), g["task"], r["path"], g["expires"])
    except (ValueError, KeyError, TypeError, RuntimeError):
        raise Refused("invalid session scope") from None


@dataclass(frozen=True, slots=True, repr=False)
class Attachment:
    """One exact sanitized copy of the scoped file, never a path for a driver to open."""
    path: str
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True, repr=False)
class Job:
    name: str
    prompt: str
    attachment: Attachment | None


@dataclass(frozen=True, slots=True, repr=False)
class Turn:
    job: str
    prompt: str
    answer: str


@dataclass(frozen=True, slots=True, repr=False)
class Frame:
    route: Route
    session: str
    attempt: str
    job: Job
    prior: tuple[Turn, ...]
    scope_sha256: str


@dataclass(frozen=True, slots=True, repr=False)
class Reply:
    route: Route
    session: str
    attempt: str
    job: str
    scope_sha256: str
    text: str


class Authority(Protocol):
    def lease(self, *, principal: object, route: Route, session: str, scope: Scope, action: str,
              evidence: object, now: int) -> ContextManager[bool]:
        """Trusted host, never model or wire input. Exact True, default deny.

        Authenticate principal. Reserve a never-reused disposable parent/channel for
        this epoch at open; guard against other instances and restart reuse. Verify
        the same epoch for every action. Require fixed account, local isolated
        copy, persistent unrevoked grant, exact scoped bytes and current expiry. Check
        the specific action; on enqueue/dispatch verify bytes, pins and sanitization.
        On commit verify actual bound transport provenance, not reply labels alone.
        Serialize revocation at publication/observation boundaries. Concurrent leases
        must coexist. Do not call back into this provider. A granted lease releases
        without error and never suppresses exceptions.
        """
        ...


class Endpoint(Protocol):
    def exchange(self, frame: Frame, /) -> Reply:
        """Pre-bound LOCAL adapter only. No account selection, rebinding or retries.

        Check fixed physical route, deadline and durable permission immediately at
        the actual delivery point; the outer lease fences revocation while in use.
        Return only an authenticated session/attempt-bound response from that route.
        """
        ...


@dataclass(frozen=True, slots=True, repr=False)
class Lane:
    route: Route
    endpoint: Endpoint


class Handle:
    """Process-local object-identity key, not client authentication."""
    __slots__ = ()


@dataclass(slots=True, repr=False)
class _State:
    lane: Lane
    scope: Scope
    session: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    queue: deque[Job] = field(default_factory=deque)
    seen: set[str] = field(default_factory=set)
    history: list[Turn] = field(default_factory=list)
    cache: dict[str, str] = field(default_factory=dict)
    active: Frame | None = None
    fenced: bool = False


class SessionProvider:
    """Host config constructs at most one owner-scoped instance per reserved lane set."""
    def __init__(self, *, account: str, lanes: tuple[Lane, ...] = (),
                 authority: Authority | None = None, enabled: bool = False,
                 clock: Callable[[], int] = _utc):
        _need(type(enabled) is bool and _id(account) and callable(clock))
        self._enabled, self._auth, self._clock = enabled, authority, clock
        self._lock = threading.Lock()
        self._opening = threading.Lock()
        self._lanes: dict[str, Lane] = {}
        self._states: dict[Handle, _State] = {}
        if not enabled:
            return
        _need(authority is not None and callable(getattr(authority, "lease", None)))
        _need(type(lanes) is tuple and 0 < len(lanes) <= 32)
        parents, endpoints = set(), set()
        for lane in lanes:
            _need(type(lane) is Lane and type(lane.route) is Route)
            route = lane.route
            _need(_id(route.account) and route.account == account and _id(route.channel) and _id(route.parent))
            _need(route.channel not in self._lanes and route.parent not in parents)
            _need(id(lane.endpoint) not in endpoints and callable(getattr(lane.endpoint, "exchange", None)))
            self._lanes[route.channel] = lane
            parents.add(route.parent)
            endpoints.add(id(lane.endpoint))

    def _now(self, s: _State) -> int:
        n = self._clock()
        _need(type(n) is int and 0 <= n < s.scope.expires)
        return n

    @contextmanager
    def _permit(self, s: _State, principal: object, action: str, evidence: object) -> Iterator[None]:
        _need(self._enabled and self._auth is not None and principal is not None)
        try:
            with self._auth.lease(principal=principal, route=s.lane.route, session=s.session, scope=s.scope,
                                  action=action, evidence=evidence, now=self._now(s)) as attested:
                _need(attested is True)
                self._now(s)  # a blocking acquisition might have consumed the remaining time
                yield
        except Exception:
            raise Refused("session operation refused") from None

    @contextmanager
    def _held(self, s: _State, principal: object, action: str, evidence: object) -> Iterator[None]:
        with self._permit(s, principal, action, evidence), s.lock:
            self._now(s)
            yield

    def open(self, principal: object, channel: str, grant: dict, request: dict) -> Handle:
        _need(self._enabled and _id(channel))
        scope = _scope(grant, request)
        lane = self._lanes.get(channel)  # configuration is sealed after construction
        _need(lane is not None)
        state = _State(lane, scope, secrets.token_hex(16))
        # Serialize admission only; unrelated running lanes never wait on this gate.
        with self._opening:
            with self._lock:
                _need(not any(s.lane is lane or s.scope.task == scope.task for s in self._states.values()))
            with self._permit(state, principal, "open", None), self._lock:
                self._now(state)
                h = Handle()
                self._states[h] = state
            return h

    def _state(self, h: Handle) -> _State:
        _need(self._enabled and type(h) is Handle)
        with self._lock:
            s = self._states.get(h)
        _need(s is not None)
        return s

    def enqueue(self, principal: object, h: Handle, name: str, prompt: str,
                attachment: Attachment | None = None) -> None:
        s = self._state(h)
        _need(_id(name) and _text(prompt))
        if attachment is not None:
            _need(type(attachment) is Attachment and _path(attachment.path) and attachment.path == s.scope.path)
            _need(type(attachment.data) is bytes and 0 < len(attachment.data) <= 262144)
            _need(_hex(attachment.sha256) and _sha(attachment.data) == attachment.sha256)
        job = Job(name, prompt, attachment)
        with self._held(s, principal, "enqueue", job):
            _need(not s.fenced and name not in s.seen and len(s.seen) < 128 and len(s.queue) < 16)
            s.queue.append(job)
            s.seen.add(name)

    @staticmethod
    def _fence(s: _State) -> None:
        # A late response or unknown send can have changed the remote context.
        # Do not silently resume an already contaminated parent.
        s.fenced = True
        s.active = None
        s.queue.clear()
        s.history.clear()
        s.cache.clear()

    def cancel(self, principal: object, h: Handle, name: str) -> None:
        _need(_id(name))
        s = self._state(h)
        with self._held(s, principal, "cancel", name):
            _need(not s.fenced)
            if s.active is not None and s.active.job.name == name:
                self._fence(s)
                return
            for job in s.queue:
                if job.name == name:
                    s.queue.remove(job)
                    return
            raise Refused("no cancellable job")

    def run_one(self, principal: object, h: Handle) -> str:
        """Dispatch the FIFO head once; no automatic retry or fallback after any error."""
        s = self._state(h)
        with self._held(s, principal, "claim", None):
            _need(not s.fenced and s.active is None and bool(s.queue))
            frame = Frame(s.lane.route, s.session, secrets.token_hex(16), s.queue[0],
                          tuple(s.history), _sha(_json([s.scope.grant.decode(), s.scope.request.decode()])))
            s.queue.popleft()
            s.active = frame
        committed = False
        try:
            # Never hold the scheduler or lane lock across endpoint work. Cancelling an
            # active delivery can fence but cannot undo bytes a driver might have seen.
            with self._permit(s, principal, "dispatch", frame):
                with s.lock:
                    self._now(s)
                    _need(not s.fenced and s.active is frame)
                reply = s.lane.endpoint.exchange(frame)
            with self._held(s, principal, "commit", (frame, reply)):
                _need(not s.fenced and s.active is frame and type(reply) is Reply)
                _need(type(reply.route) is Route and all(_id(v) for v in (
                    reply.route.account, reply.route.channel, reply.route.parent)))
                _need(reply.route == frame.route and type(reply.session) is str and reply.session == frame.session)
                _need(type(reply.attempt) is str and reply.attempt == frame.attempt)
                _need(_id(reply.job) and reply.job == frame.job.name)
                _need(_hex(reply.scope_sha256) and reply.scope_sha256 == frame.scope_sha256 and _text(reply.text))
                turn = Turn(frame.job.name, frame.job.prompt, reply.text)
                s.history.append(turn)
                s.cache[turn.job] = turn.answer
                s.active = None
                committed = True
            return frame.job.name  # payload only via separately authorized lookup
        finally:
            if not committed:
                with s.lock:
                    if s.active is frame:
                        self._fence(s)

    def answer(self, principal: object, h: Handle, name: str) -> str:
        _need(_id(name))
        s = self._state(h)
        with self._held(s, principal, "answer", name):
            _need(not s.fenced and name in s.cache)
            return s.cache[name]

    def history(self, principal: object, h: Handle) -> tuple[Turn, ...]:
        s = self._state(h)
        with self._held(s, principal, "history", None):
            _need(not s.fenced)
            return tuple(s.history)
