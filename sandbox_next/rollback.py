"""Offline-only, opt-in 0.8.0 rollback for one isolated synthetic fixture.

No path is opened. Transactions replace an in-memory image, never a service.
Only trusted host code owns a Fixture or supplies its Authority and clock.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Callable, Protocol


class Rejected(ValueError):
    """Fixed diagnostic codes only; no paths, source, grants or secrets."""


def need(ok, reason="invalid"):
    if not ok:
        raise Rejected(reason)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wire(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def token(s):
    need(type(s) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", s))
    return s


def digest(s):
    need(type(s) is str and re.fullmatch(r"[0-9a-f]{64}", s))
    return s


def path(s):
    need(type(s) is str and 0 < len(s) <= 1024 and len(s.split("/")) <= 32)
    for c in s.split("/"):
        need(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", c) and not c.endswith("."))
        need(c.split(".")[0].upper() not in ("CON", "NUL", "AUX", "PRN"))
        need(not re.fullmatch(r"(COM|LPT)[1-9]", c.split(".")[0], re.I))
    return s


def layout(keys):
    lower = [k.lower() for k in keys]
    whole = set(lower)
    need(len(whole) == len(lower), "alias")
    for p in lower:
        parts = p.split("/")
        need(not any("/".join(parts[:i]) in whole for i in range(1, len(parts))), "overlap")


def moment(n):
    need(type(n) is int and 0 <= n < 2**63)
    return n


def data(b):
    need(type(b) is bytes and len(b) <= 1024 * 1024)
    return b


def tree(t):
    need(type(t) is dict and len(t) <= 256)
    result = {path(k): data(v) for k, v in t.items()}
    layout(result)
    need(sum(map(len, result.values())) <= 8 * 1024 * 1024, "budget")
    return result


def blob(b):
    return None if b is None else sha(b)


def grant(raw):
    need(type(raw) is dict and set(raw) == set("owner actor project task revision expires operations paths".split()))
    g = {k: token(raw[k]) for k in ("owner", "actor", "project", "task")}
    g.update(revision=digest(raw["revision"]), expires=moment(raw["expires"]))
    ops, paths = raw["operations"], raw["paths"]
    need(type(ops) is list and ops == ["read", "write"], "scope")
    need(type(paths) is list and 0 < len(paths) <= 256)
    ps = [path(k) for k in paths]
    need(ps == sorted(set(ps)), "scope")
    layout(ps)
    return dict(g, operations=list(ops), paths=ps)


class Authority(Protocol):
    def lease(self, *, grant_json: bytes, intent_json: bytes,
              now: int) -> AbstractContextManager[bool]:
        """Under a durable owner-side lock verify current live grant, tested/sanitized
        diff, exact owner decision and requests; spend this step's single-use approval.
        Hold through commit; stale/revoked/unknown is denied. No callback into fixture.
        """
        ...


@dataclass(frozen=True)
class Change:
    name: str
    before: str | None           # None = absent; SHA256(empty bytes) is not absent
    after: bytes | None          # None = delete


@dataclass(frozen=True)
class Plan:
    changes: tuple[Change, ...]
    tests_sha256: str             # authority must independently attest PASS on this exact diff


def checked(p):
    need(type(p) is Plan and type(p.changes) is tuple and 0 < len(p.changes) <= 256)
    digest(p.tests_sha256)
    for c in p.changes:
        need(type(c) is Change)
        path(c.name)
        if c.before is not None:
            digest(c.before)
        if c.after is not None:
            data(c.after)
        need(c.before != blob(c.after), "no_change")
    names = [c.name for c in p.changes]
    need(names == sorted(set(names)), "order")
    layout(names)
    need(sum(len(c.after or b"") for c in p.changes) <= 8 * 1024 * 1024, "budget")
    return names


def fingerprint(p):
    checked(p)
    return sha(wire({"files": [[c.name, c.before, blob(c.after)] for c in p.changes],
                     "tests_sha256": p.tests_sha256}))


@dataclass(frozen=True)
class _State:
    files: dict
    epoch: int = 0
    phase: str = "new"
    binding: tuple = ()
    saved: tuple = ()
    remaining: tuple = ()
    fenced: int = 0
    audit: tuple = ()


class Fixture:
    """One memory-only transaction. Fresh incarnation on reconstruction; no import/resume API."""

    def __init__(self, *, owner: str, project: str, files: dict, authority: Authority,
                 utc: Callable[[], int], enabled: bool = False):
        need(enabled is True and callable(utc) and callable(getattr(authority, "lease", None)), "disabled")
        self._owner, self._project = token(owner), token(project)
        self._auth, self._utc = authority, utc
        self._id, self._lock = uuid.uuid4().hex, threading.Lock()
        self._s = _State(tree(files))

    def status(self):
        with self._lock:
            s = self._s
            return {"fixture": self._id, "phase": s.phase, "epoch": s.epoch, "audit": s.audit,
                    "files": {p: sha(b) for p, b in s.files.items()}}

    def owner_edit_fixture(self, changes: dict):
        """Trusted test driver only. Represents concurrent owner changes, including ABA."""
        need(type(changes) is dict and 0 < len(changes) <= 256)
        with self._lock:
            s = self._s
            out = dict(s.files)
            for k, v in changes.items():
                path(k)
                if v is None:
                    out.pop(k, None)
                else:
                    out[k] = data(v)
            self._s = _State(tree(out), s.epoch + 1, s.phase, s.binding, s.saved,
                             s.remaining, s.fenced, s.audit)

    def _intent(self, s, g, p, action, selected):
        names = checked(p)
        need(g["owner"] == self._owner and g["project"] == self._project, "identity")
        need(set(names) <= set(g["paths"]), "scope")
        key = (sha(wire(g)), fingerprint(p))
        if action == "capture":
            need(s.phase == "new", "stage")
            need(selected is None, "selection")
            chosen = tuple(names)
        elif action == "apply":
            need(s.phase == "captured" and s.binding == key, "stage")
            need(selected is None, "selection")
            chosen = tuple(names)
        elif action == "recover":
            need(s.phase == "applied" and s.binding == key, "stage")
            need(type(selected) is tuple and 0 < len(selected) <= len(names), "selection")
            chosen = tuple(path(k) for k in selected)
            need(list(chosen) == sorted(set(chosen)) and set(chosen) <= set(s.remaining), "selection")
        else:
            raise Rejected("action")
        if action != "capture":
            need(s.fenced == s.epoch, "owner_change")
        for c in p.changes:
            expect = blob(c.after) if action == "recover" and c.name in s.remaining else c.before
            need(blob(s.files.get(c.name)) == expect, "drift")
        op = "read" if action == "capture" else "write"
        identity = {k: g[k] for k in ("owner", "actor", "project", "task", "revision")}
        body = {"schema": "synthetic-rollback.v1", "fixture": self._id, "epoch": s.epoch,
                "action": action, "grant_sha256": key[0], "plan_sha256": key[1],
                "tests_sha256": p.tests_sha256,
                "requests": [dict(identity, operation=op, path=k) for k in chosen]}
        return key, chosen, wire(body)

    def intent(self, g: dict, p: Plan, action: str, *, selected=None) -> bytes:
        """Candidate for independent owner review. Never an authorization."""
        g = grant(g)
        with self._lock:
            return self._intent(self._s, g, p, action, selected)[2]

    def perform(self, g: dict, p: Plan, action: str, *, selected=None) -> str:
        """Returns an audit digest, not a byte snapshot or authority."""
        g = grant(g)
        with self._lock:
            s = self._s
            key, chosen, body = self._intent(s, g, p, action, selected)
            now = moment(self._utc())
            need(now < g["expires"], "expired")
            next_state = None
            try:
                with self._auth.lease(grant_json=wire(g), intent_json=body, now=now) as verified:
                    need(verified is True, "denied")
                    # All work is staged on detached copies. No partial live-tree mutation.
                    files, saved = dict(s.files), dict(s.saved)
                    remaining = set(s.remaining)
                    if action == "capture":
                        saved = {k: files.get(k) for k in chosen}
                        phase = "captured"
                    else:
                        replacement = ({c.name: c.after for c in p.changes} if action == "apply"
                                       else {k: saved[k] for k in chosen})
                        for k, b in replacement.items():
                            if b is None:
                                files.pop(k, None)
                            else:
                                files[k] = b
                        remaining = set(chosen) if action == "apply" else remaining.difference(chosen)
                        phase = "applied" if remaining else "recovered"
                    files = tree(files)
                    for c in p.changes:
                        need(blob(saved[c.name]) == c.before, "snapshot")
                        want = blob(c.after) if c.name in remaining else c.before
                        need(blob(files.get(c.name)) == want, "postcheck")
                    for k in set(files).union(s.files).difference(chosen):
                        need(files.get(k) == s.files.get(k), "unselected")
                    end = moment(self._utc())
                    need(now <= end < g["expires"], "expired")
                    # Single atomic publication of bytes, progress, generation and audit.
                    tag = sha(body)
                    candidate = _State(files, s.epoch + 1, phase, key, tuple(saved.items()),
                                       tuple(sorted(remaining)), s.epoch + 1, s.audit + (tag,))
                    self._s = candidate
                    next_state = candidate
            except BaseException as exc:
                # A lease exit may fail after commit: never resubmit. Existing state/audit
                # stays visible for owner inspection. Revoke further transitions.
                if self._s is not s:
                    t = self._s
                    self._s = _State(t.files, t.epoch, "quarantined", t.binding, t.saved,
                                     t.remaining, t.fenced, t.audit)
                if not isinstance(exc, Exception):
                    raise
                raise Rejected("denied_or_uncertain") from None
            need(next_state is not None, "denied")
            return next_state.audit[-1]
