"""Private 0.8.0, opt-in, one-way local Control projection. No transport is installed.

The public task runner must never call or depend on this module. The owner-side
composition root may serve a scoped observation on a separate local observer lane.
Client input cannot select an endpoint, grant, clock, peer identity or event text.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
import re
from typing import Protocol


class Delivery(Enum):
    DISABLED = "disabled"
    DISCONNECTED = "disconnected"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    SENT = "sent"
    UNKNOWN = "unknown"  # ambiguous commit or lease close; do not resend automatically


@dataclass(frozen=True, slots=True)
class Scope:
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    operation: str
    path: str


@dataclass(frozen=True, slots=True)
class Peer:
    """Trusted attestation of this local endpoint; never construct from client data."""
    connection: object
    owner: str
    local: bool
    authenticated: bool
    control_opt_in: bool


@dataclass(frozen=True, slots=True)
class Observation:
    """Captured by the host for the exact task/path, not reconstructed from logs."""
    scope: Scope
    epoch: int  # host changes it on every relevant authority, state or binding change
    grant: dict
    event: str
    stop: str
    result: str


@dataclass(frozen=True, slots=True)
class Fence:
    """Local only. Never encode or transmit this authorization material to Control."""
    scope: Scope
    epoch: int
    grant_sha256: str
    observed_utc: int
    expires: int


class Channel(Protocol):
    def peer(self) -> Peer:
        """Inspect the actual pinned local connection and owner-only subscription."""
        ...

    def utc(self) -> int: ...

    def observe(self, scope: Scope) -> Observation:
        """Verify active grant/registry, isolation and task binding, or refuse.
        Return the exact scope object only after an authoritative lookup matches.
        Never accept child, model or private Control claims as evidence.
        """
        ...

    def send_if_current(self, connection: object, fence: Fence, public_bytes: bytes) -> bool:
        """Trusted nonblocking handoff to the SAME local owner-only connection.
        Atomically recheck peer, subscription, scope, epoch, isolated copy, current
        grant digest, monotonic UTC and expiry (now < expires) under durable
        revocation/authority fence at handoff. No redirection, queue, retries or
        exceptions with logged payloads. True = accepted; False = definitely unsent.
        Unknown outcome must raise. Never send without these guarantees.
        """
        ...


class LocalHost(Protocol):
    def open(self, connection: object) -> AbstractContextManager[Channel | None]:
        """Pin a pre-existing, non-rebindable local connection. None = disconnected.
        Bounded, read-only host transaction, not a discovery or connection factory.
        """
        ...


class _Reject(ValueError):
    pass


def _need(ok: bool) -> None:
    if not ok:
        raise _Reject("refused")


def _number(value: object, maximum: int) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _keys(value: object, names: tuple[str, ...]) -> dict:
    _need(type(value) is dict and len(value) == len(names))
    fields = value.copy()
    _need(all(type(k) is str for k in fields) and fields.keys() == set(names))
    return fields


def _ident(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value) is not None


def _path(v: object) -> bool:
    if type(v) is not str or not 1 <= len(v) <= 1024:
        return False
    parts = v.split("/")
    return len(parts) <= 32 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith(".")
        and p.split(".", 1)[0].upper() not in ("CON", "NUL", "AUX", "PRN")
        and not re.fullmatch(r"(?:COM|LPT)[1-9]", p.split(".", 1)[0], re.I)
        for p in parts
    )


_IDS = ("owner", "actor", "project", "task", "revision")
_MAX_UTC = 253402300799
_EVENTS = ("queued", "started", "rights_changed", "stop_requested", "stopped",
           "result_recorded", "closed", "unknown")
_STOP = ("clear", "requested", "stopped", "unknown")
_RESULTS = ("pending", "succeeded", "failed", "cancelled", "blocked", "unknown")


def _member(value: object, allowed: tuple[str, ...]) -> bool:
    return type(value) is str and value in allowed


def _request(value: object) -> Scope:
    d = _keys(value, _IDS + ("operation", "path"))
    _need(all(_ident(d[k]) for k in _IDS[:4]))
    _need(type(d["revision"]) is str and re.fullmatch(r"[0-9a-f]{64}", d["revision"]) is not None)
    _need(_member(d["operation"], ("read",)) and _path(d["path"]))
    return Scope(*(d[k] for k in _IDS), d["operation"], d["path"])


def _canon(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _checked_list(value, validate):
    _need(type(value) in (tuple, list) and 1 <= len(value) <= 256)
    items = tuple(value)
    _need(all(validate(x) for x in items) and len(set(items)) == len(items))
    return items


def _projection(req: Scope, obs: Observation, now: int) -> tuple[Fence, bytes]:
    _need(type(obs) is Observation and obs.scope is req and _number(obs.epoch, 2**63 - 1))
    g = _keys(obs.grant, _IDS + ("expires", "operations", "paths"))
    _need(all(type(g[k]) is str and g[k] == getattr(req, k) for k in _IDS))
    expires = g["expires"]
    _need(_number(expires, _MAX_UTC) and now < expires)
    ops = _checked_list(g["operations"], lambda x: _member(x, ("read", "write")))
    paths = _checked_list(g["paths"], _path)
    _need(req.operation in ops and req.path in paths)
    event, stop, result = obs.event, obs.stop, obs.result
    _need(_member(event, _EVENTS) and _member(stop, _STOP) and _member(result, _RESULTS))
    if event == "stop_requested":
        _need(stop == "requested")
    if event == "stopped":
        _need(stop == "stopped")
    if event == "result_recorded":
        _need(result in ("succeeded", "failed", "cancelled", "blocked"))
    # Pin original array order, not a sorted membership set. Only immutable,
    # validated scalar values enter the local digest. This is not authentication.
    bound = {k: getattr(req, k) for k in _IDS}
    bound.update(expires=expires, operations=ops, paths=paths)
    fence = Fence(req, obs.epoch, sha256(_canon(bound)).hexdigest(), now, expires)
    # Rights describe this verified grant at this path, NOT authority to act.
    # No ID/hash, timing, arbitrary text, path, diagnostic or raw event on wire.
    payload = {"v": 1, "event": event, "stop": stop, "result": result,
               "rights": {"read": True, "write": "write" in ops}}
    return fence, _canon(payload)


@dataclass(frozen=True, slots=True)
class Control:
    """Construct only in the trusted local host, not from RPC arguments."""
    enabled: bool = False
    host: LocalHost | None = None

    def publish(self, connection: object, request: dict) -> Delivery:
        """One observation, no task mutation and no automatic retry."""
        if self.enabled is not True:
            return Delivery.DISABLED
        if self.host is None or connection is None:
            return Delivery.DISCONNECTED
        attempted = False
        # Do not let a context manager suppress failures into a success. No
        # exception message, repr, raw callback result, or lower-layer log is exposed.
        outcome = Delivery.UNAVAILABLE
        try:
            req = _request(request)
            with self.host.open(connection) as channel:
                if channel is None:
                    return Delivery.DISCONNECTED
                peer = channel.peer()
                _need(type(peer) is Peer and peer.connection is connection
                      and peer.local is True and peer.authenticated is True
                      and peer.control_opt_in is True and type(peer.owner) is str
                      and peer.owner == req.owner)
                now = channel.utc()
                _need(_number(now, _MAX_UTC))
                fence, payload = _projection(req, channel.observe(req), now)
                final = channel.utc()
                _need(_number(final, _MAX_UTC) and now <= final < fence.expires)
                # Record the high-water clock, including the second preflight read.
                fence = Fence(req, fence.epoch, fence.grant_sha256, final, fence.expires)
                attempted = True
                outcome = Delivery.UNKNOWN
                receipt = channel.send_if_current(connection, fence, payload)
                if receipt is True:
                    outcome = Delivery.SENT
                elif receipt is False:
                    outcome = Delivery.DENIED
        except _Reject:
            return Delivery.UNKNOWN if attempted else Delivery.DENIED
        except Exception:
            return Delivery.UNKNOWN if attempted else Delivery.UNAVAILABLE
        return outcome
