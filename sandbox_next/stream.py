"""Per-response observed text relay. No polling, network, replay, or implicit transport."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Protocol


class Rejected(ValueError):
    """Stop the stream; an already exposed prefix cannot be rolled back."""


def need(test: bool, code: str) -> None:
    if not test:
        raise Rejected(code)


def uint(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Binding:
    """Host-provided, already authenticated; not a client-provided capability."""
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    operation: str
    path: str
    request: str
    turn: str
    tab_epoch: str
    source: str


@dataclass(frozen=True, slots=True)
class Frame:
    binding: Binding
    serial: int             # contiguous, starting at 1 for this observed response
    captured_ns: int        # stamped by trusted observer, not by reading the queue
    terminal: bool
    text: str               # full validated visible content, not a byte fragment


@dataclass(frozen=True, slots=True)
class Arrival:
    """Optional independent receive evidence from a trusted same-clock observer."""
    binding: Binding
    serial: int
    wire_sha256: str
    received_ns: int


@dataclass(frozen=True, slots=True)
class Evidence:
    source_mode: str
    content_events: int
    first_prefix_ns: int | None
    first_prefix_write_ack_ns: int | None
    terminal_capture_ns: int
    write_ack_before_terminal: bool
    receiver_before_terminal: bool | None
    final_utf8_sha256: str
    direct_helper_stream: str = "unverified"


class Port(Protocol):
    """Trusted owner integration, not populated by project data or model output."""
    def monotonic_ns(self) -> int: ...
    def current(self, binding: Binding) -> bool:
        """Check exact binding, active grant, unexpired/not revoked, not cancelled."""
        ...
    async def write(self, binding: Binding, serial: int, data: bytes) -> None:
        """Fenced all-bytes write/drain or raise. Never retry ambiguous writes."""
        ...
    def first_arrival(self, binding: Binding, serial: int, wire_sha256: str) -> Arrival | None:
        """Passive, independent witness of this exact SSE record; None if unavailable."""
        ...


def _valid_binding(b: Binding) -> bool:
    return (type(b) is Binding and all(type(v) is str and 0 < len(v) <= 1024
            and not any(ord(c) < 32 or ord(c) == 127 or 0xd800 <= ord(c) <= 0xdfff for c in v)
            for v in (b.owner, b.actor, b.project, b.task, b.revision, b.operation,
                      b.path, b.request, b.turn, b.tab_epoch, b.source))
            and re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", b.request) is not None)


class Relay:
    """Feed trusted snapshots in observed order from ONE serialized reader.

    The host must interrupt a stalled write when cancellation/revocation occurs.
    A write acknowledgment is not evidence that a remote reader received it.
    """
    def __init__(self, binding: Binding, port: Port, *, model_alias: str, created: int):
        need(_valid_binding(binding), "invalid-binding")
        need(type(model_alias) is str and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,120}", model_alias)
             is not None and uint(created), "invalid-metadata")
        self._b, self._port = binding, port
        self._model, self._created = model_alias, created
        self._state, self._busy = "active", False
        self._text = ""
        self._serial = self._total = self._count = 0
        self._capture = self._clock = -1
        self._first_ns = self._first_ack = self._first_serial = self._first_hash = None
        self._first_write_start = None
        self._first_chars = 0
        self._guard()

    @property
    def state(self) -> str:
        return self._state

    def abort(self) -> None:
        """Invoke on disconnect, cancellation, observer error, or EOF without terminal."""
        if self._state == "active":
            self._state = "aborted"

    def _guard(self) -> None:
        need(self._state == "active" and self._port.current(self._b) is True,
             "inactive-binding")

    def _now(self) -> int:
        n = self._port.monotonic_ns()
        need(uint(n) and n >= self._clock, "invalid-clock")
        self._clock = n
        return n

    def _record(self, delta: dict, reason: str | None = None) -> bytes:
        obj = {"id": "chatcmpl-" + self._b.request, "object": "chat.completion.chunk",
               "created": self._created, "model": self._model,
               "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        wire = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
        return b"data: " + wire + b"\n\n"

    async def _send(self, serial: int, data: bytes) -> int:
        self._guard()
        await self._port.write(self._b, serial, data)
        self._guard()
        return self._now()

    async def ingest(self, f: Frame) -> Evidence | None:
        """Return evidence only after the terminal record and [DONE] have been written."""
        if self._busy:
            self.abort()
            raise Rejected("concurrent-feed")
        self._busy = True
        try:
            self._guard()
            need(type(f) is Frame and _valid_binding(f.binding) and f.binding == self._b,
                 "stale-source")
            need(uint(f.serial) and f.serial == self._serial + 1 and f.serial <= 4096,
                 "out-of-order")
            need(uint(f.captured_ns) and self._capture <= f.captured_ns <= self._now(),
                 "invalid-capture")
            need(type(f.terminal) is bool and type(f.text) is str and len(f.text) <= (1 << 20),
                 "invalid-frame")
            try:
                raw = f.text.encode("utf-8", "strict")
            except UnicodeEncodeError:
                raise Rejected("invalid-unicode") from None
            self._total += len(raw)
            need(len(raw) <= 1 << 20 and self._total <= 64 << 20, "snapshot-limit")
            need(f.text.startswith(self._text), "non-monotonic-text")
            self._serial, self._capture = f.serial, f.captured_ns
            suffix = f.text[len(self._text):]
            if suffix:
                delta = {"content": suffix}
                if not self._count:
                    delta["role"] = "assistant"
                wire = self._record(delta)
                write_start = self._now()
                ack = await self._send(f.serial, wire)
                if self._first_ns is None and not f.terminal:
                    self._first_ns = f.captured_ns
                    self._first_chars = len(f.text)
                    self._first_serial = f.serial
                    self._first_ack = ack
                    self._first_write_start = write_start
                    self._first_hash = digest(wire)
                self._count += 1
                self._text = f.text
            if not f.terminal:
                return None
            need(bool(raw), "empty-final")
            mode, receipt = "final-only", None
            if self._first_ns is not None:
                if self._first_ns == f.captured_ns:
                    mode = "prefix-time-unresolved"
                elif self._first_chars == len(f.text):
                    mode = "full-text-before-terminal"
                else:
                    mode = "observed-growth"
                witness = self._port.first_arrival(self._b, self._first_serial, self._first_hash)
                if witness is not None:
                    need(type(witness) is Arrival and _valid_binding(witness.binding)
                         and witness.binding == self._b and uint(witness.serial)
                         and witness.serial == self._first_serial
                         and type(witness.wire_sha256) is str
                         and witness.wire_sha256 == self._first_hash
                         and uint(witness.received_ns)
                         and self._first_write_start <= witness.received_ns <= self._now(),
                         "invalid-receive-witness")
                    receipt = witness.received_ns < f.captured_ns
            result = Evidence(mode, self._count, self._first_ns, self._first_ack,
                              f.captured_ns, self._first_ack is not None
                              and self._first_ack < f.captured_ns, receipt, digest(raw))
            await self._send(f.serial, self._record({}, "stop") + b"data: [DONE]\n\n")
            self._state = "complete"
            return result
        except BaseException:
            self.abort()
            raise
        finally:
            self._busy = False
