"""Read-only, typed 0.7.5 command guard. No shell, host runner, or default adapter."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
import re
from typing import Callable, Protocol


class Denied(ValueError):
    """Fixed public diagnostic. Never includes adapter, file or command output."""


def _deny() -> None:
    raise Denied("command denied")


class Operation(str, Enum):
    SYNTAX = "syntax_check"
    DIGEST = "source_digest"


def _keys(value: object, names: tuple[str, ...]) -> dict:
    if type(value) is not dict or len(value) != len(names):
        _deny()
    if any(type(k) is not str for k in value) or set(value) != set(names):
        _deny()
    return value


def _id(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        _deny()
    return value


def _seq(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        _deny()
    return value


def _revision(value: object) -> str | int:
    return _seq(value) if type(value) is int else _id(value)


def _path(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= 240 or not value.endswith(".py"):
        _deny()
    parts = value.split("/")
    if len(parts) > 16:
        _deny()
    for part in parts:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", part):
            _deny()
        if part.endswith(".") or ".." in part:
            _deny()
        base = part.split(".", 1)[0].upper()
        if base in ("CON", "PRN", "AUX", "NUL") or re.fullmatch(r"(COM|LPT)[0-9]", base):
            _deny()
        if part.casefold() in ("__pycache__", "node_modules", "credentials", "secrets"):
            _deny()
    return value


def _digest(value: object) -> str:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        _deny()
    return value


def _op(value: object) -> Operation:
    if type(value) is not str or value not in (Operation.SYNTAX.value, Operation.DIGEST.value):
        _deny()
    return Operation(value)


@dataclass(frozen=True, slots=True)
class Request:
    owner: str
    actor: str
    project: str
    task: str
    revision: str | int
    operation: Operation
    path: str


_IDENT = ("owner", "actor", "project", "task", "revision")


def _request(value: object) -> Request:
    d = _keys(value, _IDENT + ("operation", "path"))
    return Request(*(_id(d[k]) for k in _IDENT[:4]), _revision(d["revision"]),
                   _op(d["operation"]), _path(d["path"]))


def _digest_json(d: object) -> str:
    raw = json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode("utf-8")).hexdigest()


def _utc(n: object) -> int:
    if type(n) is not int or not 0 <= n <= 253402300799:
        _deny()
    return n


def _scope(items: object, parse: Callable, cap: int) -> list:
    if type(items) is not list or not 1 <= len(items) <= cap:
        _deny()
    out = [parse(x) for x in items]
    if len(set(out)) != len(out):
        _deny()
    return out


def _grant_pin(req: Request, wire: object, now: int) -> str:
    d = _keys(wire, _IDENT + ("expires", "operations", "paths"))
    # Rebuild from validated scalar values, not from adapter-owned mutable lists.
    local = {k: _id(d[k]) for k in _IDENT[:4]}
    local["revision"] = _revision(d["revision"])
    if any(local[k] != getattr(req, k) for k in _IDENT):
        _deny()
    local["expires"] = _utc(d["expires"])
    if now >= local["expires"]:
        _deny()
    ops = _scope(d["operations"], _op, 2)
    paths = _scope(d["paths"], _path, 256)
    if req.operation not in ops or req.path not in paths:
        _deny()
    local["operations"] = [op.value for op in ops]
    local["paths"] = paths
    return _digest_json(local)


@dataclass(frozen=True, slots=True)
class VerifiedAdmission:
    """Trusted ingress output, NEVER deserialized from request/project/tool/log data.

    The verifier checks owner authorization, one grant, durable stop fences, local
    isolated worker identity, approved sanitized copy, exact read-only regular
    file and controls. A digest identifies verified evidence; it does not verify it.
    """
    request: Request
    grant: dict
    utc_seconds: int
    fence_epoch: int
    worker_id: str
    copy_sha256: str
    source_sha256: str
    controls_sha256: str


@dataclass(frozen=True, slots=True)
class Fence:
    request: Request
    grant_sha256: str
    fence_epoch: int
    worker_id: str
    copy_sha256: str
    source_sha256: str
    controls_sha256: str


def _fence(req: Request, evidence: VerifiedAdmission) -> Fence:
    if type(evidence) is not VerifiedAdmission or type(evidence.request) is not Request:
        _deny()
    other = evidence.request
    if (other != req or type(other.revision) is not type(req.revision)
            or other.operation is not req.operation
            or any(type(getattr(other, k)) is not str for k in (*_IDENT[:4], "path"))):
        _deny()
    now = _utc(evidence.utc_seconds)
    return Fence(req, _grant_pin(req, evidence.grant, now), _seq(evidence.fence_epoch),
                 _id(evidence.worker_id), _digest(evidence.copy_sha256),
                 _digest(evidence.source_sha256), _digest(evidence.controls_sha256))


# This program runs ONLY in the adapter's pinned immutable worker image. Source
# arrives on pinned stdin. It is decoded as UTF-8 data, never imported or executed.
# No user-supplied code, filename, project path or environment reaches argv.
_PROGRAM = """import hashlib,sys
try:
    raw = sys.stdin.buffer.read(1048577)
    if len(raw) > 1048576 or hashlib.sha256(raw).hexdigest() != sys.argv[2]:
        sys.exit(2)
    if sys.argv[1] == "syntax_check":
        compile(raw.decode("utf-8"), "<source>", "exec", flags=1024, dont_inherit=True)
        sys.stdout.write("ok")
    elif sys.argv[1] == "source_digest":
        sys.stdout.write(hashlib.sha256(raw).hexdigest())
    else:
        sys.exit(2)
except (SyntaxError, UnicodeError, ValueError, OverflowError, RecursionError):
    sys.exit(1)
"""


@dataclass(frozen=True, slots=True)
class Command:
    fence: Fence
    argv: tuple[str, ...]
    working_directory: str
    environment: tuple[tuple[str, str], ...]


def _command(f: Fence) -> Command:
    return Command(f, ("/usr/bin/python3", "-I", "-S", "-B", "-W", "ignore", "-c",
                       _PROGRAM, f.request.operation.value, f.source_sha256),
                   "/work", (("LC_ALL", "C"),))


@dataclass(frozen=True, slots=True)
class WorkerResult:
    fence: Fence
    exit_code: int
    stdout: bytes


class WorkerPort(Protocol):
    """Trusted host wiring; no implementation, process spawn or fallback here."""
    def inspect(self, request: Request, /) -> VerifiedAdmission: ...

    def submit_if_current(self, expected: Fence, authorize: Callable[[VerifiedAdmission], Command],
                          /) -> WorkerResult:
        """At worker ingress acquire authoritative stop/launch fence, re-observe and
        call authorize exactly once with fresh verified evidence; exceptions deny.
        Start under that same fence before grant expiry; validate pinned source
        fd from immutable copy, pinned interpreter/libs, fixed cwd/env/argv,
        no ambient descriptors, shell, hooks, service commands or networking.
        Apply enforced whole-tree limits before start. Never persist/reuse commands.
        stderr is private and bounded; return only bounded stdout and exit status.
        """
        ...


@dataclass(frozen=True, slots=True)
class Receipt:
    operation: str
    source_sha256: str
    result: str


def dispatch(request: dict, *, worker: WorkerPort) -> Receipt:
    """Submit exactly once. Bind worker and authorization in trusted code, not RPC input."""
    req = _request(request)
    try:
        initial = worker.inspect(req)
        fence = _fence(req, initial)
        first_time = initial.utc_seconds
        consumed = False
        authorized = False

        def at_entry(fresh: VerifiedAdmission) -> Command:
            nonlocal consumed, authorized
            if consumed:
                authorized = False
                _deny()
            consumed = True
            if _fence(req, fresh) != fence or fresh.utc_seconds < first_time:
                _deny()
            authorized = True
            return _command(fence)

        try:
            result = worker.submit_if_current(fence, at_entry)
        finally:
            # Even a captured callback cannot mint another command after return.
            consumed = True
        if not authorized or type(result) is not WorkerResult or result.fence is not fence:
            _deny()
        if type(result.exit_code) is not int or result.exit_code != 0:
            _deny()
        expected = b"ok" if req.operation is Operation.SYNTAX else fence.source_sha256.encode("ascii")
        if type(result.stdout) is not bytes or result.stdout != expected:
            _deny()
        return Receipt(req.operation.value, fence.source_sha256, expected.decode("ascii"))
    except Exception:
        # Never retry an uncertain submission or leak adapter diagnostics to clients.
        pass
    raise Denied("command denied")
