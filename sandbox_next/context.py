"""Opt-in Hermes context transfer for a pinned, isolated local receiver (Python 3.11+).

Only the injected owner-side port may establish authority or report receiver state.
A digest is an equality check, not authorization. Nothing here opens a file or URL.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
import hashlib
import json
import re
from threading import Lock
from time import time
from typing import Callable, Literal, Protocol


class ContextDenied(ValueError):
    """No customer input, paths or underlying exception details in the message."""


def _need(ok: object) -> None:
    if not ok:
        raise ContextDenied("context unavailable")


def canonical(obj: object) -> bytes:
    """Canonical JSON for already-parsed JSON values. Not a raw request parser."""
    try:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError):
        raise ContextDenied("invalid JSON value") from None


def _decode(raw: bytes) -> object:
    _need(type(raw) is bytes and 0 < len(raw) <= 4 * 1024 * 1024)
    obj = json.loads(raw.decode("utf-8"))
    # Reject duplicate keys, alternate encodings and invalid Unicode/numbers.
    _need(canonical(obj) == raw)
    return obj


def _hash(obj: object) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def _pin(x: object) -> bool:
    return type(x) is str and re.fullmatch(r"[a-f0-9]{64}", x) is not None


def _label(x: object) -> bool:
    return type(x) is str and 0 < len(x) <= 512 and x == x.strip() and x.isprintable()


def _path(x: object) -> bool:
    if not _label(x):
        return False
    parts = x.split("/")
    return len(parts) <= 32 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith(".")
        and p.split(".")[0].upper() not in ("CON", "PRN", "AUX", "NUL")
        and not re.fullmatch(r"(COM|LPT)[1-9]", p.split(".")[0], re.I)
        for p in parts)


def _time(x: object) -> bool:
    return type(x) is int and 0 <= x < 2**63


def _message(m: object) -> None:
    _need(type(m) is dict and "role" in m and "content" in m)
    role = m["role"]
    if role in ("system", "developer", "user"):
        _need(set(m) == {"role", "content"} and type(m["content"]) is str and m["content"])
    elif role == "tool":
        _need(set(m) == {"role", "content", "tool_call_id"} and
              _label(m["tool_call_id"]) and type(m["content"]) is str)
    elif role == "assistant":
        if "tool_calls" not in m:
            _need(set(m) == {"role", "content"} and type(m["content"]) is str)
        else:
            _need(set(m) == {"role", "content", "tool_calls"} and
                  (m["content"] is None or type(m["content"]) is str))
            calls = m["tool_calls"]
            _need(type(calls) is list and 1 <= len(calls) <= 256)
            ids = set()
            for c in calls:
                _need(type(c) is dict and set(c) == {"id", "type", "function"} and
                      _label(c["id"]) and c["id"] not in ids and c["type"] == "function")
                ids.add(c["id"])
                f = c["function"]
                _need(type(f) is dict and set(f) == {"name", "arguments"} and
                      _label(f["name"]) and type(f["arguments"]) is str)
    else:
        _need(False)


def _check_envelope(raw: bytes) -> tuple[dict, list, str]:
    e = _decode(raw)
    ids = {"owner", "actor", "project", "task", "revision"}
    _need(type(e) is dict and set(e) == {"grant", "request", "thread", "model", "effort",
                                         "permissions", "tools", "files", "settings", "messages"})
    g, r = e["grant"], e["request"]
    _need(type(g) is dict and set(g) == ids | {"expires", "operations", "paths"})
    _need(type(r) is dict and set(r) == ids | {"operation", "path"})
    _need(all(_label(g[k]) and r[k] == g[k] for k in ids) and _pin(g["revision"]))
    _need(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", g[k])
              for k in ("owner", "actor", "project", "task")))
    _need(_time(g["expires"]) and r["operation"] == "read")
    ops, paths = g["operations"], g["paths"]
    _need(type(ops) is list and ops in (["read"], ["read", "write"]))
    _need(type(paths) is list and 0 < len(paths) <= 256 and all(_path(p) for p in paths))
    _need(paths == sorted(set(paths)) and r["path"] in paths)
    _need(all(_label(e[k]) for k in ("thread", "model", "effort")))
    _need(type(e["permissions"]) is dict and e["permissions"] and
          type(e["settings"]) is dict and e["settings"])
    _need(type(e["tools"]) is list and all(type(t) is dict and t for t in e["tools"]))
    _need(type(e["files"]) is dict and all(p in paths and _pin(h) for p, h in e["files"].items()))
    ms = e["messages"]
    _need(type(ms) is list and 2 <= len(ms) <= 8192)
    for m in ms:
        _message(m)
    _need(ms[0]["role"] == "system" and ms[-1]["role"] in ("user", "tool"))
    n = 0
    while n < len(ms) and ms[n]["role"] in ("system", "developer"):
        n += 1
    # Do not silently relocate interleaved instructions or reinterpret tool output as policy.
    _need(all(m["role"] not in ("system", "developer") for m in ms[n:]))
    # Never detach a tool result from its originating, still-pending call. Calls
    # are inert here: their JSON arguments are neither interpreted nor executed.
    pending: set[str] = set()
    for m in ms[n:]:
        if m["role"] == "tool":
            _need(m["tool_call_id"] in pending)
            pending.remove(m["tool_call_id"])
        else:
            _need(not pending)
            if m["role"] == "assistant":
                pending.update(c["id"] for c in m.get("tool_calls", ()))
    _need(not pending)
    policy = ms[:n]
    binding = {k: v for k, v in e.items() if k != "messages"}
    return e, policy, _hash({"format": "hermes-context/1", "binding": binding,
                             "current_instructions": policy})


@dataclass(frozen=True, repr=False)
class Head:
    """Observed prior/next state of exactly one receiver incarnation."""
    receiver: str
    generation: str
    count: int
    digest: str | None
    binding: str | None


class LocalTurn(Protocol):
    def authorized(self, envelope: bytes, now: int, /) -> bool:
        """Verify durable owner grant/current revocation, actual effective binding, all
        file pins/paths, policy origins, sanitized full history, isolated local copy
        and recipient. Caller-supplied metadata or a model echo is not evidence."""
        ...

    def observe(self) -> Head:
        """Independent exact live receiver head, including committed assistant output."""
        ...

    def exchange(self, before: Head, binding: str, envelope: bytes, wire: bytes, /) -> bytes:
        """Under the owner-controlled fence, atomically recheck before/authority/lifetime
        at disclosure and transfer once to that receiver only. No fallback or retries.
        Return canonical assistant message after confirmed completion. A partial or
        unknown effect must durably quarantine that receiver, even across a crash."""
        ...


class LocalPort(Protocol):
    def open_local(self, envelope: bytes, /) -> AbstractContextManager[LocalTurn]:
        """Pinned object, not selected by input. Lock same receiver/revocation through
        context exit, including other processes. No disclosure before exchange."""
        ...


@dataclass(frozen=True, repr=False)
class Transfer:
    assistant: bytes
    mode: str
    omitted: int
    head: Head


def _head(h: object) -> Head:
    _need(type(h) is Head and _label(h.receiver) and _label(h.generation) and
          type(h.count) is int and 0 <= h.count <= 8193)
    _need((h.count == 0 and h.digest is None and h.binding is None) or
          (h.count > 0 and _pin(h.digest) and _pin(h.binding)))
    return h


class HermesContext:
    """No shared globals. Cold instances cannot resume, even with a caller-provided digest."""

    def __init__(self, port: LocalPort, *, clock: Callable[[], int] | None = None,
                 max_receivers: int = 1024):
        _need(callable(getattr(port, "open_local", None)))
        _need(clock is None or callable(clock))
        _need(type(max_receivers) is int and 1 <= max_receivers <= 65536)
        self._port = port
        self._clock = clock if clock is not None else lambda: int(time())
        self._cap = max_receivers
        self._lock = Lock()
        self._heads: dict[tuple[str, str], Head | None] = {}
        self._busy: set[tuple[str, str]] = set()

    def transfer(self, mode: Literal["full", "delta"], envelope: bytes) -> Transfer:
        """Supply the COMPLETE current authorized transcript, never a caller-cut suffix.
        Full is allowed only on a verified fresh incarnation. Delta cannot fall back.
        """
        claimed = None
        try:
            _need(type(mode) is str and mode in ("full", "delta"))
            e, policy, binding = _check_envelope(envelope)
            messages = e["messages"]
            with self._port.open_local(envelope) as turn:
                def check() -> None:
                    t = self._clock()
                    _need(_time(t) and t < e["grant"]["expires"] and turn.authorized(envelope, t) is True)

                check()
                before = _head(turn.observe())
                key = before.receiver, before.generation
                with self._lock:
                    _need(key not in self._busy and (key in self._heads or len(self._heads) < self._cap))
                    known = key in self._heads
                    old = self._heads.get(key)
                    self._busy.add(key)
                    claimed = key
                    # A mismatch, ambiguous send, bad receipt or failing context exit poisons the key.
                    self._heads[key] = None
                if mode == "full":
                    _need(not known and before.count == 0)
                    skip = 0
                else:
                    n = before.count
                    _need(old is not None and before == old and before.binding == binding and
                          len(policy) < n < len(messages) and _hash(messages[:n]) == before.digest)
                    skip = n
                wire = canonical({"format": "hermes-context/1", "mode": mode,
                                  "prefix_count": skip, "prefix_digest": before.digest,
                                  "instructions": policy, "messages": messages[skip or len(policy):],
                                  "settings": e["settings"], "tools": e["tools"], "files": e["files"]})
                check()
                reply = turn.exchange(before, binding, envelope, wire)
                answer = _decode(reply)
                _message(answer)
                _need(answer["role"] == "assistant")
                after = Head(*key, len(messages) + 1, _hash(messages + [answer]), binding)
                _need(_head(turn.observe()) == after)
                check()
            with self._lock:
                self._heads[key] = after
            return Transfer(reply, mode, skip, after)
        except Exception:
            raise ContextDenied("context transfer refused or unconfirmed") from None
        finally:
            if claimed is not None:
                with self._lock:
                    self._busy.discard(claimed)
