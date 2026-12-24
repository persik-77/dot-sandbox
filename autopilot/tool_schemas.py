"""A049: disabled-by-default Hermes function schemas, never an executor.

Only pass coordinator-owned tools to validate_tool_calls/validate_message.
Use validate_signed_tools for a draft-bound, untrusted catalog. A positive
result proves shape only: it is neither user consent nor an execution ticket.
The caller owns atomic ID reservation, persistence, deadlines and cancellation.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import json
import math
import re
from typing import Protocol


__all__ = (
    "ToolError", "ToolRefused", "ToolTimeout", "ToolReplay", "ToolCall",
    "CatalogVerifier", "validate_signed_tools", "validate_tools",
    "validate_tool_calls", "validate_message",
)

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MAX_BYTES = 256 * 1024
_MAX_ARGUMENTS = 64 * 1024
_MAX_INTEGER = 2**53 - 1
_MAX_NODES = 16_384
_MAX_DEPTH = 12
_BOUNDS = {
    "string": ("minLength", "maxLength"),
    "array": ("minItems", "maxItems"),
    "integer": ("minimum", "maximum"),
    "number": ("minimum", "maximum"),
}
_FIELDS = {
    "object": {"properties", "required", "additionalProperties"},
    "array": {"items"}, "integer": {"enum"}, "number": {"enum"},
    "string": {"enum"}, "boolean": {"enum"}, "null": {"enum"},
}


class ToolError(ValueError):
    """Malformed or unsupported schema, wire data or arguments."""


class ToolRefused(ToolError):
    """Disabled feature, unavailable trust evidence or unlisted tool."""


class ToolTimeout(ToolRefused):
    """The catalog verifier reported a timeout."""


class ToolReplay(ToolRefused):
    """A call ID was seen in this batch or supplied history."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """An inert, detached call. Arguments are deliberately absent from repr."""

    id: str
    name: str
    arguments_json: str = field(repr=False)

    @property
    def arguments(self) -> dict:
        return json.loads(self.arguments_json)

    def as_dict(self) -> dict:
        return {
            "id": self.id, "type": "function",
            "function": {"name": self.name, "arguments": self.arguments_json},
        }


class CatalogVerifier(Protocol):
    """Host port. Authenticate both the exact draft ID and the original bytes."""

    def verify(self, *, draft_id: str, payload: bytes, signature: bytes,
               timeout_ms: int) -> bool: ...


def _enabled(value: object) -> None:
    if value is not True:
        raise ToolRefused("Hermes tools require explicit opt-in")


def _identifier(value: object, pattern: re.Pattern = _ID) -> None:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ToolError("invalid name or identifier")


def _size(text: str, limit: int) -> int:
    if type(text) is str and len(text) <= limit and "\x00" not in text:
        try:
            size = len(text.encode("utf-8"))
            if size <= limit:
                return size
        except UnicodeError:
            pass
    raise ToolError("invalid UTF-8 text or byte limit exceeded")


def _encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":"))


def _snapshot(raw: object, limit: int = _MAX_BYTES):
    """Bound work on repeated subtrees before serialization. No user hooks."""
    nodes, remaining = _MAX_NODES, limit

    def visit(value, depth):
        nonlocal nodes, remaining
        nodes -= 1
        if nodes < 0 or depth > 32:
            raise ToolError("JSON structure limit exceeded")
        kind = type(value)
        if kind is str:
            remaining -= _size(value, remaining)
        elif kind is list or kind is dict:
            if len(value) > nodes:
                raise ToolError("JSON structure limit exceeded")
            if kind is list:
                return [visit(item, depth + 1) for item in value]
            result = {}
            for key, item in value.items():
                remaining -= _size(key, remaining)
                result[key] = visit(item, depth + 1)
            return result
        elif kind is int:
            if not -_MAX_INTEGER <= value <= _MAX_INTEGER:
                raise ToolError("integer outside interoperable range")
        elif kind is float:
            if not math.isfinite(value) or abs(value) > _MAX_INTEGER:
                raise ToolError("invalid or out-of-range number")
        elif value is not None and kind is not bool:
            raise ToolError("expected plain JSON data")
        return value

    try:
        result = visit(raw, 0)
        _size(_encode(result), limit)
        return result
    except (RuntimeError, OverflowError):
        raise ToolError("unstable or excessive JSON structure") from None


def _unique(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ToolError("duplicate JSON field")
    return obj


def _integer(token: str) -> int:
    if len(token) > 17:
        raise ToolError("integer outside interoperable range")
    return int(token)  # _snapshot also checks the exact 53-bit boundary.


def _number(token: str) -> float:
    # Do not silently round an argument into a permitted enum or range.
    if len(token) <= 64:
        number = float(token)
        if math.isfinite(number) and Decimal(token) == Decimal(str(number)):
            return number
    raise ToolError("unsupported numeric precision or non-finite value")


def _decode(text: str, limit: int):
    _size(text, limit)
    try:
        value = json.loads(text, object_pairs_hook=_unique, parse_int=_integer,
                           parse_float=_number, parse_constant=_number)
    except ToolError:
        raise
    except (ValueError, RecursionError, InvalidOperation, OverflowError):
        raise ToolError("invalid JSON document") from None
    return _snapshot(value, limit)


def _record(obj, required, optional=()) -> None:
    if (type(obj) is not dict or not set(required) <= obj.keys()
            or obj.keys() - set(required) - set(optional)):
        raise ToolError("missing or unsupported record fields")


def _kind(schema: dict) -> tuple[str, bool]:
    raw = schema.get("type")
    nullable = type(raw) is list
    if nullable:
        if len(raw) != 2 or raw.count("null") != 1:
            raise ToolError("only a single nullable type is supported")
        raw = raw[0] if raw[1] == "null" else raw[1]
    if type(raw) is not str or raw not in _FIELDS:
        raise ToolError("unsupported schema type")
    return raw, nullable


def _description(obj: dict) -> None:
    if "description" in obj:
        _size(obj["description"], 4096)


def _fits(value, kind: str) -> bool:
    if kind == "number":
        return type(value) in (int, float)
    return type(value) is {
        "string": str, "array": list, "object": dict,
        "boolean": bool, "integer": int, "null": type(None),
    }[kind]


def _check(value, schema: dict, *, check_enum: bool = True) -> None:
    kind, nullable = _kind(schema)
    if not (nullable and value is None) and not _fits(value, kind):
        raise ToolError("argument does not match declared type")
    if check_enum and "enum" in schema and value not in schema["enum"]:
        raise ToolError("argument outside enum")
    if value is None:
        return
    if kind in _BOUNDS:
        lo, hi = _BOUNDS[kind]
        n = len(value) if kind in ("string", "array") else value
        if (lo in schema and n < schema[lo]) or (hi in schema and n > schema[hi]):
            raise ToolError("argument outside declared bounds")
    if kind == "array":
        for item in value:
            _check(item, schema["items"])
    if kind == "object":
        properties = schema["properties"]
        if value.keys() != properties.keys():
            raise ToolError("missing or undeclared argument")
        for key, item in value.items():
            _check(item, properties[key])


def _schema(schema, depth=0) -> None:
    if type(schema) is not dict or depth > _MAX_DEPTH:
        raise ToolError("invalid or over-deep parameter schema")
    kind, nullable = _kind(schema)
    if not depth and (kind != "object" or nullable):
        raise ToolError("parameters must be a non-nullable object")
    bounds = _BOUNDS.get(kind, ())
    _record(schema, {"type"}, {"description", *bounds} | _FIELDS[kind])
    _description(schema)
    if bounds:
        lo, hi = bounds
        for key in bounds:
            if key not in schema:
                continue
            n = schema[key]
            if kind in ("integer", "number"):
                if not _fits(n, "number"):
                    raise ToolError("expected a numeric bound")
            elif type(n) is not int or n < 0:
                raise ToolError("expected a nonnegative integer bound")
        if lo in schema and hi in schema and schema[lo] > schema[hi]:
            raise ToolError("reversed schema bounds")
    if kind == "object":
        props = schema.get("properties")
        required = schema.get("required", [])
        if (schema.get("additionalProperties") is not False
                or type(props) is not dict or len(props) > 128
                or type(required) is not list or len(required) != len(props)
                or any(type(key) is not str for key in required)
                or set(required) != props.keys()):
            raise ToolError("expected a closed object requiring every property")
        for key, sub in props.items():
            _identifier(key, _NAME)
            _schema(sub, depth + 1)
    if kind == "array":
        _schema(schema.get("items"), depth + 1)
    if "enum" in schema:
        choices = schema["enum"]
        if type(choices) is not list or not 1 <= len(choices) <= 128:
            raise ToolError("invalid enum size")
        for option in choices:
            _check(option, schema, check_enum=False)
        if len(set(choices)) != len(choices):
            raise ToolError("duplicate enum value")


def validate_tools(tools: list, *, enabled: bool = False) -> list[dict]:
    """Return a detached, strict Chat Completions function catalog.

    A missing strict flag does not weaken validation. All objects are closed,
    all fields are required; nullable fields may carry explicit JSON null.
    """
    _enabled(enabled)
    if type(tools) is not list or not 1 <= len(tools) <= 128:
        raise ToolError("expected 1 to 128 tools")
    catalog = _snapshot(tools)
    names = set()
    for tool in catalog:
        _record(tool, {"type", "function"})
        if tool["type"] != "function":
            raise ToolError("expected a function tool")
        fn = tool["function"]
        _record(fn, {"name", "parameters"}, {"description", "strict"})
        _identifier(fn["name"], _NAME)
        if fn["name"] in names:
            raise ToolError("duplicate tool name")
        names.add(fn["name"])
        if fn.get("strict", True) is not True:
            raise ToolError("non-strict tools are unsupported")
        _description(fn)
        _schema(fn["parameters"])
    return catalog


def validate_signed_tools(
    payload: bytes, *, draft_id: str, expected_draft_id: str, signature: bytes,
    verifier: CatalogVerifier, timeout_ms: int, enabled: bool = False,
) -> list[dict]:
    """Verify a catalog before parsing; the trusted host enforces timeout_ms."""
    _enabled(enabled)
    _identifier(draft_id)
    _identifier(expected_draft_id)
    if draft_id != expected_draft_id:
        raise ToolRefused("catalog belongs to another draft")
    if (type(payload) is not bytes or not 1 <= len(payload) <= _MAX_BYTES
            or type(signature) is not bytes or not 1 <= len(signature) <= 4096
            or type(timeout_ms) is not int or not 1 <= timeout_ms <= 30_000):
        raise ToolError("invalid catalog envelope or deadline")
    try:
        accepted = verifier.verify(draft_id=draft_id, payload=payload,
                                   signature=signature, timeout_ms=timeout_ms)
    except TimeoutError:
        raise ToolTimeout("catalog verification timed out") from None
    except Exception:
        raise ToolRefused("catalog verification unavailable or refused") from None
    if accepted is not True:
        raise ToolRefused("catalog signature rejected")
    try:
        text = payload.decode("utf-8")
    except UnicodeError:
        raise ToolError("catalog is not UTF-8") from None
    return validate_tools(_decode(text, _MAX_BYTES), enabled=enabled)


def validate_tool_calls(
    tool_calls: list, tools: list, *, enabled: bool = False, seen_ids=(),
) -> tuple[ToolCall, ...]:
    """Check a complete batch atomically, never accepting fragments or text."""
    _enabled(enabled)
    if type(tool_calls) is not list or not 1 <= len(tool_calls) <= 32:
        raise ToolError("expected 1 to 32 complete tool calls")
    if (not any(type(seen_ids) is t for t in (tuple, list, set, frozenset))
            or len(seen_ids) > 4096):
        raise ToolError("invalid tool history")
    seen = set()
    for call_id in tuple(seen_ids):
        _identifier(call_id)
        if call_id in seen:
            raise ToolReplay("duplicate ID in tool history")
        seen.add(call_id)
    functions = [t["function"] for t in validate_tools(tools, enabled=enabled)]
    schemas = {fn["name"]: fn["parameters"] for fn in functions}
    checked = []
    for call in _snapshot(tool_calls):
        _record(call, {"id", "type", "function"})
        _identifier(call["id"])
        if call["id"] in seen:
            raise ToolReplay("tool call ID already seen")
        seen.add(call["id"])
        if call["type"] != "function":
            raise ToolError("expected a function call")
        fn = call["function"]
        _record(fn, {"name", "arguments"})
        _identifier(fn["name"], _NAME)
        if fn["name"] not in schemas:
            raise ToolRefused("tool not in active catalog")
        args = _decode(fn["arguments"], _MAX_ARGUMENTS)
        _check(args, schemas[fn["name"]])
        checked.append(ToolCall(call["id"], fn["name"], _encode(args)))
    return tuple(checked)


def validate_message(
    message: dict, tools: list, *, enabled: bool = False, seen_ids=(),
) -> tuple[ToolCall, ...]:
    """Accept an assistant message only. Content is always inert, even if JSON."""
    msg = _snapshot(message)
    _record(msg, {"role"}, {"content", "tool_calls"})
    if msg["role"] != "assistant" or (
            msg.get("content") is not None and type(msg["content"]) is not str):
        raise ToolError("expected an assistant message")
    if msg.get("tool_calls") is None:
        if type(msg.get("content")) is not str:
            raise ToolError("empty assistant message")
        return ()
    return validate_tool_calls(msg["tool_calls"], tools, enabled=enabled, seen_ids=seen_ids)
