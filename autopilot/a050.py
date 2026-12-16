"""Assemble one authenticated, ordered tool-call stream. Never execute it.

Only the host adapter touches a transport. Its proof and sequence are local
envelope metadata, NOT fields claimed to exist on a provider's wire. Supply
one SSE data value per frame, without "data:" or line delimiters. This module
accepts one choice (0), function tools and a terminal [DONE] only.
"""

from dataclasses import dataclass, field
import json
import math
import re
from typing import Protocol


__all__ = (
    "StreamAdapter", "StreamFrame", "StreamError", "StreamRefused",
    "StreamTimeout", "assemble_tool_calls",
)

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_WIRE = 8 * 1024 * 1024
_CHUNK_FIELDS = {
    "id", "object", "model", "created", "system_fingerprint", "service_tier",
    "choices", "usage",
}


class StreamError(ValueError):
    """Malformed, incomplete, unbound or replayed stream."""


class StreamRefused(StreamError):
    """The host refused access or the response explicitly declined."""


class StreamTimeout(StreamError):
    """The host could not complete its bounded read or verification."""


@dataclass(frozen=True, slots=True)
class StreamFrame:
    """Immutable host envelope. Sequence starts at zero and includes [DONE]."""

    sequence: int
    data: str = field(repr=False)
    proof: bytes = field(repr=False)


class StreamAdapter(Protocol):
    """Trusted, deadline-enforcing adapter for exactly one response."""

    def read(self) -> StreamFrame | None:
        """Return the next envelope or None at logical EOF; never retry."""
        ...

    def verify(self, response_id: str, frame: StreamFrame) -> bool:
        """Check origin, ownership, cancellation and proof over ID/sequence/data."""
        ...


def _host(operation):
    try:
        return operation()
    except TimeoutError:
        error = StreamTimeout("stream adapter timed out")
    except PermissionError:
        error = StreamRefused("stream adapter denied access")
    except Exception:
        error = StreamError("stream adapter failed")
    # Do not expose host paths, payloads or credentials through exception chains.
    raise error


def _identifier(value: object) -> str:
    if type(value) is not str or not _ID.fullmatch(value):
        raise StreamError("invalid stream or tool-call identifier")
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _integer(token: str) -> int:
    if len(token.lstrip("-")) > 256:
        raise ValueError
    return int(token)


def _check_json(value, depth=0):
    if depth > 64:
        raise ValueError
    if type(value) is dict:
        for key, child in value.items():
            key.encode("utf-8")
            _check_json(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _check_json(child, depth + 1)
    elif type(value) is str:
        value.encode("utf-8")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError


def _object(raw: str, label: str) -> dict:
    try:
        value = json.loads(raw, object_pairs_hook=_unique, parse_int=_integer)
        if type(value) is dict:
            _check_json(value)
            return value
    except (ValueError, RecursionError):
        pass
    raise StreamError(f"expected a complete, unambiguous JSON object for {label}")


def _size(raw: str, remaining: int) -> int:
    if len(raw) > remaining:
        raise StreamError("stream byte limit exceeded")
    try:
        size = len(raw.encode("utf-8"))
    except UnicodeError:
        size = None
    if size is None:
        raise StreamError("invalid UTF-8 stream text")
    if size > remaining:
        raise StreamError("stream byte limit exceeded")
    return size


@dataclass(slots=True)
class _Call:
    call_id: str
    name: str
    pieces: list[str] = field(default_factory=list, repr=False)

    def complete(self) -> dict:
        raw = "".join(self.pieces)
        _object(raw, "tool arguments")
        return {"id": self.call_id, "type": "function",
                "function": {"name": self.name, "arguments": raw}}


class _Assembly:
    def __init__(self, max_calls: int, max_bytes: int, used: set[str]):
        self.max_calls = max_calls
        self.remaining = max_bytes
        self.used = used
        self.calls: dict[int, _Call] = {}

    def add(self, row: dict, indexes: set[int]) -> None:
        if type(row) is not dict or row.keys() - {"index", "id", "type", "function"}:
            raise StreamError("invalid tool-call delta")
        index = row.get("index")
        if type(index) is not int or not 0 <= index < self.max_calls or index in indexes:
            raise StreamError("invalid or duplicate tool-call index")
        indexes.add(index)
        fn = row.get("function")
        if type(fn) is not dict or fn.keys() - {"name", "arguments"}:
            raise StreamError("invalid function delta")

        call_id, kind, name = row.get("id"), row.get("type"), fn.get("name")
        call = self.calls.get(index)
        if call is None:
            call_id = _identifier(call_id)
            if call_id in self.used:
                raise StreamError("tool-call identifier already used")
            if kind != "function" or type(name) is not str or not _NAME.fullmatch(name):
                raise StreamError("first delta requires a named function")
            self.used.add(call_id)
            call = self.calls[index] = _Call(call_id, name)
        elif ((call_id is not None and call_id != call.call_id)
              or (kind is not None and kind != "function")
              or (name is not None and name != call.name)):
            raise StreamError("tool-call identity changed within an index")
        elif fn.get("arguments") is None:
            raise StreamError("missing argument continuation")

        part = fn.get("arguments")
        if part is not None:
            if type(part) is not str:
                raise StreamError("argument delta must be text")
            self.remaining -= _size(part, self.remaining)
            if part:
                call.pieces.append(part)

    def consume(self, choices: list) -> bool:
        if type(choices) is not list or len(choices) != 1:
            raise StreamError("expected exactly one choice")
        choice = choices[0]
        if (type(choice) is not dict
                or choice.keys() - {"index", "delta", "finish_reason", "logprobs"}
                or type(choice.get("index")) is not int or choice["index"] != 0):
            raise StreamError("invalid choice or choice index")
        delta = choice.get("delta")
        if (type(delta) is not dict
                or delta.keys() - {"role", "content", "refusal", "tool_calls"}
                or delta.get("role") not in (None, "assistant")):
            raise StreamError("unsupported assistant delta")
        if delta.get("refusal") is not None:
            raise StreamRefused("assistant refused the request")
        if delta.get("content") not in (None, ""):
            raise StreamError("ordinary text is not a tool-call delta")
        rows = delta.get("tool_calls")
        if rows is not None:
            if type(rows) is not list or len(rows) > self.max_calls:
                raise StreamError("invalid tool-call list or call limit exceeded")
            indexes = set()
            for row in rows:
                self.add(row, indexes)
        reason = choice.get("finish_reason")
        if reason not in (None, "tool_calls"):
            raise StreamError("stream did not finish with tool calls")
        return reason == "tool_calls"

    def complete(self) -> tuple[dict, ...]:
        if not self.calls or set(self.calls) != set(range(len(self.calls))):
            raise StreamError("missing tool-call index or empty response")
        return tuple(self.calls[i].complete() for i in range(len(self.calls)))


def assemble_tool_calls(
    adapter: StreamAdapter, *, response_id: str, previous_ids: tuple[str, ...] = (),
    max_calls: int = 32, max_argument_bytes: int = 262144, max_frames: int = 4096,
) -> tuple[dict, ...]:
    """Return all calls in index order, or raise StreamError with no partial result.

    Supply previously reserved IDs from the coordinator for replay rejection.
    The host must authenticate stable upstream sequence numbers (not renumber
    retries), enforce deadlines and reserve successful IDs before dispatch.
    A first delta binds index/id/type/name; continuations may omit identity.
    Original argument text is retained. Schema, permissions and execution
    remain outside this parser. Limits apply to the entire response.
    """
    _identifier(response_id)
    for count, cap in ((max_calls, 128), (max_argument_bytes, 1048576), (max_frames, 16384)):
        if type(count) is not int or not 1 <= count <= cap:
            raise StreamError("invalid stream budget")
    if type(previous_ids) is not tuple or len(previous_ids) > 4096:
        raise StreamError("expected bounded prior tool-call identifiers")
    used = {_identifier(item) for item in previous_ids}
    if len(used) != len(previous_ids):
        raise StreamError("duplicate prior tool-call identifier")

    assembly = _Assembly(max_calls, max_argument_bytes, used)
    remaining = _MAX_WIRE
    finished = usage_seen = done = False
    for sequence in range(max_frames + 1):
        frame = _host(lambda: adapter.read())
        if frame is None:
            if not done:
                raise StreamError("stream ended before [DONE]")
            return assembly.complete()
        if done or sequence >= max_frames:
            raise StreamError("trailing data or frame limit exceeded")
        if (type(frame) is not StreamFrame or type(frame.sequence) is not int
                or frame.sequence != sequence or type(frame.data) is not str
                or type(frame.proof) is not bytes or not 1 <= len(frame.proof) <= 4096):
            raise StreamError("invalid, missing or replayed stream frame")
        remaining -= _size(frame.data, remaining)
        if _host(lambda: adapter.verify(response_id, frame)) is not True:
            raise StreamRefused("unverified stream frame")

        if frame.data == "[DONE]":
            if not finished:
                raise StreamError("missing tool_calls finish reason")
            done = True
            continue
        chunk = _object(frame.data, "stream frame")
        if (chunk.keys() - _CHUNK_FIELDS or chunk.get("id") != response_id
                or chunk.get("object", "chat.completion.chunk") != "chat.completion.chunk"):
            raise StreamError("unexpected chunk type, fields or response ID")
        if finished:
            if usage_seen or chunk.get("choices") != [] or type(chunk.get("usage")) is not dict:
                raise StreamError("unexpected data after finish")
            usage_seen = True
        else:
            finished = assembly.consume(chunk.get("choices"))
    raise StreamError("stream frame limit exceeded")
