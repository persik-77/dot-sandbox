"""Disabled 0.8.0 disposable demo deployment. Bytes in memory only; never executes a patch."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Callable, ContextManager, Protocol


class Denied(ValueError):
    pass


class Unknown(RuntimeError):
    """Authority outcome uncertain. The target is quarantined, never retried."""


def need(ok):
    if not ok:
        raise Denied("demo deployment refused")


def canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def sha(b):
    return hashlib.sha256(b).hexdigest()


def token(v):
    need(type(v) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", v))
    return v


def digest(v):
    need(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v))
    return v


def ver(v):
    need(type(v) is str and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[a-z0-9.-]{1,32})?", v))
    return v


def path(v):
    need(type(v) is str and 0 < len(v) <= 512)
    parts = v.split("/")
    need(len(parts) <= 16)
    for p in parts:
        need(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}", p) and not p.endswith("."))
        need(not re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", p.split(".")[0], re.I))
    return v


def names(seq):
    need(type(seq) in (tuple, list) and 0 < len(seq) <= 128)
    out = tuple(sorted(path(v) for v in seq))
    fold = {v.casefold() for v in out}
    need(len(fold) == len(out))
    for v in fold:
        parts = v.split("/")
        need(not any("/".join(parts[:k]) in fold for k in range(1, len(parts))))
    return out


def utc(t):
    need(type(t) is int and 0 <= t < 2**63)
    return t


def tree(files):
    return sha(canon({p: sha(b) for p, b in files.items()}))


def copyfiles(files):
    need(type(files) is dict and len(files) <= 128)
    if files:
        names(list(files))
    need(all(type(b) is bytes and len(b) <= 1048576 for b in files.values()))
    need(sum(map(len, files.values())) <= 8 * 1048576)
    return dict(files)


@dataclass(frozen=True)
class Edit:
    path: str
    before: str | None  # None means explicitly absent
    after: bytes | None  # None means delete


@dataclass(frozen=True)
class Ticket:
    # Only give this object to the trusted owner-side adapter, never to a worker.
    manifest: bytes
    grant: bytes
    owner: str
    nonce: str
    scope_sha: str
    plan_sha: str
    suite_sha: str


@dataclass(frozen=True)
class Proof:
    # Produced only by the injected authority from independent records.
    owner: str
    nonce: str
    permission_sha: str
    approval_plan_sha: str
    tested_plan_sha: str
    tested_suite_sha: str
    passed: int
    all_passed: bool
    sanitized: bool
    local_disposable: bool
    valid_until: int


class Authority(Protocol):
    def consume(self, ticket: Ticket, at: int) -> ContextManager[Proof]:
        """Durable single use. See integration contract in REPORT."""
        ...


@dataclass(frozen=True)
class Receipt:
    plan_sha: str
    result_sha: str
    version: str


class DemoTarget:
    """Explicitly create a new logical target. It has no mount, service or host file API."""
    __slots__ = ("_owner", "_project", "_id", "_version", "_next", "_allow", "_files",
                 "_lock", "_audit", "_quarantine", "_spent")

    def __init__(self, *, owner, project, version, allow_version, allowed_paths, files):
        self._owner, self._project = token(owner), token(project)
        self._version, self._next = ver(version), ver(allow_version)
        need(self._version != self._next)
        self._allow = names(allowed_paths)
        self._files = copyfiles(files)
        names(list(set(self._files) | set(self._allow)))
        self._id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._audit = deque(maxlen=256)
        self._quarantine = False
        self._spent = set()

    @property
    def target_id(self):
        return self._id

    def snapshot(self):
        with self._lock:
            return self._version, dict(self._files)

    def audit(self):
        with self._lock:
            return tuple(self._audit)

    def _plan(self, grant, request, edits, nonce, suite_sha, at):
        utc(at)
        need(not self._quarantine and type(grant) is dict and type(request) is dict)
        ids = ("owner", "actor", "project", "task", "revision")
        need(set(grant) == set(ids) | {"expires", "operations", "paths"})
        need(set(request) == set(ids) | {"operation", "paths", "target_id", "version", "next_version"})
        for k in ids:
            check_id = digest if k == "revision" else token
            need(check_id(grant[k]) == check_id(request[k]))
        need(grant["owner"] == self._owner and grant["project"] == self._project)
        need(utc(grant["expires"]) > at)
        need(type(grant["operations"]) is list and grant["operations"] == ["write"])
        need(request["operation"] == "write")
        grants = names(grant["paths"])
        scope = names(request["paths"])
        need(set(scope) <= set(grants) and set(scope) <= set(self._allow))
        need(request["target_id"] == self._id and request["version"] == self._version
             and request["next_version"] == self._next and self._version != self._next)
        token(nonce)
        digest(suite_sha)
        need(type(edits) is tuple and 0 < len(edits) <= 128)
        need(all(type(e) is Edit for e in edits))
        need(names([e.path for e in edits]) == scope)
        after = dict(self._files)
        delta = []
        for e in sorted(edits, key=lambda x: x.path):
            old = self._files.get(e.path)
            need((None if old is None else sha(old)) == (None if e.before is None else digest(e.before)))
            need(e.after is None or (type(e.after) is bytes and len(e.after) <= 1048576))
            need(old != e.after)
            if e.after is None:
                del after[e.path]
            else:
                after[e.path] = e.after
            delta.append([e.path, e.before, None if e.after is None else sha(e.after)])
        after = copyfiles(after)
        g = canon(grant)
        # Bind every change, including absent-vs-empty, the full before/after trees,
        # exact request identity, test suite and the independent single-use owner decision.
        m = canon({"schema": "dot.demo.deploy/0.8.0", "request": request, "grant_sha": sha(g),
                   "nonce": nonce, "source": tree(self._files), "result": tree(after),
                   "patch": delta, "suite": suite_sha})
        return Ticket(m, g, self._owner, nonce, sha(g), sha(m), suite_sha), after

    def prepare(self, grant, request, edits, *, nonce, suite_sha, at):
        """Read-only manifest for the separate owner approval and test attestation."""
        with self._lock:
            return self._plan(grant, request, edits, nonce, suite_sha, at)[0]

    def _check(self, files, wanted):
        need(tree(files) == wanted)

    def apply(self, grant, request, edits, *, nonce, suite_sha, authority: Authority,
              clock: Callable[[], int], enabled=False):
        need(enabled is True and callable(clock) and authority is not None)
        with self._lock:
            start = utc(clock())
            ticket, after = self._plan(grant, request, edits, nonce, suite_sha, start)
            need(nonce not in self._spent and len(self._spent) < 1024)
            before, version = self._files, self._version
            wanted = json.loads(ticket.manifest)["result"]
            completed = False
            self._spent.add(nonce)  # fail closed locally even if an adapter raises on entry
            self._audit.append(("attempt", ticket.plan_sha))
            try:
                at_entry = utc(clock())
                need(start <= at_entry < json.loads(ticket.grant)["expires"])
                with authority.consume(ticket, at_entry) as proof:
                    need(type(proof) is Proof and
                         (proof.owner, proof.nonce, proof.permission_sha, proof.approval_plan_sha,
                          proof.tested_plan_sha, proof.tested_suite_sha) ==
                         (ticket.owner, nonce, ticket.scope_sha, ticket.plan_sha,
                          ticket.plan_sha, ticket.suite_sha))
                    need(type(proof.passed) is int and proof.passed > 0 and
                         proof.all_passed is True and proof.sanitized is True and
                         proof.local_disposable is True)
                    self._check(after, wanted)
                    at = utc(clock())
                    need(at_entry <= at < min(utc(proof.valid_until), json.loads(ticket.grant)["expires"]))
                    # Both fields and both checks are under one lock, including rollback.
                    self._files, self._version = after, self._next
                    self._check(self._files, wanted)
                    completed = True
                need(completed)  # suppressing context managers cannot manufacture success
            except Denied:
                self._files, self._version = before, version
                self._audit.append(("denied", ticket.plan_sha))
                raise
            except BaseException as exc:
                self._files, self._version = before, version
                self._quarantine = True
                self._audit.append(("unknown", ticket.plan_sha))
                if not isinstance(exc, Exception):
                    raise
                raise Unknown("authority or transaction outcome uncertain; do not retry") from None
            self._audit.append(("verified", ticket.plan_sha))
            return Receipt(ticket.plan_sha, wanted, self._version)
