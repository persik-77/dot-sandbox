"""Disabled, read-only 0.8.0 transport migration planner. No activation API.

Only a reviewed, sanitized local profile copy is supported. A host must inject
owner-side authorities; never deserialize those objects from a project or MCP.
A preview, even one confirmed by its owner, is not permission to change a file.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Literal, Protocol


Direction = Literal["forward", "rollback"]


class Held(ValueError):
    """Fixed diagnostics never interpolate configurations or host exceptions."""


def _need(condition, reason="invalid migration input"):
    if not condition:
        raise Held(reason)


def _call(method, *args):
    try:
        return method(*args)
    except Exception:
        pass
    raise Held("migration evidence unavailable")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _pin(x):
    return type(x) is str and re.fullmatch(r"[a-f0-9]{64}", x) is not None


def _id(x):
    return type(x) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", x) is not None


def _time(x):
    return type(x) is int and 0 <= x < 2**63


def _path(x):
    if type(x) is not str or len(x) > 1024:
        return False
    parts = x.split("/")
    return len(parts) <= 32 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith(".")
        and p.split(".")[0].upper() not in ("AUX", "NUL", "CON", "PRN")
        and not re.fullmatch(r"(COM|LPT)[1-9]", p.split(".")[0], re.I)
        for p in parts)


def _scope(grant, request, now):
    identity = ("owner", "actor", "project", "task", "revision")
    _need(type(grant) is dict and grant.keys() == set(identity + ("expires", "operations", "paths")))
    _need(type(request) is dict and request.keys() == set(identity + ("operation", "path")))
    for record in (grant, request):
        _need(all(_id(record[k]) for k in identity[:-1]) and _pin(record["revision"]))
    _need(all(request[k] == grant[k] for k in identity))
    _need(type(grant["operations"]) is list and 1 <= len(grant["operations"]) <= 2)
    _need(all(type(v) is str and v in ("read", "write") for v in grant["operations"]))
    _need(grant["operations"] == sorted(set(grant["operations"])) and "read" in grant["operations"])
    paths = grant["paths"]
    _need(type(paths) is list and 1 <= len(paths) <= 256 and all(_path(v) for v in paths))
    _need(paths == sorted(set(paths)) and _path(request["path"]) and request["path"] in paths)
    _need(type(request["operation"]) is str and request["operation"] == "read")
    _need(_time(grant["expires"]) and _time(now) and now < grant["expires"], "grant not current")
    return _json(grant), _json(request)


@dataclass(frozen=True, slots=True)
class Observation:
    """One trusted consistent snapshot for the scope, not a bag of tool results.

    archive is the byte-exact sanitized Coding Tools profile retained in an
    immutable owner backup (for rollback, the archive bound to this installation).
    installed is a read-only copy. None or uncertain evidence must not be promoted.
    Epoch changes on profile/backup, client, capability, job or policy changes.
    """
    scope: str
    observed_at: int
    epoch: str
    archive_id: str
    archive_sha256: str
    archived: bytes = field(repr=False)
    installed: bytes = field(repr=False)
    backup_verified: bool
    isolated_local_copy_verified: bool
    policy_verified: bool
    active_jobs: int | None
    native_verified: bool | None
    coding_tools_verified: bool | None
    rollback_lineage_verified: bool | None


@dataclass(frozen=True, slots=True)
class OwnerDecision:
    """Obtained only from the owner's authenticated review surface."""
    owner: str
    task: str
    proposal: str
    approved_at: int
    expires: int
    approved: bool


class Authority(Protocol):
    def utc_now(self) -> int: ...
    def authorize_primary(self, grant: dict, request: dict, now: int) -> bool:
        """Fresh durable exact primary-grant/revocation check; not agent approval."""
        ...
    def observe(self, scope: str, now: int) -> Observation:
        """Read only: resolve authenticated scope, durable archive, jobs and controls."""
        ...
    def decision(self, scope: str, proposal: str) -> OwnerDecision | None:
        """Look up a fresh, unrevoked, explicit decision; never prompt or grant here."""
        ...


@dataclass(frozen=True, slots=True)
class Preview:
    direction: Direction
    scope: str
    epoch: str
    archive_id: str
    before: str
    after: str
    archive_sha256: str
    proposal: str


@dataclass(frozen=True, slots=True)
class Reviewed:
    """Advisory record only. Neither executable nor a transferable capability."""
    preview: Preview
    reviewed_at: int
    status: Literal["OWNER_REVIEWED_PLAN_ONLY"] = "OWNER_REVIEWED_PLAN_ONLY"


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        _need(key not in out, "ambiguous profile")
        out[key] = value
    return out


def _bad_constant(_):
    raise Held("unsupported profile")


def _finite(token):
    value = float(token)
    _need(math.isfinite(value), "unsupported numeric value")
    return value


def _native_image(raw):
    """Replace exactly the top-level selector token; never reserialize other settings.

    This is an inert offline fixture schema, NOT a parser for arbitrary launchers.
    Only a literal unescaped selector and label are accepted. Preserve even the
    former profile's trailing LF, indentation, nested keys and non-ASCII bytes.
    """
    _need(type(raw) is bytes and 0 < len(raw) <= 65536, "unsupported profile")
    doc = raw.decode("utf-8")
    decoder = json.JSONDecoder(object_pairs_hook=_pairs, parse_constant=_bad_constant,
                               parse_float=_finite)
    root = decoder.decode(doc)
    _need(type(root) is dict and root.get("primary_transport") == "coding-tools", "not a legacy profile")
    def skip(i):
        while i < len(doc) and doc[i] in " \t\r\n":
            i += 1
        return i
    pos = skip(skip(0) + 1)
    while pos < len(doc) and doc[pos] != "}":
        key, key_end = decoder.raw_decode(doc, pos)
        colon = skip(key_end)
        _need(doc[colon] == ":")
        value_pos = skip(colon + 1)
        _, end = decoder.raw_decode(doc, value_pos)
        if key == "primary_transport":
            _need(doc[pos:key_end] == '"primary_transport"' and doc[value_pos:end] == '"coding-tools"',
                  "unsupported selector encoding")
            return (doc[:value_pos] + '"native-mcp"' + doc[end:]).encode("utf-8")
        pos = skip(end)
        if doc[pos] == ",":
            pos = skip(pos + 1)
    raise Held("missing selector")


class MigrationPlanner:
    """Host-only planning feature. Disabled by default, even with working adapters."""

    def __init__(self, authority: Authority, *, enable_planning: bool = False):
        self._authority = authority
        self._enabled = enable_planning is True

    def _build(self, grant, request, direction):
        _need(self._enabled, "planning disabled")
        _need(type(direction) is str and direction in ("forward", "rollback"))
        a = self._authority
        now = _call(a.utc_now)
        g, r = _scope(grant, request, now)
        # Bind both objects to this exact operation without admitting mutable aliases.
        scope = _sha(_json({"grant": _sha(g), "request": _sha(r), "domain": "migration-scope-v1"}))
        _need(_call(a.authorize_primary, json.loads(g), json.loads(r), now) is True, "primary grant refused")
        s = _call(a.observe, scope, now)
        _need(type(s) is Observation and s.scope == scope and _time(s.observed_at)
              and s.observed_at == now and _pin(s.epoch), "unbound or stale observation")
        _need(s.backup_verified is True and s.isolated_local_copy_verified is True
              and s.policy_verified is True, "unverified controls")
        _need(type(s.active_jobs) is int and s.active_jobs == 0, "active jobs or unknown occupancy")
        _need(_id(s.archive_id) and _pin(s.archive_sha256), "unverified archive")
        _need(type(s.archived) is bytes and 0 < len(s.archived) <= 65536
              and _sha(s.archived) == s.archive_sha256, "archive mismatch")
        native = _native_image(s.archived)
        if direction == "forward":
            _need(s.native_verified is True, "native readiness not proven")
            before, after = s.archived, native
        else:
            _need(s.coding_tools_verified is True and s.rollback_lineage_verified is True,
                  "rollback target or archive lineage not proven")
            before, after = native, s.archived
        _need(type(s.installed) is bytes and s.installed == before, "source configuration changed")
        params = dict(direction=direction, scope=scope, epoch=s.epoch, archive_id=s.archive_id,
                      before=_sha(before), after=_sha(after), archive_sha256=s.archive_sha256)
        digest = _sha(_json({"domain": "migration-plan-v1", **params}))
        return Preview(**params, proposal=digest), now, g, r

    def preview(self, grant: dict, request: dict, direction: Direction) -> Preview:
        """Present these pins/direction to the owner; no implied approval or write."""
        try:
            return self._build(grant, request, direction)[0]
        except Held:
            raise
        except Exception:
            pass
        raise Held("migration evidence unavailable")

    def reviewed_plan(self, grant: dict, request: dict, displayed: Preview) -> Reviewed:
        """Rebuild from current facts and authenticate the owner's exact proposal."""
        try:
            _need(type(displayed) is Preview and _pin(displayed.proposal))
            preview, now, g, r = self._build(grant, request, displayed.direction)
            _need(displayed == preview, "preview changed")
            d = _call(self._authority.decision, preview.scope, preview.proposal)
            identity = json.loads(g)
            _need(type(d) is OwnerDecision and d.approved is True and d.owner == identity["owner"]
                  and d.task == identity["task"] and d.proposal == preview.proposal
                  and _time(d.approved_at) and _time(d.expires)
                  and d.approved_at <= now < d.expires <= identity["expires"],
                  "explicit current owner confirmation required")
            # Refuse even a boundary-second race, not a best-effort cached decision.
            final, final_time, _, _ = self._build(json.loads(g), json.loads(r), preview.direction)
            _need(final_time == now and final == preview, "review window changed")
            return Reviewed(preview, now)
        except Held:
            raise
        except Exception:
            pass
        raise Held("migration evidence unavailable")
