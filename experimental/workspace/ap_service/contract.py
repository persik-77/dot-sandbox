"""Shared, effect-free wire checks for the Autopilot 0.6.0 service."""
from __future__ import annotations

import json
import math

ACTIONS = frozenset({"WAIT", "ASSIGN", "RESUME", "CHECK", "FIX", "HANDOFF", "DONE", "HOLD"})
MAX_JSON = 1 << 20
MAX_UINT = (1 << 63) - 1
_LISTS = ("requirements", "dependencies", "evidence", "workers", "allowed_slots",
          "history", "artifacts")
_MAPS = ("checkpoint", "limits", "policy")
_DECISION_KEYS = {"version", "task_id", "revision", "action", "reason", "payload"}


def uint(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_UINT


def _text(value: object, limit: int) -> bool:
    return (type(value) is str and 0 < len(value) <= limit
            and value == value.strip() and value.isprintable())


def safe_id(value: object) -> bool:
    return _text(value, 128)


def snapshot_shape(value: object) -> bool:
    return (type(value) is dict and type(value.get("version")) is int
            and value["version"] == 1
            and all(safe_id(value.get(name)) for name in ("project_id", "task_id"))
            and _text(value.get("status"), 128)
            and all(uint(value.get(name)) for name in ("attempt", "revision", "now_utc"))
            and all(type(value.get(name)) is list for name in _LISTS)
            and all(type(value.get(name)) is dict for name in _MAPS))


def decision_shape(value: object, snapshot: dict) -> bool:
    return (type(value) is dict and set(value) == _DECISION_KEYS
            and type(value.get("version")) is int and value["version"] == 1
            and safe_id(value.get("task_id")) and value["task_id"] == snapshot.get("task_id")
            and uint(value.get("revision")) and value["revision"] == snapshot.get("revision")
            and type(value.get("action")) is str and value["action"] in ACTIONS
            and _text(value.get("reason"), 256)
            and type(value.get("payload")) is dict)


def canonical_json(value: object, *, limit: int = MAX_JSON) -> str:
    """Bound detached JSON, reject ambiguous keys and non-JSON builtins."""
    stack = [(value, 0)]
    budget = min(limit, 200_000)
    chars = limit
    while stack:
        item, depth = stack.pop()
        budget -= 1
        if budget < 0 or depth > 32:
            raise ValueError("JSON structure exceeds limit")
        kind = type(item)
        if kind is str:
            chars -= len(item)
            if chars < 0 or any(0xD800 <= ord(char) <= 0xDFFF for char in item):
                raise ValueError("JSON contains oversized or invalid Unicode")
        elif kind is dict:
            if len(item) * 2 > budget - len(stack):
                raise ValueError("JSON structure exceeds limit")
            for key, child in item.items():
                if type(key) is not str:
                    raise ValueError("JSON requires string keys")
                stack.extend(((key, depth + 1), (child, depth + 1)))
        elif kind is list:
            if len(item) > budget - len(stack):
                raise ValueError("JSON structure exceeds limit")
            stack.extend((child, depth + 1) for child in item)
        elif kind is int:
            if item.bit_length() > 64:
                raise ValueError("JSON integer exceeds limit")
        elif kind is float:
            if not math.isfinite(item):
                raise ValueError("JSON requires finite numbers")
        elif item is not None and kind is not bool:
            raise ValueError("not a JSON builtin")
    packed = json.dumps(value, sort_keys=True, ensure_ascii=True,
                        separators=(",", ":"), allow_nan=False)
    if len(packed) > limit:
        raise ValueError("JSON exceeds byte limit")
    return packed


def _unique_pairs(pairs: list) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _reject_constant(_value: str) -> None:
    raise ValueError("nonfinite JSON value")


def read_json(raw: bytes) -> object:
    if len(raw) > MAX_JSON:
        raise ValueError("JSON exceeds byte limit")
    try:
        # UTF-8 only; preserve signed file semantics by not accepting a BOM.
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
        canonical_json(value)
        return value
    except (UnicodeError, RecursionError, OverflowError) as error:
        raise ValueError("invalid JSON encoding or structure") from error


def decision(snapshot: object, action: str, reason: str, **payload: object) -> dict:
    snapshot = snapshot if type(snapshot) is dict else {}
    task_id, revision = snapshot.get("task_id"), snapshot.get("revision")
    return {"version": 1, "task_id": task_id if safe_id(task_id) else None,
            "revision": revision if uint(revision) else None,
            "action": action, "reason": reason, "payload": payload}


def hold(snapshot: object, reason: str, **payload: object) -> dict:
    return decision(snapshot, "HOLD", reason, **payload)
