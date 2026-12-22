"""Offline 0.7.5 permission preview. No approval, launch, file or network API."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import BinaryIO, Protocol, TextIO


class Denied(ValueError):
    """Deliberately omits input, host locations and adapter diagnostics."""


@dataclass(frozen=True, slots=True)
class OwnerDecision:
    # Must be loaded from the authenticated owner's durable UI, never CLI input.
    owner: str
    task: str
    previewed_at: int
    approved_at: int
    digest: str


class Authority(Protocol):
    """Host supplies all three methods; there is no default trusting adapter."""

    def current(self, task: str, now: int) -> bytes:
        """Verified *current* policy JSON from one consistent owner-side view.

        Check issued instance, manifest contents, path confinement, sanitation,
        sandbox limits, isolation, stop and revocation against durable sources.
        Deny missing/unknown controls. Never return project-provided policy.
        """
        ...

    def authorize(self, grant: dict, request: dict, now: int) -> bool:
        """Fresh independent registry check (including durable revocation)."""
        ...

    def decision(self, task: str) -> OwnerDecision | None:
        """Authenticated decision for this task, with no autonomous approvals."""
        ...


def _need(ok: bool) -> None:
    if not ok:
        raise Denied("invalid or unavailable permission preview")


def _pairs(items):
    result = {}
    for key, value in items:
        _need(key not in result)
        result[key] = value
    return result


def _load(raw: bytes, limit: int = 131072) -> dict:
    _need(type(raw) is bytes and 0 < len(raw) <= limit)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=lambda _: _need(False))
    except (ValueError, RecursionError):
        raise Denied("invalid permission JSON") from None
    _need(type(value) is dict)
    return value


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _keys(obj, names: str):
    _need(type(obj) is dict and obj.keys() == set(names.split()))


def _number(x, minimum=0):
    _need(type(x) is int and minimum <= x <= 2**53 - 1)


def _token(x):
    _need(type(x) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", x) is not None)


def _hex(x):
    _need(type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x) is not None)


def _path(x):
    _need(type(x) is str and 0 < len(x) <= 512)
    # Exact relative POSIX names only: no empty components, globs or escaping.
    for part in x.split("/"):
        _need(re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", part) is not None
              and part not in (".", "..") and not part.endswith("."))


def _array(x, validator, nonempty=False):
    _need(type(x) is list and int(nonempty) <= len(x) <= 256)
    for item in x:
        validator(item)
    _need(len(set(x)) == len(x))


def _operation(op):
    _need(type(op) is str and op in ("read", "write"))


def _scope(scope, task, at, now):
    _keys(scope, "grant excluded_paths instance current_revision")
    grant = scope["grant"]
    _keys(grant, "owner actor project task revision expires operations paths")
    for k in ("owner", "actor", "project", "task"):
        _token(grant[k])
    _need(grant["task"] == task)
    # Independent current manifest digest (not a copy of the grant field).
    _hex(scope["current_revision"])
    _hex(grant["revision"])
    _need(grant["revision"] == scope["current_revision"])
    _token(scope["instance"])  # Never reused after revocation or reissue.
    _number(grant["expires"])
    _need(at <= now < grant["expires"])
    _array(grant["operations"], _operation, True)
    _array(grant["paths"], _path, True)
    _array(scope["excluded_paths"], _path)
    for p in grant["paths"]:
        for x in scope["excluded_paths"]:
            _need(p != x and not p.startswith(x + "/") and not x.startswith(p + "/"))
    return grant


def _document(state: dict, task: str, at: int, now: int):
    _token(task)
    _number(at)
    _number(now)
    _keys(state, "primary external_context limits commands network workspace "
                 "controls_verified sanitized stop stopped")
    _need(state["controls_verified"] is True and state["sanitized"] is True)
    _need(state["workspace"] == "local-disposable-copy")
    _need(state["stop"] == "owner-revoke" and state["stopped"] is False)
    _need(state["commands"] == [] and state["network"] is False)
    limits = state["limits"]
    _keys(limits, "wall_seconds cpu_seconds memory_bytes max_files max_bytes")
    for value in limits.values():
        _number(value, 1)
    primary = _scope(state["primary"], task, at, now)
    grants = [primary]
    if state["external_context"] is not None:
        ext = _scope(state["external_context"], task, at, now)
        _need(ext["project"] != primary["project"] and ext["operations"] == ["read"])
        _need(all(ext[k] == primary[k] for k in ("owner", "actor", "task")))
        _need(state["external_context"]["instance"] != state["primary"]["instance"])
        grants.append(ext)
    doc = dict(schema="dot-permission-preview/0.7.5-v1", previewed_at=at,
               alias=primary["project"], policy=state, unlisted_paths="denied",
               read_paths=primary["paths"] if "read" in primary["operations"] else [],
               write_paths=primary["paths"] if "write" in primary["operations"] else [],
               ttl_seconds_at_preview=min(g["expires"] for g in grants) - at)
    return doc, grants


def _live(authority: Authority, task: str, at: int, now: int) -> bytes:
    _token(task)
    _number(now)
    _number(at)
    _need(at <= now)
    try:
        doc, grants = _document(_load(authority.current(task, now)), task, at, now)
        # Freeze the displayed policy before passing independent objects to adapters.
        encoded = _canonical(doc)
        for grant in grants:
            frozen_grant = _canonical(grant)
            for op in grant["operations"]:
                for path in grant["paths"]:
                    request = {k: grant[k] for k in ("owner", "actor", "project", "task", "revision")}
                    request.update(operation=op, path=path)
                    _need(authority.authorize(json.loads(frozen_grant), request, now) is True)
        return encoded
    except Exception:
        raise Denied("current permission not verified") from None


def preview(authority: Authority, task: str, now: int) -> bytes:
    """Canonical JSON bytes for the complete owner preview; never a capability."""
    return _live(authority, task, now, now)


def digest(document: bytes) -> str:
    """Public fingerprint only. Knowledge of this value is NOT confirmation."""
    return hashlib.sha256(document).hexdigest()


def confirmation_valid(authority: Authority, task: str, now: int) -> bool:
    """Recheck a separate durable owner decision. No privilege or action is issued."""
    try:
        _token(task)
        _number(now)
        decision = authority.decision(task)
        _need(type(decision) is OwnerDecision and decision.task == task)
        _token(decision.owner)
        _hex(decision.digest)
        _number(decision.previewed_at)
        _number(decision.approved_at)
        _need(decision.previewed_at <= decision.approved_at <= now)
        data = _live(authority, task, decision.previewed_at, now)
        owner = json.loads(data)["policy"]["primary"]["grant"]["owner"]
        return owner == decision.owner and digest(data) == decision.digest
    except Exception:
        return False


def _display(doc, verified):
    canonical = _canonical(doc)
    header = "CURRENT OWNER-SIDE PREVIEW" if verified else "UNVERIFIED OFFLINE PREVIEW"
    return (header + " (display only; not an approval)\n"
            + json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            + "\nCanonical preview SHA-256: " + digest(canonical))


def render(document: bytes) -> str:
    """Render a saved document as unverified. Reject forged/misleading derived fields."""
    obj = _load(document, 524288)
    _keys(obj, "schema previewed_at alias policy unlisted_paths read_paths write_paths ttl_seconds_at_preview")
    policy = obj["policy"]
    _need(type(policy) is dict and type(policy.get("primary")) is dict
          and type(policy["primary"].get("grant")) is dict)
    task = policy["primary"]["grant"].get("task")
    rebuilt, _ = _document(policy, task, obj["previewed_at"], obj["previewed_at"])
    # Byte comparison distinguishes e.g. JSON true from integer 1.
    _need(_canonical(obj) == _canonical(rebuilt))
    return _display(rebuilt, False)


def main(argv=None, *, authority: Authority | None = None, stdin: BinaryIO | None = None,
         stdout: TextIO | None = None, stderr: TextIO | None = None, clock=time.time) -> int:
    """inspect < saved.json | show TASK | check TASK. The host injects its authority."""
    args = list(sys.argv[1:] if argv is None else argv)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    if args in (["--help"], ["-h"]):
        print("preview inspect < preview.json | preview show TASK | preview check TASK", file=out)
        return 0
    try:
        if args == ["inspect"]:
            stream = sys.stdin.buffer if stdin is None else stdin
            result = render(stream.read(524289))
        elif len(args) == 2 and args[0] in ("show", "check") and authority is not None:
            now = int(clock())  # Production clock is a trusted host UTC clock.
            if args[0] == "show":
                result = _display(json.loads(preview(authority, args[1], now)), True)
            else:
                _need(confirmation_valid(authority, args[1], now))
                result = "Owner confirmation matches current preview; no action taken."
        else:
            raise Denied()
        print(result, file=out)
        return 0
    except Exception:
        print("Permission preview denied or unavailable. No action taken.", file=err)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
