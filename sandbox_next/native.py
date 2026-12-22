"""Disabled 0.8.0 candidate: a private, path-scoped adapter for 0.7.4 Workspace.call.

No server, process, default installer, filesystem, network or fallback. Construct
inside trusted local ingress only. A JSON-RPC client never receives these objects.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import ContextManager, Protocol, Callable


class Denied(ValueError):
    """No new native call was admitted."""


class Hold(RuntimeError):
    """A native call may have happened. Do not retry; reconcile with the owner."""


def _need(condition):
    if not condition:
        raise Denied("native call refused")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _keys(d, names):
    _need(type(d) is dict and len(d) == len(names) and all(type(k) is str for k in d)
          and set(d) == set(names))


def _id(s):
    _need(type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", s))
    return s


def _native_id(s):
    _need(type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", s))
    return s


def _digest(s):
    _need(type(s) is str and re.fullmatch(r"[0-9a-f]{64}", s))
    return s


def _utc(n):
    _need(type(n) is int and 0 <= n < 2**63)
    return n


def _path(s):
    _need(type(s) is str and 0 < len(s) <= 200)
    parts = s.split("/")
    _need(len(parts) <= 32 and parts[0].lower() not in ("task.md", "output"))
    for p in parts:
        _need(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) and not p.endswith("."))
        _need(not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", p.split(".")[0], re.I))
    return s


def _op(s):
    _need(type(s) is str and s in ("read", "write"))
    return s


def _array(v, fn, maximum):
    _need(type(v) is list and 0 < len(v) <= maximum)
    vals = [fn(e) for e in v]
    _need(vals == sorted(set(vals)))
    return vals


def _source(s):
    _need(type(s) is str and len(s) <= 32768 and len(s.encode("utf-8")) <= 32768)
    return s


@dataclass(frozen=True, slots=True)
class Peer:
    """From the private owner-side launcher, NOT clientInfo or tool arguments."""
    owner: str
    actor: str
    client: str
    channel: str


@dataclass(frozen=True, slots=True)
class Read:
    pass


@dataclass(frozen=True, slots=True)
class Write:
    source_sha256: str
    content: str
    operation_id: str


@dataclass(frozen=True, slots=True)
class Edit:
    source_sha256: str
    before: str
    after: str
    operation_id: str


@dataclass(frozen=True, slots=True)
class Intent:
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    operation: str
    path: str
    peer: Peer
    grant_sha256: str
    expires: int
    tool: str
    call_sha256: str


class Workspace074(Protocol):
    """Structural subset of native_mcp074.workspace.Workspace; never an RPC argument."""
    task: str
    recipient: str
    binding: str
    sealed: bool
    tools: list[str]
    files: dict[str, str]
    editable: frozenset[str]

    def call(self, name: str, args: dict, cancelled: Callable[[], bool], /) -> dict: ...


@dataclass(frozen=True, slots=True)
class Evidence:
    """Only the private host can supply this from its own evidence under the fence."""
    intent: Intent                    # independently matched to authenticated session & registry
    role: str                         # independent primary/secondary registry slot
    recipient: str                    # owner-approved return principal in the native grant
    native_grant_sha256: str          # native 074 grant bytes, NOT outer canonical grant
    source_sha256: str                # exact current sanitized copy member
    after_sha256: str                 # separately approved sanitized result; same as source for read
    copy_sha256: str                  # exact isolated copy evidence
    controls_sha256: str              # isolation, limits, pause/stop, durable revocation evidence
    protocol: str
    phase: str
    capabilities: frozenset[str]      # actual negotiated 074 catalog on THIS channel
    utc: int                          # trusted current UTC at ingress


@dataclass(frozen=True, slots=True)
class Lease:
    proof: Evidence
    workspace: Workspace074


class Admission(Protocol):
    def current(self, lease: Lease, /) -> Evidence:
        """Under the same live fence, recheck durable authority, copy, private peer,
        channel readiness, binding and current UTC immediately before forwarding.
        Fail if the fence is no longer held. A cached receipt is not evidence.
        """
        ...

    def at_ingress(self, expected: Intent, /) -> ContextManager[Lease]:
        """Owner-side authority, NOT a converter from caller-provided fields.
        Independently match one active, unrevoked grant in the restart-safe registry;
        authenticate the exact private peer/channel; confirm the existing native
        workspace/recipient/binding, freshly negotiated readiness, allowed tool and
        sanitized input/output, copy, isolation, limits and stop. Hold exclusive
        authorizing state across the native call; no workspace replacement, concurrent
        mutation or revocation gap. Enforce expiry at the operation boundary.
        Missing atomicity/controls, inactive session or uncertain previous call:
        do not yield. Never manufacture evidence by echoing expected.
        """
        ...


@dataclass(frozen=True, slots=True)
class Receipt:
    """A scoped observation of the disposable workspace, never release/test evidence."""
    tool: str
    path: str
    sha256: str
    content: str | None


def _prepare(peer, grant, request, typed):
    identity = ("owner", "actor", "project", "task", "revision")
    _keys(grant, identity + ("expires", "operations", "paths"))
    _keys(request, identity + ("operation", "path"))
    def identity_of(d):
        return tuple(_id(d[k]) for k in identity[:4]) + (_digest(d["revision"]),)
    ids = identity_of(request)
    _need(identity_of(grant) == ids)
    _need(type(peer) is Peer and (_id(peer.owner), _id(peer.actor)) == ids[:2])
    _native_id(peer.client)
    _native_id(peer.channel)
    expires = _utc(grant["expires"])
    ops = _array(grant["operations"], _op, 2)
    paths = _array(grant["paths"], _path, 64)
    op, path = _op(request["operation"]), _path(request["path"])
    _need(op in ops and path in paths)
    rebuilt = dict(zip(identity, ids), expires=expires, operations=ops, paths=paths)
    if type(typed) is Read and op == "read":
        tool, args = "read_file", {"path": path}
    elif type(typed) is Write and op == "write":
        tool = "write_file"
        args = dict(path=path, sha256=_digest(typed.source_sha256),
                    content=_source(typed.content), operation_id=_native_id(typed.operation_id))
    elif type(typed) is Edit and op == "write":
        tool = "edit_file"
        args = dict(path=path, sha256=_digest(typed.source_sha256), before=_source(typed.before),
                    after=_source(typed.after), operation_id=_native_id(typed.operation_id))
        _need(typed.before and typed.before != typed.after)
    else:
        raise Denied("native call refused")
    return (Intent(*ids, op, path, peer, _sha(_canonical(rebuilt)), expires, tool,
                   _sha(_canonical({"name": tool, "arguments": args}))), args, ops)


def _checked(lease, i, args, ops):
    _need(type(lease) is Lease and type(lease.proof) is Evidence)
    p, w = lease.proof, lease.workspace
    _need(type(p.intent) is Intent and p.intent == i)
    _need(p.role in ("primary", "secondary") and
          (p.role == "primary" or (ops == ["read"] and i.operation == "read")))
    _need(p.protocol in ("2025-11-25", "2025-06-18") and p.phase == "ready")
    _need(type(p.capabilities) is frozenset and i.tool in p.capabilities)
    _need(_utc(p.utc) < i.expires and w.sealed is False)
    _need(w.task == i.task and _native_id(w.recipient) == _native_id(p.recipient))
    _need(_digest(w.binding) == _digest(p.native_grant_sha256))
    _digest(p.copy_sha256)
    _digest(p.controls_sha256)
    _need(type(w.tools) is list and i.tool in w.tools and type(w.files) is dict)
    old = _source(w.files[i.path])
    _need(_sha(old.encode()) == _digest(p.source_sha256))
    if i.operation == "read":
        new = old
    else:
        _need(type(w.editable) is frozenset and i.path in w.editable and
              args["sha256"] == p.source_sha256)
        if i.tool == "write_file":
            new = args["content"]
        else:
            before, after = args["before"], args["after"]
            pos = old.find(before)
            _need(pos >= 0 and old.find(before, pos + 1) == -1)
            new = old[:pos] + after + old[pos + len(before):]
        _need(new != old)
    expected = _sha(_source(new).encode())
    _need(expected == _digest(p.after_sha256))
    return w, expected


def _receipt(i, expected, raw):
    if i.tool == "read_file":
        _keys(raw, ("path", "content", "sha256"))
        body = _source(raw["content"])
        _need(type(raw["path"]) is str and raw["path"] == i.path and
              _sha(body.encode()) == expected)
    else:
        _keys(raw, ("affected_files", "sha256"))
        entries = raw["affected_files"]
        _need(type(entries) is list and len(entries) == 1)
        _keys(entries[0], ("path", "operation", "match_quality"))
        _need(entries[0] == dict(path=i.path, operation="update", match_quality="exact"))
        body = None
    _need(_digest(raw["sha256"]) == expected)
    return Receipt(i.tool, i.path, expected, body)


@dataclass(frozen=True, slots=True)
class NativeCandidate:
    """Only explicit host construction; an unconfigured process has no route."""
    peer: Peer
    admission: Admission

    def dispatch(self, grant: dict, request: dict, typed: Read | Write | Edit) -> Receipt:
        attempted = False
        completed = None
        try:
            intent, args, ops = _prepare(self.peer, grant, request, typed)
            with self.admission.at_ingress(intent) as lease:
                w, expected = _checked(lease, intent, args, ops)
                fresh = self.admission.current(lease)
                _need(type(fresh) is Evidence and lease.proof.utc <= _utc(fresh.utc) < intent.expires
                      and fresh == replace(lease.proof, utc=fresh.utc))
                attempted = True
                # Synchronous path-local operations only: no worker, diff, media,
                # command, prompt, result sealing or unrestricted session dispatch.
                raw = w.call(intent.tool, args, lambda: False)
                observed = _receipt(intent, expected, raw)
                _need(_sha(_source(w.files[intent.path]).encode()) == expected)
                completed = observed
            _need(completed is not None)
            return completed
        except Exception:
            pass
        if attempted:
            raise Hold("native outcome requires reconciliation")
        raise Denied("native call refused")
