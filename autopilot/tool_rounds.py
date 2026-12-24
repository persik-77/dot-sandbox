"""A051: a bounded, offline transducer for complete assistant/tool messages.

One ToolRounds instance owns a single request. Feed one full assistant message
per step. Only a trusted, explicitly enabled port can supply tool replies.
No model, tool implementation, dispatch by name, or interpretation of text.
"""

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import re
from threading import Lock
from typing import Protocol


__all__ = (
    "ToolCall", "ToolRound", "HermesPort", "ToolRounds", "RoundError",
    "RoundConflict", "RoundRefused", "RoundCancelled", "RoundTimeout",
)


class RoundError(ValueError):
    """Invalid data, limits or unavailable evidence."""


class RoundConflict(RoundError):
    """Duplicate, stale, unbound or out-of-sequence data."""


class RoundRefused(RoundError):
    """The host did not grant access or the configured limit was reached."""


class RoundCancelled(RoundError):
    """The owner cancelled; late replies cannot reopen the request."""


class RoundTimeout(RoundError):
    """Never infer that a timed-out operation was not observed by the host."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool_call_id: str
    name: str
    arguments: str = field(repr=False)

    def wire(self) -> dict:
        return {
            "id": self.tool_call_id, "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True, slots=True)
class ToolRound:
    session_id: str
    request_id: str
    number: int
    input_digest: str
    calls: tuple[ToolCall, ...]

    def binding(self) -> dict:
        return {
            "session_id": self.session_id, "request_id": self.request_id,
            "number": self.number, "input_digest": self.input_digest,
        }


class HermesPort(Protocol):
    """Trusted, synchronous host contract, with bounded waits or TimeoutError.

    authorize checks the entire batch (schemas, approvals, current session
    and draft). reserve must atomically commit fresh call IDs in the request
    and pin the next round and its inputs, or deny. No retry on uncertainty.
    responses supplies a receipt: binding() plus 'messages' (a list of
    role=tool messages) and 'signature' (opaque text). verify authenticates
    the complete receipt and binding. Only literal True grants each gate.
    """

    def authorize(self, batch: ToolRound) -> bool: ...
    def reserve(self, batch: ToolRound) -> bool: ...
    def responses(self, batch: ToolRound) -> dict: ...
    def verify(self, batch: ToolRound, receipt: dict) -> bool: ...


def _record(value, required, optional=()) -> dict:
    if (type(value) is not dict or len(value) > len(required) + len(optional)
            or any(type(k) is not str for k in value)
            or not set(required) <= value.keys() <= set(required) | set(optional)):
        raise RoundError("unexpected or incomplete message fields")
    return value.copy()


def _id(value) -> str:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise RoundError("invalid correlation identifier")
    return value


def _text(value) -> str:
    try:
        if type(value) is str and len(value) <= 65536 and len(value.encode()) <= 65536:
            return value
    except UnicodeError:
        pass
    raise RoundError("expected at most 65536 bytes of UTF-8 text")


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def _bound_depth(source: str) -> None:
    # Bound containers before invoking the decoder, independent of interpreter
    # recursion limits. Only json.loads is responsible for JSON syntax.
    depth = 0
    quoted = escaped = False
    for char in source:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "[{":
            depth += 1
            if depth > 64:
                raise RoundError("tool arguments exceed 64 levels")
        elif not quoted and char in "]}":
            depth -= 1


def _call(raw) -> ToolCall:
    item = _record(raw, ("id", "type", "function"))
    if _text(item["type"]) != "function":
        raise RoundError("expected a function call")
    fn = _record(item["function"], ("name", "arguments"))
    name, args = _text(fn["name"]), _text(fn["arguments"])
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise RoundError("invalid function name")
    _bound_depth(args)
    try:
        decoded = json.loads(args, object_pairs_hook=_unique)
        if type(decoded) is not dict:
            raise ValueError
        _json(decoded)  # Reject non-finite numbers and escaped lone surrogates.
    except (ValueError, RecursionError, OverflowError):
        raise RoundError("arguments must be a complete unambiguous JSON object") from None
    return ToolCall(_id(item["id"]), name, args)


def _assistant(raw, remaining: int, seen: set[str]) -> tuple[dict, tuple[ToolCall, ...]]:
    row = _record(raw, ("role",), ("content", "tool_calls"))
    if _text(row["role"]) != "assistant":
        raise RoundError("expected an assistant message")
    body, items = row.get("content"), row.get("tool_calls")
    if body is not None:
        _text(body)
    if items is not None and type(items) is not list:
        raise RoundError("tool_calls must be a list or null")
    if not items:
        if body is None or not body.strip():
            raise RoundError("empty assistant turn")
        return {"role": "assistant", "content": body}, ()
    if len(items) > remaining:
        raise RoundRefused("tool call or round budget exceeded")
    calls = tuple(_call(item) for item in items.copy())
    ids = {call.tool_call_id for call in calls}
    if len(ids) != len(calls) or ids & seen:
        raise RoundConflict("reused tool call ID")
    return {
        "role": "assistant", "content": body, "tool_calls": [c.wire() for c in calls],
    }, calls


def _receipt(batch: ToolRound, raw) -> tuple[dict, list[dict]]:
    binding = batch.binding()
    data = _record(raw, (*binding, "messages", "signature"))
    for name, value in binding.items():
        if type(data[name]) is not type(value) or data[name] != value:
            raise RoundConflict("receipt belongs to different request inputs")
    if not _text(data["signature"]).strip():
        raise RoundRefused("missing receipt signature")
    rows = data["messages"]
    if type(rows) is not list or len(rows) != len(batch.calls):
        raise RoundConflict("expected one response per tool call")
    expected = {call.tool_call_id for call in batch.calls}
    matched = {}
    for raw_row in rows.copy():
        row = _record(raw_row, ("role", "tool_call_id", "content"))
        key = _id(row["tool_call_id"])
        if _text(row["role"]) != "tool" or key not in expected or key in matched:
            raise RoundConflict("unexpected role or unmatched tool call ID")
        _text(row["content"])
        matched[key] = row
    # Verify in receipt order; present to the next turn in call order.
    data["messages"] = list(matched.values())
    return data, [matched[call.tool_call_id] for call in batch.calls]


def _methods(port: HermesPort | None) -> tuple:
    # Snapshot all four current gates together for each turn. In particular,
    # do not retain stale permission or reservation methods across rounds.
    try:
        methods = (port.authorize, port.reserve, port.responses, port.verify)
        if all(map(callable, methods)):
            return methods
    except Exception:
        pass
    raise RoundRefused("a complete trusted Hermes port is required")


class ToolRounds:
    """Single request; successful step() returns only the new transcript block.

    Tool rounds (not final text) consume the budget. A failure freezes the
    request at NEEDS_INPUT. Reconcile pending with the host; never retry the
    batch. A completed text response is not a task verification decision.
    """

    def __init__(
        self, session_id: str, request_id: str, *, enabled: bool = False,
        port: HermesPort | None = None, max_rounds: int = 4, max_calls: int = 32,
    ):
        self._session, self._request = _id(session_id), _id(request_id)
        if (type(enabled) is not bool or type(max_rounds) is not int
                or type(max_calls) is not int or not 1 <= max_rounds <= 64
                or not 1 <= max_calls <= 300):
            raise RoundError("expected boolean enablement, 1..64 rounds and 1..300 calls")
        if enabled:
            _methods(port)
        self._port = port if enabled else None
        self._round_limit, self._call_limit = max_rounds, max_calls
        self._lock = Lock()
        self._busy = False
        self._state = "READY"
        self._rounds = 0
        self._seen: set[str] = set()
        self._pending: ToolRound | None = None
        self._history: list[dict] = []

    @property
    def state(self) -> str:
        return self._state

    @property
    def rounds(self) -> int:
        return self._rounds

    @property
    def pending(self) -> ToolRound | None:
        return self._pending

    @property
    def history(self) -> list[dict]:
        with self._lock:
            return deepcopy(self._history)

    def cancel(self) -> None:
        """Cooperative stop: cannot revoke an already issued host operation."""
        with self._lock:
            if self._state != "FINISHED":
                self._state = "CANCELLED"

    def _active(self) -> None:
        if self._state == "CANCELLED":
            raise RoundCancelled("tool request cancelled") from None

    def _ask(self, method, *args):
        self._active()
        try:
            result = method(*args)
        except TimeoutError:
            self._active()
            raise RoundTimeout("Hermes response timed out; reconcile before continuing") from None
        except Exception:
            self._active()
            raise RoundError("Hermes adapter unavailable; outcome unconfirmed") from None
        self._active()
        return result

    def _exchange(self, message: dict, calls: tuple[ToolCall, ...]) -> list[dict]:
        if self._port is None:
            raise RoundRefused("Hermes tools are disabled")
        authorize, reserve, responses, verify = _methods(self._port)
        number = self._rounds + 1
        inputs = [self._session, self._request, number, message]
        batch = ToolRound(self._session, self._request, number,
                          hashlib.sha256(_json(inputs)).hexdigest(), calls)
        if self._ask(authorize, batch) is not True:
            raise RoundRefused("tool batch not authorized")
        self._pending = batch
        if self._ask(reserve, batch) is not True:
            raise RoundConflict("no fresh reservation; reconcile existing intent")
        self._seen.update(call.tool_call_id for call in calls)
        self._rounds = number
        receipt, ordered = _receipt(batch, self._ask(responses, batch))
        if self._ask(verify, batch, deepcopy(receipt)) is not True:
            raise RoundRefused("receipt verification failed")
        return ordered

    def step(self, assistant: dict) -> list[dict]:
        """Accept exactly one complete assistant turn; never parse content as a call."""
        with self._lock:
            self._active()
            if self._busy or self._state != "READY":
                raise RoundConflict("request busy or already closed")
            self._busy = True
        try:
            remaining = self._call_limit - len(self._seen)
            if self._rounds >= self._round_limit:
                remaining = 0
            message, calls = _assistant(assistant, remaining, self._seen)
            block = [message]
            if calls:
                block.extend(self._exchange(message, calls))
            with self._lock:
                self._active()
                self._history.extend(block)
                self._pending = None
                if not calls:
                    self._state = "FINISHED"
                return deepcopy(block)
        except BaseException:
            with self._lock:
                if self._state != "CANCELLED":
                    self._state = "NEEDS_INPUT"
            raise
        finally:
            with self._lock:
                self._busy = False
