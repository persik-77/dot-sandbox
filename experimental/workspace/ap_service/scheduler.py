"""Deterministic time gate and data-only schedule importer for ap_service.

The v1 service invokes gate only for a prospective execution ASSIGN/RESUME,
after validating the snapshot, and handles all writes via its CAS journal.
This module owns no clock, timer, service state, model, quota or launch API.
"""
from __future__ import annotations

from datetime import datetime
import json
import re


_PHASES = ("ASSIGN", "RESUME")
_BINDING = {"version", "project_id", "task_id"}
_ROW_KEYS = _BINDING | set(_PHASES)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_COMPACT = re.compile(r"[0-9]{12}")
_DAY = 86_400
_MAX_INT = (1 << 63) - 1
_MAX_ROWS = 4_096
_MAX_WINDOWS = 64
_MAX_JSON_BYTES = 1_048_576
_EPOCH = datetime(1970, 1, 1)


class ScheduleError(ValueError):
    """Refused import/invalid policy with a non-sensitive stable reason code."""

    def __init__(
        self, code: str, *, row_index: int | None = None, phase: str | None = None
    ) -> None:
        self.code, self.row_index, self.phase = code, row_index, phase
        context = f" row={row_index}" if row_index is not None else ""
        if phase is not None:
            context += f" phase={phase}"
        super().__init__(code + context)


def _identifier(value: object) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _integer(value: object, low: int = 0, high: int = _MAX_INT) -> bool:
    return type(value) is int and low <= value <= high


def _offset(value: object) -> bool:
    return _integer(value, -840, 840)


def _compact_utc(local: object, offset: int) -> int:
    if type(local) is not str or _COMPACT.fullmatch(local) is None:
        raise ScheduleError("INVALID_COMPACT_TIME")
    try:
        wall = datetime(
            int(local[0:4]), int(local[4:6]), int(local[6:8]),
            int(local[8:10]), int(local[10:12]),
        )
    except ValueError as exc:
        raise ScheduleError("INVALID_COMPACT_TIME") from exc
    elapsed = wall - _EPOCH
    seconds = elapsed.days * _DAY + elapsed.seconds - offset * 60
    if not _integer(seconds):
        raise ScheduleError("INVALID_COMPACT_TIME")
    return seconds


def _window(row: object, *, legacy: bool) -> dict:
    if type(row) is not dict or type(row.get("kind")) is not str:
        raise ScheduleError("INVALID_SCHEDULE_WINDOW")
    kind, keys = row["kind"], row.keys()
    if kind == "always" and keys == {"kind"}:
        return {"kind": kind}
    if kind == "not_before" and keys == {"kind", "start_utc"}:
        start = row["start_utc"]
        if _integer(start):
            return {"kind": kind, "start_utc": start}
    if kind == "absolute" and keys == {"kind", "start_utc", "end_utc"}:
        start, end = row["start_utc"], row["end_utc"]
        if _integer(start) and _integer(end) and start < end:
            return {"kind": kind, "start_utc": start, "end_utc": end}
    if kind == "daily" and keys == {"kind", "utc_offset_minutes", "start_minute", "end_minute"}:
        offset, start, end = row["utc_offset_minutes"], row["start_minute"], row["end_minute"]
        if _offset(offset) and _integer(start, 0, 1439) and _integer(end, 0, 1440) and start != end:
            return {
                "kind": kind, "utc_offset_minutes": offset, "start_minute": start, "end_minute": end,
            }
    if legacy and kind == "compact_not_before" and keys == {"kind", "local", "utc_offset_minutes"}:
        offset = row["utc_offset_minutes"]
        if _offset(offset):
            return {"kind": "not_before", "start_utc": _compact_utc(row["local"], offset)}
    if legacy and kind == "hour_range" and keys == {"kind", "start_hour", "end_hour", "utc_offset_minutes"}:
        offset, start, end = row["utc_offset_minutes"], row["start_hour"], row["end_hour"]
        if _offset(offset) and _integer(start, 0, 23) and _integer(end, 0, 24) and start != end:
            return {
                "kind": "daily", "utc_offset_minutes": offset,
                "start_minute": start * 60, "end_minute": end * 60,
            }
    raise ScheduleError("INVALID_SCHEDULE_WINDOW")


def _phase_rows(rows: object, *, legacy: bool) -> list[dict]:
    if type(rows) is not list or len(rows) > _MAX_WINDOWS:
        raise ScheduleError("INVALID_SCHEDULE_PHASE")
    unique: dict[tuple, dict] = {}
    for raw in rows:
        window = _window(raw, legacy=legacy)
        # _window manufactures mappings in fixed field order, independently of
        # input order and of canonical vs. legacy input spelling.
        signature = tuple(window.values())
        if signature in unique:
            raise ScheduleError("DUPLICATE_SCHEDULE_WINDOW")
        unique[signature] = window
    if ("always",) in unique and len(unique) > 1:
        raise ScheduleError("REDUNDANT_ALWAYS_WINDOW")
    return [unique[key] for key in sorted(unique)]


def _approved_scope(allowed_tasks: object) -> set[tuple[str, str]]:
    if type(allowed_tasks) not in (list, tuple) or len(allowed_tasks) > _MAX_ROWS:
        raise ScheduleError("INVALID_SCHEDULE_SCOPE")
    scopes = set()
    for pair in allowed_tasks:
        if type(pair) not in (list, tuple) or len(pair) != 2 or not all(map(_identifier, pair)):
            raise ScheduleError("INVALID_SCHEDULE_SCOPE")
        key = (pair[0], pair[1])
        if key in scopes:
            raise ScheduleError("DUPLICATE_SCHEDULE_SCOPE")
        scopes.add(key)
    return scopes


def import_schedules(rows: object, *, allowed_tasks: object) -> dict[tuple[str, str], dict]:
    """Normalize a complete, explicitly authorized inventory without I/O.

    allowed_tasks is the independent inventory for this import, not a value
    read from the imported schedule. One row per (project_id, task_id) is
    required; no missing, duplicate or extra task is silently accepted.
    """
    approved = _approved_scope(allowed_tasks)
    if type(rows) not in (list, tuple) or len(rows) > _MAX_ROWS:
        raise ScheduleError("INVALID_SCHEDULE_INVENTORY")
    compiled = {}
    for index, row in enumerate(rows):
        if (type(row) is not dict or row.keys() != _ROW_KEYS
                or not _integer(row["version"], 1, 1)
                or not _identifier(row["project_id"]) or not _identifier(row["task_id"])):
            raise ScheduleError("INVALID_SCHEDULE_ROW", row_index=index)
        key = (row["project_id"], row["task_id"])
        if key not in approved:
            raise ScheduleError("SCHEDULE_TASK_NOT_ALLOWED", row_index=index)
        if key in compiled:
            raise ScheduleError("DUPLICATE_SCHEDULE_TASK", row_index=index)
        schedule = {"version": 1, "project_id": key[0], "task_id": key[1]}
        for phase in _PHASES:
            try:
                schedule[phase] = _phase_rows(row[phase], legacy=True)
            except ScheduleError as exc:
                raise ScheduleError(exc.code, row_index=index, phase=phase) from exc
        compiled[key] = schedule
    if compiled.keys() != approved:
        raise ScheduleError("SCHEDULE_INVENTORY_INCOMPLETE")
    return dict(sorted(compiled.items()))


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ScheduleError("DUPLICATE_SCHEDULE_JSON_KEY")
        result[key] = value
    return result


def _json_integer(raw: str) -> int:
    if len(raw) > 20:
        raise ScheduleError("INVALID_SCHEDULE_JSON_NUMBER")
    return int(raw)


def _json_noninteger(_raw: str):
    raise ScheduleError("INVALID_SCHEDULE_JSON_NUMBER")


def import_schedules_json(text: object, *, allowed_tasks: object) -> dict[tuple[str, str], dict]:
    """Parse an explicit JSON array before applying the same import policy."""
    if type(text) is not str or len(text) > _MAX_JSON_BYTES:
        raise ScheduleError("INVALID_SCHEDULE_JSON")
    try:
        if len(text.encode("utf-8")) > _MAX_JSON_BYTES:
            raise ScheduleError("INVALID_SCHEDULE_JSON")
        rows = json.loads(
            text, object_pairs_hook=_json_object, parse_int=_json_integer,
            parse_float=_json_noninteger, parse_constant=_json_noninteger,
        )
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ScheduleError("INVALID_SCHEDULE_JSON") from exc
    # Do not rely on the interpreter-specific JSON recursion limit.
    stack = [(rows, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > 32:
            raise ScheduleError("INVALID_SCHEDULE_JSON")
        if type(value) in (list, dict):
            stack.extend((v, depth + 1) for v in (value.values() if type(value) is dict else value))
    return import_schedules(rows, allowed_tasks=allowed_tasks)


def _window_state(window: dict, now: int) -> tuple[bool, int | None]:
    kind = window["kind"]
    if kind == "always":
        return True, None
    if kind in ("absolute", "not_before"):
        start = window["start_utc"]
        if now < start:
            return False, start
        return kind == "not_before" or now < window["end_utc"], None
    start, end = window["start_minute"] * 60, window["end_minute"] * 60
    local_second = (now + window["utc_offset_minutes"] * 60) % _DAY
    if start < end:
        opened = start <= local_second < end
    else:
        opened = local_second >= start or local_second < end
    if opened:
        return True, None
    return False, now + (start - local_second) % _DAY


def gate(snapshot: object, *, action: str) -> dict | None:
    """Return hold/wait, or None to leave the existing decision unchanged.

    UTC values are supplied POSIX integer seconds. WAIT is a time hint,
    not a resume ticket and not permission to skip processing evidence.
    Only the requested action's windows are evaluated; bad schedule data
    for another phase cannot hold independent progress in this phase.
    """
    frame = snapshot if type(snapshot) is dict else {}
    task_id, revision, now = frame.get("task_id"), frame.get("revision"), frame.get("now_utc")
    project_id, policy = frame.get("project_id"), frame.get("policy")

    def result(state: str, reason: str, **payload: object) -> dict:
        return {
            "version": 1, "task_id": task_id if _identifier(task_id) else None,
            "revision": revision if _integer(revision) else None,
            "action": state, "reason": reason, "payload": payload,
        }

    if (not _integer(frame.get("version"), 1, 1) or not _identifier(project_id)
            or not _identifier(task_id) or not _integer(revision) or not _integer(now)
            or type(policy) is not dict):
        return result("HOLD", "INVALID_SCHEDULE_SNAPSHOT")
    if type(action) is not str or action not in _PHASES:
        return result("HOLD", "INVALID_SCHEDULE_ACTION")
    if "schedule" not in policy:
        return None  # Compatibility: this snapshot has no configured time policy.
    schedule = policy["schedule"]
    if (type(schedule) is not dict or not _BINDING <= schedule.keys()
            or not schedule.keys() <= _ROW_KEYS
            or not _integer(schedule["version"], 1, 1)
            or not _identifier(schedule["project_id"]) or not _identifier(schedule["task_id"])):
        return result("HOLD", "INVALID_SCHEDULE_BINDING")
    if (schedule["project_id"], schedule["task_id"]) != (project_id, task_id):
        return result("HOLD", "SCHEDULE_SCOPE_MISMATCH")
    if action not in schedule or schedule[action] is None:
        return result("HOLD", "SCHEDULE_PHASE_UNKNOWN")
    try:
        windows = _phase_rows(schedule[action], legacy=False)
    except ScheduleError as exc:
        return result("HOLD", exc.code)
    next_wake = None
    for window in windows:
        allowed, opens = _window_state(window, now)
        if allowed:
            return None
        if opens is not None and (next_wake is None or opens < next_wake):
            next_wake = opens
    if next_wake is not None and not _integer(next_wake):
        return result("HOLD", "SCHEDULE_WAKE_UNREPRESENTABLE")
    if next_wake is None:
        return result("WAIT", "SCHEDULE_NO_FUTURE_WINDOW", next_wake_utc=None)
    return result("WAIT", "SCHEDULE_NOT_DUE", next_wake_utc=next_wake)
