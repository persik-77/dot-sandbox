"""Optional 0.8.0 Approval Center presentation. No transport, login or approval engine."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Callable, Literal, Protocol


class Unavailable(ValueError):
    """Fixed public error; adapters can carry private information in exceptions."""


Decision = Literal["approve", "deny"]


class AuthenticatedBackend(Protocol):
    """Trusted, host-installed, scoped to the current authenticated human owner.

    Both methods must authenticate on EVERY call. No method receives a client
    identity. current returns one authorized, sanitized, verified pending review.
    offer atomically checks the same current canonical document, authorization,
    expiry, revocation and unused review instance. It stages a human confirmation
    request only; it MUST NOT approve, apply changes, call a service or launch.
    Unknown outcomes must be reconciled by the host rather than retried.
    """

    def current(self) -> bytes: ...

    def offer(self, *, expected: bytes, decision: Decision) -> bool: ...


def _need(condition: bool) -> None:
    if not condition:
        raise Unavailable("Review unavailable; no confirmed decision.")


def _keys(obj, fields: str):
    _need(type(obj) is dict and obj.keys() == set(fields.split()))


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        _need(key not in out)
        out[key] = value
    return out


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _id(value):
    _need(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value) is not None)


def _hex(value):
    _need(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None)


def _path(value):
    _need(type(value) is str and 0 < len(value) <= 512)
    for part in value.split("/"):
        _need(re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", part) is not None
              and part not in (".", "..") and not part.endswith("."))


def _list(items, limit=128):
    _need(type(items) is list and 0 < len(items) <= limit)


def _epoch(value):
    _need(type(value) is int and 0 <= value <= 253402300799)


def _review(raw, now):
    _need(type(raw) is bytes and 0 < len(raw) <= 524288)
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    _keys(doc, "schema review_id core_digest grant service patch patch_sha256 files files_sha256 checks")
    _need(doc["schema"] == "approval-miniapp/1")
    _id(doc["review_id"])  # Host-unique for this pending review, never reused.
    _hex(doc["core_digest"])  # Independent core Review.digest, not the UI fingerprint.
    _id(doc["service"])
    grant = doc["grant"]
    _keys(grant, "owner actor project task revision expires operations paths")
    for field in ("owner", "actor", "project", "task"):
        _id(grant[field])
    _need(grant["actor"] != grant["owner"])
    _hex(grant["revision"])
    _epoch(now)
    _epoch(grant["expires"])
    _need(now < grant["expires"])
    ops, paths = grant["operations"], grant["paths"]
    _list(ops, 2)
    _need(all(type(o) is str and o in ("read", "write") for o in ops))
    _need(len(set(ops)) == len(ops) and "write" in ops)
    _list(paths)
    for path in paths:
        _path(path)
    _need(len(set(paths)) == len(paths))
    patch = doc["patch"]
    _need(type(patch) is str and 0 < len(patch) <= 131072 and bool(patch.strip()))
    # Keep the exact diff, not terminal escapes, bidi controls or implicit markup.
    _need(all(c.isprintable() or c in "\n\t" for c in patch))
    patch_bytes = patch.encode("utf-8")
    _need(len(patch_bytes) <= 131072)
    _hex(doc["patch_sha256"])
    _need(_sha(patch_bytes) == doc["patch_sha256"])
    _list(doc["files"])
    seen = set()
    for entry in doc["files"]:
        _keys(entry, "path before after")
        path = entry["path"]
        _path(path)
        _need(path in paths and path not in seen)
        seen.add(path)
        for label in ("before", "after"):
            if entry[label] is not None:
                _hex(entry[label])
        _need(entry["before"] != entry["after"])
    _hex(doc["files_sha256"])
    _need(_sha(_canon(doc["files"])) == doc["files_sha256"])
    _list(doc["checks"])
    names = set()
    for entry in doc["checks"]:
        _keys(entry, "name status suite_sha256 evidence_sha256 expected passed")
        _id(entry["name"])
        _need(entry["name"] not in names)
        names.add(entry["name"])
        _need(type(entry["status"]) is str and entry["status"] in ("pass", "fail", "not_run"))
        _hex(entry["suite_sha256"])
        n, passed = entry["expected"], entry["passed"]
        _need(type(n) is int and 1 <= n <= 2**53-1 and type(passed) is int and 0 <= passed <= n)
        _need((entry["status"] == "pass") == (passed == n))
        if entry["status"] == "not_run":
            _need(passed == 0)
            _need(entry["evidence_sha256"] is None)
        else:
            _hex(entry["evidence_sha256"])
    return doc


def project_core(*, task: str, digest: str, document: bytes, now: int) -> bytes:
    """Map the exact, authenticated Core.preview result to display bytes.

    Input MUST come directly from the trusted owner backend (never a client).
    Integrity checks below are not authentication or independent test evidence.
    Unsupported core versions/fields are denied rather than silently omitted.
    """
    try:
        _id(task)
        _hex(digest)
        _need(type(document) is bytes and 0 < len(document) <= 524288 and _sha(document) == digest)
        src = json.loads(document.decode("utf-8"), object_pairs_hook=_pairs)
        _keys(src, "schema grant instance service patch patch_sha256 files files_sha256 checks")
        _need(src["schema"] == "private-owner-review/0.8.0-v1" and _canon(src) == document)
        _need(type(src["grant"]) is dict and src["grant"].get("task") == task)
        _list(src["files"])
        paths = [f["path"] for f in src["files"]]
        _need(paths == sorted(paths))
        _list(src["checks"])
        names = [c["name"] for c in src["checks"]]
        _need(names == sorted(names))
        checks = []
        for c in src["checks"]:
            _keys(c, "name suite_sha256 report_sha256 expected passed revision patch_sha256 files_sha256")
            _need(c["revision"] == src["grant"]["revision"] and c["patch_sha256"] == src["patch_sha256"]
                  and c["files_sha256"] == src["files_sha256"])
            _need(c["expected"] == c["passed"])  # This exact core schema requires a passing suite.
            checks.append(dict(name=c["name"], status="pass",
                               evidence_sha256=c["report_sha256"], suite_sha256=c["suite_sha256"],
                               expected=c["expected"], passed=c["passed"]))
        out = {k:src[k] for k in ("grant","service","patch","patch_sha256","files","files_sha256")}
        out.update(schema="approval-miniapp/1", core_digest=digest, review_id=src["instance"], checks=checks)
        raw = _canon(out)
        _review(raw, now)
        return raw
    except Exception:
        pass
    raise Unavailable("Review unavailable; no confirmed decision.")


def _utc() -> int:
    return int(time.time())


class MiniApp:
    """Host creates this with a server-selected adapter, never request JSON."""

    def __init__(self, *, enabled: bool = False, backend: AuthenticatedBackend | None = None,
                 clock: Callable[[], int] = _utc):
        self._active = enabled is True
        self._backend = backend
        self._clock = clock

    def _snapshot(self):
        _need(self._active and self._backend is not None)
        raw = self._backend.current()
        doc = _review(raw, self._clock())
        encoded = _canon(doc)
        passed = all(c["status"] == "pass" for c in doc["checks"])
        return doc, encoded, passed

    def view(self) -> dict:
        """A display copy and its public fingerprint. Neither is a capability."""
        try:
            doc, encoded, passed = self._snapshot()
            return {"review": doc, "fingerprint": _sha(encoded), "can_request_approval": passed}
        except Exception:
            pass
        raise Unavailable("Review unavailable; no confirmed decision.")

    def propose(self, body: dict) -> dict:
        """Stage a separate human confirmation for the exact review, never approve."""
        try:
            _keys(body, "fingerprint decision")
            fingerprint, decision = body["fingerprint"], body["decision"]
            _hex(fingerprint)
            _need(type(decision) is str and decision in ("approve", "deny"))
            doc, encoded, passed = self._snapshot()
            _need(fingerprint == _sha(encoded) and (passed or decision == "deny"))
            # Only independently fetched server bytes go to the conditional adapter.
            # The adapter is responsible for closing the fetch -> offer race.
            _need(self._backend.offer(expected=encoded, decision=decision) is True)
            return {"state": "awaiting_owner_confirmation"}
        except Exception:
            pass
        raise Unavailable("Review unavailable; no confirmed decision.")
