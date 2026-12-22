"""Private 0.8.0 owner Approval Center. No listener, defaults, deployment or executor.

Only a trusted bootstrap constructs this object. Client input is limited to the
task reference, displayed digest, choice and opaque owner-interaction evidence.
A digest, an enabled switch, or a successful review is never authorization.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class Denied(ValueError):
    """Fixed message: never expose adapter errors, proof material or patch text."""


def _need(condition):
    if not condition:
        raise Denied("approval unavailable or denied")


def _token(x):
    return type(x) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", x) is not None


def _pin(x):
    return type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x) is not None


def _utc(x):
    return type(x) is int and 0 <= x < 2**53


def _path(x):
    return (type(x) is str and 0 < len(x) <= 240 and len(x.split("/")) <= 12
            and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", c)
                    and ".." not in c and not c.endswith(".") for c in x.split("/")))


def _canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    before: str | None  # None only for a newly created file
    after: str | None   # None only for a removed file


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    suite_sha256: str
    report_sha256: str
    revision: str
    patch_sha256: str
    files_sha256: str   # SHA256(canonical JSON file records sorted by path)
    expected: int
    passed: int         # verified full suite, no skips/errors/failures


@dataclass(frozen=True, slots=True)
class Candidate:
    grant: dict
    revision: str        # independently observed source, not copied from grant
    instance: str        # never reused across grant issuance
    service: str         # exact allow-listed alias, not a command
    patch: bytes         # sanitized, strictly UTF-8; bind original bytes
    files: tuple[FileChange, ...]
    checks: tuple[Check, ...]
    isolated_copy: bool
    controls_verified: bool
    sanitized: bool
    diff_verified: bool
    stop_clear: bool


class Fence(Protocol):
    def candidate(self) -> Candidate:
        """Trusted source: verify exact diff/source/file contents, independently
        pinned required suites and reports, sanitized disposable copy, service
        allowlist and durable STOP/revocation. Never accept child claims."""
        ...

    def authorize(self, grant: dict, request: dict, now: int) -> bool:
        """Current exact task registry; includes instance, expiry and revocation."""
        ...


class Source(Protocol):
    def hold(self, task: str) -> AbstractContextManager[Fence]:
        """Hold live immutable authority, source and checks through DB commit.
        Deny missing controls. Context exit releases locks; it must not suppress
        errors or defer validation until after the commit."""
        ...


@dataclass(frozen=True, slots=True)
class OwnerEvent:
    subject: str         # independently authenticated, NEVER from client fields
    principal: str       # exactly human-owner, never agent/service/delegation
    explicit: bool       # distinct human interaction on the exact decision
    task: str
    digest: str
    choice: str
    event_id: str        # unique, issued by verifier, not by client
    issued: int
    expires: int


@dataclass(frozen=True, slots=True)
class OwnerView:
    subject: str
    principal: str
    task: str
    issued: int
    expires: int


class Verifier(Protocol):
    def verify_view(self, proof: bytes, task: str) -> OwnerView:
        """Authenticate owner on the private read route; never supplies a decision."""
        ...

    def verify(self, proof: bytes, task: str, digest: str, choice: str) -> OwnerEvent:
        """Authenticate current owner and explicit bound action including channel,
        audience, anti-CSRF and freshness. A login/session alone is insufficient."""
        ...


class Clock(Protocol):
    def utc(self) -> int:
        """Authoritative nondecreasing UTC seconds; fail if uncertain."""
        ...


@dataclass(frozen=True, slots=True)
class Review:
    task: str
    digest: str
    document: bytes  # sanitized canonical data for the owner, not a capability


@dataclass(frozen=True, slots=True)
class Consumption:
    """One local journal transition only. Not a grant, command or reusable proof."""
    task: str
    digest: str
    service: str


def _review(fence, task, now):
    c = fence.candidate()
    _need(type(c) is Candidate and all(x is True for x in
          (c.isolated_copy, c.controls_verified, c.sanitized, c.diff_verified, c.stop_clear)))
    g = c.grant
    _need(type(g) is dict and g.keys() == set("owner actor project task revision expires operations paths".split()))
    _need(all(_token(g[k]) for k in ("owner", "actor", "project", "task")))
    _need(g["task"] == task and g["owner"] != g["actor"])
    _need(_pin(c.revision) and _pin(g["revision"]) and g["revision"] == c.revision)
    _need(_token(c.instance) and _token(c.service))
    _need(_utc(g["expires"]) and now < g["expires"])
    ops, paths = g["operations"], g["paths"]
    _need(type(ops) is list and 1 <= len(ops) <= 2 and "write" in ops
          and all(type(o) is str and o in ("read", "write") for o in ops) and len(set(ops)) == len(ops))
    _need(type(paths) is list and 1 <= len(paths) <= 256 and all(_path(p) for p in paths)
          and len(set(paths)) == len(paths))
    # Freeze and detach grant before calling any authorization adapter.
    grant_raw = _canon(g)
    g = json.loads(grant_raw)
    for op in g["operations"]:
        for path in g["paths"]:
            req = {k: g[k] for k in ("owner", "actor", "project", "task", "revision")}
            req.update(operation=op, path=path)
            _need(fence.authorize(json.loads(grant_raw), req, now) is True)
    _need(type(c.patch) is bytes and 0 < len(c.patch) <= 262144)
    patch = c.patch.decode("utf-8", "strict")
    _need(all(ch in "\t\r\n" or (ord(ch) >= 32 and ord(ch) != 127) for ch in patch))
    patch_sha = _sha(c.patch)
    _need(type(c.files) is tuple and 1 <= len(c.files) <= 256)
    files = []
    for f in c.files:
        _need(type(f) is FileChange and _path(f.path) and f.path in g["paths"]
              and (f.before is None or _pin(f.before)) and (f.after is None or _pin(f.after))
              and f.before != f.after)
        files.append(dict(path=f.path, before=f.before, after=f.after))
    files.sort(key=lambda f: f["path"])
    _need(len({f["path"] for f in files}) == len(files))
    files_sha = _sha(_canon(files))
    _need(type(c.checks) is tuple and 1 <= len(c.checks) <= 128)
    checks = []
    for k in c.checks:
        _need(type(k) is Check and _token(k.name) and _pin(k.suite_sha256) and _pin(k.report_sha256)
              and _pin(k.revision) and k.revision == c.revision
              and _pin(k.patch_sha256) and k.patch_sha256 == patch_sha
              and _pin(k.files_sha256) and k.files_sha256 == files_sha
              and type(k.expected) is int and 0 < k.expected < 2**53
              and type(k.passed) is int and k.passed == k.expected)
        checks.append(dict(name=k.name, suite_sha256=k.suite_sha256, report_sha256=k.report_sha256,
                           expected=k.expected, passed=k.passed, revision=k.revision,
                           patch_sha256=k.patch_sha256, files_sha256=k.files_sha256))
    checks.sort(key=lambda k: k["name"])
    _need(len({k["name"] for k in checks}) == len(checks))
    doc = _canon(dict(schema="private-owner-review/0.8.0-v1", grant=g, instance=c.instance,
                      service=c.service, patch=patch, patch_sha256=patch_sha, files=files,
                      files_sha256=files_sha, checks=checks))
    return Review(task, _sha(doc), doc), g


class ApprovalCenter:
    """Single-host local durable ledger. Task IDs are unique for its entire life.

    Initialization and revoke are bootstrap/admin-only APIs. The owner endpoint
    gets only preview/decide behind its authenticated route. Register and consume
    are private broker operations. Never expose DB path, adapters or enable flag
    through a client parameter. Use a protected dedicated directory, not a project.
    """

    def __init__(self, path: Path, *, source: Source, verifier: Verifier, clock: Clock,
                 enabled: bool = False):
        self._path, self._source, self._verifier = Path(path), source, verifier
        self._clock, self._enabled = clock, enabled is True

    def _active(self):
        _need(self._enabled and self._source is not None and self._verifier is not None
              and self._clock is not None and self._path.is_absolute())

    def _now(self):
        n = self._clock.utc()
        _need(_utc(n))
        return n

    def _db(self):
        # mode=rw is critical: loss of the authority DB must never reset replay state.
        db = sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True, timeout=1.0,
                             isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            _need(db.execute("PRAGMA synchronous").fetchone() == (2,))
            return db
        except BaseException:
            db.close()
            raise

    def provision(self):
        """One-time owner bootstrap, only for a new, empty private authority.
        Never call at process startup or to repair a missing/corrupt journal."""
        try:
            self._active()
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with closing(self._db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE decisions (task TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL,"
                           " created INTEGER NOT NULL, changed INTEGER NOT NULL, state TEXT NOT NULL,"
                           " event TEXT UNIQUE)")
                db.execute("CREATE TABLE revoked (task TEXT PRIMARY KEY NOT NULL)")
                db.execute("CREATE TABLE format (tag TEXT PRIMARY KEY NOT NULL)")
                db.execute("INSERT INTO format VALUES ('approval-0.8.0-v1')")
        except Exception:
            raise Denied("approval unavailable or denied") from None

    @contextmanager
    def _tx(self):
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _need(db.execute("SELECT tag FROM format").fetchall() == [("approval-0.8.0-v1",)])
            yield db

    @contextmanager
    def _held(self, task):
        completed = False
        with self._source.hold(task) as fence:
            yield fence
            completed = True
        _need(completed)  # A buggy context manager must never suppress failure.

    def _step(self, mode, task, digest=None, choice=None, proof=None, service=None):
        try:
            self._active()
            _need(_token(task) and (mode == "register" or mode == "preview" or _pin(digest)))
            if mode == "decide":
                _need(type(choice) is str and choice in ("approve", "deny")
                      and type(proof) is bytes and 0 < len(proof) <= 16384)
            if mode == "preview":
                _need(type(proof) is bytes and 0 < len(proof) <= 16384)
            if mode == "consume":
                _need(_token(service))
            with self._held(task) as fence, self._tx() as db:
                _need(db.execute("SELECT 1 FROM revoked WHERE task=?", (task,)).fetchone() is None)
                now = self._now()
                review, grant = _review(fence, task, now)
                row = db.execute("SELECT digest,created,changed,state FROM decisions WHERE task=?",
                                 (task,)).fetchone()
                if mode == "register":
                    _need(row is None)
                    result = review
                else:
                    _need(row is not None and row[0] == review.digest and row[1] <= row[2] <= now)
                    _need(row[3] == ("APPROVED" if mode == "consume" else "PENDING"))
                    if mode != "preview":
                        _need(review.digest == digest)
                    result = review if mode == "preview" else None
                if mode == "decide":
                    e = self._verifier.verify(proof, task, digest, choice)
                    _need(type(e) is OwnerEvent and _token(e.subject)
                          and e.subject == grant["owner"] and e.subject != grant["actor"]
                          and type(e.principal) is str and e.principal == "human-owner" and e.explicit is True
                          and _token(e.task) and e.task == task and _pin(e.digest) and e.digest == digest
                          and type(e.choice) is str and e.choice == choice and _token(e.event_id)
                          and _utc(e.issued) and _utc(e.expires))
                if mode == "preview":
                    view = self._verifier.verify_view(proof, task)
                    _need(type(view) is OwnerView and _token(view.subject) and view.subject == grant["owner"]
                          and type(view.principal) is str and view.principal == "human-owner"
                          and _token(view.task) and view.task == task and _utc(view.issued) and _utc(view.expires))
                if mode == "consume":
                    _need(service == json.loads(review.document)["service"])
                    result = Consumption(task, digest, service)
                # Re-read trusted clock after all adapter calls, including interactive verification.
                at = self._now()
                _need(now <= at < grant["expires"])
                if mode == "register":
                    db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,NULL)",
                               (task, review.digest, at, at, "PENDING"))
                elif mode == "decide":
                    _need(row[1] <= e.issued <= at < e.expires)
                    state = "APPROVED" if choice == "approve" else "DENIED"
                    _need(db.execute("UPDATE decisions SET state=?,event=?,changed=? "
                                     "WHERE task=? AND digest=? AND state='PENDING'",
                                     (state, _sha(e.event_id.encode("ascii")), at, task, digest)).rowcount == 1)
                elif mode == "consume":
                    _need(db.execute("UPDATE decisions SET state='CONSUMED',changed=? "
                                     "WHERE task=? AND digest=? AND state='APPROVED'",
                                     (at, task, digest)).rowcount == 1)
                else:
                    _need(mode == "preview" and view.issued <= at < view.expires)
            return result
        except Exception:
            raise Denied("approval unavailable or denied") from None

    def register(self, task: str) -> Review:
        return self._step("register", task)

    def preview(self, task: str, proof: bytes) -> Review:
        return self._step("preview", task, proof=proof)

    def decide(self, task: str, digest: str, choice: str, proof: bytes) -> None:
        self._step("decide", task, digest, choice, proof)

    def consume(self, task: str, digest: str, service: str) -> Consumption:
        return self._step("consume", task, digest, service=service)

    def revoke(self, task: str) -> None:
        """Trusted STOP route only. Permanent even before registration; never executes anything."""
        try:
            self._active()
            _need(_token(task))
            with self._tx() as db:
                db.execute("INSERT OR IGNORE INTO revoked VALUES (?)", (task,))
        except Exception:
            raise Denied("approval unavailable or denied") from None
