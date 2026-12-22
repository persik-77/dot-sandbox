"""Opt-in local 0.8.0 telemetry. No probes, persistence, process or network I/O."""
from __future__ import annotations

from collections import deque
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
import hashlib
import hmac
import json
import re
import secrets
import sys
from threading import Lock
from typing import Protocol, TextIO


class MetricsDenied(ValueError):
    """Fixed diagnostic; never copy adapter, input, or grant text here."""


def _check(ok):
    if not ok:
        raise MetricsDenied("metrics unavailable")


_IDS = ("owner", "actor", "project", "task", "revision")
_READ = "metrics.read"
_RECORD = "metrics.record"
_PATH = "metrics/task"
_MAX = (1 << 63) - 1


def _uint(v, cap=_MAX):
    return type(v) is int and 0 <= v <= cap


def _word(v):
    return type(v) is str and 0 < len(v) <= 96 and re.fullmatch(r"[a-zA-Z0-9._:-]+", v) is not None


def _path(v):
    return (type(v) is str and 0 < len(v) <= 512 and
            all(_word(part) and part not in (".", "..") for part in v.split("/")))


def _canon(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _fields(d, keys):
    _check(type(d) is dict and len(d) == len(keys) and
           all(type(k) is str and k in keys for k in d))


def _list(v, check):
    _check(type(v) is list and 1 <= len(v) <= 64)
    values = tuple(v)
    _check(1 <= len(values) <= 64 and all(check(x) for x in values) and
           len(set(values)) == len(values))
    return list(values)


def _scope(grant, request, op):
    _fields(grant, (*_IDS, "expires", "operations", "paths"))
    _fields(request, (*_IDS, "operation", "path"))
    req = {k: request[k] for k in (*_IDS, "operation", "path")}
    g = {k: grant[k] for k in _IDS}
    for k in _IDS:
        x = req[k]
        _check((_word(x) or (k == "revision" and _uint(x))) and
               type(g[k]) is type(x) and g[k] == x)
    g.update(expires=grant["expires"], operations=_list(grant["operations"], _word),
             paths=_list(grant["paths"], _path))
    _check(_uint(g["expires"]) and type(req["operation"]) is str and req["operation"] == op
           and type(req["path"]) is str and req["path"] == _PATH
           and op in g["operations"] and _PATH in g["paths"])
    return _canon(g), _canon({"grant": g, "request": req}), g["expires"]


@dataclass(frozen=True, slots=True)
class Snapshot:
    # CPU, wall and output are cumulative for this execution. RAM, disk and
    # process count are live gauges. No PIDs, file names, output text or labels.
    serial: int
    utc: int
    cpu_us: int
    ram_bytes: int
    disk_bytes: int
    pids: int
    wall_ms: int
    output_bytes: int
    phase: str
    steps_done: int
    steps_total: int | None
    ahead: int | None  # tasks ahead of this queued task; None when not known


@dataclass(frozen=True, slots=True)
class Observation:
    scope_sha256: str
    snapshot: Snapshot


class HeldTask(Protocol):
    scope_sha256: str

    def utc(self) -> int: ...
    def observe(self) -> Observation: ...


class LocalAuthority(Protocol):
    def hold(self, scope: bytes, /) -> AbstractContextManager[HeldTask]:
        """Authenticate owner/caller and exact live grant under a local fence.
        Reject expired, revoked, superseded or unverified scope/isolation; consult
        durable authoritative state even after restart. Bind observe() to verified
        task accounting and queue only. Hold these facts stable until context exit.
        An echoed digest or caller-supplied authorization flag is not an authority.
        """
        ...


def _row(o, pin, start, end, age):
    _check(type(o) is Observation and type(o.scope_sha256) is str and o.scope_sha256 == pin
           and type(o.snapshot) is Snapshot)
    s = o.snapshot
    # Detach values from the provider's object; no provider-owned object is retained.
    r = Snapshot(s.serial, s.utc, s.cpu_us, s.ram_bytes, s.disk_bytes, s.pids,
                 s.wall_ms, s.output_bytes, s.phase, s.steps_done, s.steps_total, s.ahead)
    _check(all(_uint(x) for x in (r.serial, r.utc, r.cpu_us, r.ram_bytes, r.disk_bytes,
                                  r.pids, r.wall_ms, r.output_bytes, r.steps_done)))
    _check(r.serial > 0 and end - age <= r.utc <= end and start <= end)
    _check(type(r.phase) is str and r.phase in ("queued", "running", "finished", "stopped"))
    _check(r.steps_total is None or (_uint(r.steps_total) and r.steps_done <= r.steps_total))
    _check(r.ahead is None or (r.phase == "queued" and _uint(r.ahead)))
    _check(r.phase != "queued" or r.steps_done == 0)
    _check(r.phase != "finished" or r.steps_total is None or r.steps_done == r.steps_total)
    return r


def _next(prev, r):
    # A retained stream represents one attempt. Re-admission requires a distinct
    # authority-issued grant/revision, not a local reset or an inferred restart.
    _check(r.serial > prev.serial and r.utc >= prev.utc and
           prev.phase not in ("finished", "stopped") and
           not (prev.phase == "running" and r.phase == "queued"))
    _check(r.cpu_us >= prev.cpu_us and r.wall_ms >= prev.wall_ms and
           r.output_bytes >= prev.output_bytes and r.steps_done >= prev.steps_done)
    _check(prev.steps_total is None or r.steps_total == prev.steps_total)


@dataclass(slots=True)
class _Stream:
    expiry: int
    rows: deque[Snapshot]


class Monitor:
    """Bounded process-local history; optional trusted host object, not a worker."""

    def __init__(self, *, enabled=False, authority: LocalAuthority | None = None,
                 tasks=32, samples=32, retention_s=900, max_age_s=30):
        _check(type(enabled) is bool and type(tasks) is int and 1 <= tasks <= 128 and
               type(samples) is int and 1 <= samples <= 128 and
               type(retention_s) is int and 1 <= retention_s <= 86400 and
               type(max_age_s) is int and 0 <= max_age_s < retention_s)
        _check(not enabled or authority is not None)
        self._authority = authority if enabled else None
        self._key = secrets.token_bytes(32) if enabled else b""
        self._tasks, self._samples = tasks, samples
        self._ttl, self._age = retention_s, max_age_s
        self._streams: dict[bytes, _Stream] = {}
        self._floor = 0
        self._lock = Lock()

    def record(self, grant: dict, request: dict) -> None:
        self._access(grant, request, _RECORD)

    def history(self, grant: dict, request: dict) -> tuple[Snapshot, ...]:
        return self._access(grant, request, _READ)

    def _access(self, grant, request, op):
        try:
            with self._lock:
                _check(self._authority is not None)
                encoded, wire, expiry = _scope(grant, request, op)
                key = hmac.digest(self._key, b"metrics080/v1\0" + encoded, "sha256")
                pin = hashlib.sha256(wire).hexdigest()
                ready = False
                # Stage only. A failed/suppressed exception or failed context exit
                # cannot publish a sample or return a previously computed result.
                with self._authority.hold(wire) as held:
                    _check(type(held.scope_sha256) is str and held.scope_sha256 == pin)
                    start = held.utc()
                    _check(_uint(start) and self._floor <= start < expiry)
                    obs = held.observe() if op == _RECORD else None
                    end = held.utc()
                    _check(_uint(end) and start <= end < expiry)
                    entry = self._streams.get(key)
                    live = tuple(r for r in entry.rows if end - r.utc < self._ttl) if entry else ()
                    if op == _RECORD:
                        row = _row(obs, pin, start, end, self._age)
                        if live:
                            _next(live[-1], row)
                        if not live:
                            _check(sum(e.expiry > end and end - e.rows[-1].utc < self._ttl
                                       for e in self._streams.values()) < self._tasks)
                    ready = True
                _check(ready)
                self._floor = end
                for k, e in tuple(self._streams.items()):
                    while e.rows and end - e.rows[0].utc >= self._ttl:
                        e.rows.popleft()
                    if e.expiry <= end or not e.rows:
                        del self._streams[k]
                if op == _READ:
                    return tuple(replace(r) for r in live)
                entry = self._streams.get(key)
                if entry is None:
                    entry = _Stream(expiry, deque(maxlen=self._samples))
                    self._streams[key] = entry
                entry.rows.append(row)
                return None
        except Exception:
            pass
        raise MetricsDenied("metrics unavailable")


class LocalView(Protocol):
    def context(self) -> tuple[Monitor, dict, dict]:
        """Resolve the current authenticated task locally. Never accept CLI identities."""
        ...


def main(argv=None, *, view: LocalView | None = None, stdout: TextIO | None = None,
         stderr: TextIO | None = None) -> int:
    """Offline schema help, or authorized current-task summaries under a local host."""
    args = sys.argv[1:] if argv is None else argv
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    try:
        if args in ([], ["--help"]):
            line = "metrics: schema | latest | history (task reads require a local authenticated host)"
        elif args == ["schema"]:
            line = _canon({"fields": list(Snapshot.__dataclass_fields__), "version": 1}).decode()
        else:
            _check(args in (["latest"], ["history"]) and view is not None)
            monitor, grant, request = view.context()
            _check(type(monitor) is Monitor)
            rows = monitor.history(grant, request)
            payload = ([asdict(r) for r in rows] if args == ["history"] else
                       asdict(rows[-1]) if rows else None)
            line = _canon(payload).decode()
        _check(out.write(line + "\n") == len(line) + 1)
        return 0
    except Exception:
        pass
    err.write("metrics unavailable\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
