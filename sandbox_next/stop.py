"""Owner-only, offline candidate. All workload effects are sealed adapter calls.
The private ledger is never the worker's filesystem or a source of approvals.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time
from typing import Protocol


class Denied(RuntimeError):
    """Fixed diagnostic only: never copy adapter data, paths or exceptions here."""


def need(test, message):
    if not test:
        raise Denied(message)


def token(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) is not None


def pin(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def positive(value):
    return type(value) is int and 0 < value < 2**63


def relative(value):
    return (type(value) is str and len(value) <= 1024 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", p) for p in value.split("/")))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Request:
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    operation: str
    path: str

    def identity(self):
        return (self.owner, self.actor, self.project, self.task, self.revision)


@dataclass(frozen=True)
class Child:
    # Non-reusable owner-issued identity bound to a staged worker, never a PID.
    run: str
    handle: str
    tree: str


@dataclass(frozen=True)
class Baseline:
    # Host-issued physical identities, not names supplied by a project.
    copy: str
    original: str
    mount_table_sha256: str
    audit_sink: str
    # CPU millis, resident bytes, disk bytes, pids, wall millis, output bytes.
    ceilings: tuple[int, ...]


@dataclass(frozen=True)
class Evidence:
    nonce: str
    run: str
    handle: str
    tree: str
    observed_utc: int
    # Owner collector resolves actual mounts/identities/permissions and hashes
    # the complete normalized mount table, including descendants.
    copy: str
    original: str
    mount_table_sha256: str
    writable_originals: tuple[str, ...]
    forbidden_mounts: tuple[str, ...]
    # Kernel-effective network posture, not a requested configuration.
    ingress_default: str
    egress_default: str
    effective_allow_rules: tuple[str, ...]
    available_interfaces: tuple[str, ...]
    resolvers: tuple[str, ...]
    # All descendants must be accounted for under the same enforcement root.
    escaped_children: tuple[str, ...]
    effective_limits: tuple[int, ...]
    usage: tuple[int, ...]
    audit_sink: str
    audit_ack: str
    stop_handle: str
    stop_tree: str
    stop_backend: str


class Authority(Protocol):
    def grant(self, request: Request) -> dict: ...
    def baseline(self, request: Request, child: Child) -> Baseline: ...
    def may_revoke(self, owner: str, operator: object, scope: str, project: str,
                   task: str, actor: str) -> bool: ...


class Probe(Protocol):
    def measure(self, request: Request, child: Child, nonce: str) -> Evidence: ...


@dataclass(frozen=True)
class Termination:
    run: str
    handle: str
    tree: str
    nonce: str
    outcome: str


class Effects(Protocol):
    # Return True only upon independently confirmed completion. No queues,
    # fire-and-forget delegates or reentry into this controller.
    def start_isolated(self, request: Request, child: Child) -> bool: ...
    def export_verified(self, request: Request, child: Child) -> bool: ...
    def terminate_tree(self, child: Child, nonce: str) -> Termination: ...


def doctor(req, child, policy, probe, now, clock):
    nonce = secrets.token_hex(24)
    try:
        e = probe.measure(req, child, nonce)
        end = clock()
    except Exception:
        raise Denied("restore the independent owner-side evidence collector") from None
    need(type(policy) is Baseline and type(e) is Evidence, "supply typed policy and live evidence")
    need(type(end) is int and now <= end <= now + 5 and type(e.observed_utc) is int and
         now <= e.observed_utc <= end and (e.nonce, e.run, e.handle, e.tree) ==
         (nonce, child.run, child.handle, child.tree), "refresh stale or mismatched run evidence")
    need(token(policy.original) and token(policy.copy) and policy.original != policy.copy and
         pin(policy.mount_table_sha256) and (policy.copy, policy.original, policy.mount_table_sha256) ==
         (e.copy, e.original, e.mount_table_sha256) and e.writable_originals == () and
         e.forbidden_mounts == (), "restore the approved disposable mount table")
    need((e.ingress_default, e.egress_default) == ("deny", "deny") and
         (e.effective_allow_rules, e.available_interfaces, e.resolvers) == ((), (), ()),
         "isolate network including local traffic, DNS and metadata")
    need(e.escaped_children == () and type(policy.ceilings) is tuple and len(policy.ceilings) == 6 and
         all(positive(x) for x in policy.ceilings) and type(e.effective_limits) is tuple and
         len(e.effective_limits) == 6 and type(e.usage) is tuple and len(e.usage) == 6 and
         all(positive(cap) and cap <= maximum and type(used) is int and 0 <= used < cap
             for used, cap, maximum in zip(e.usage, e.effective_limits, policy.ceilings)),
         "restore whole-tree CPU, memory, disk, PID, wall and output budgets")
    need(token(policy.audit_sink) and e.audit_sink == policy.audit_sink and
         e.audit_ack == digest([nonce, *req.identity(), req.operation, req.path,
                                child.run, child.handle, child.tree, policy.audit_sink]),
         "restore verified live acknowledgement from the owner audit sink")
    need((e.stop_handle, e.stop_tree, e.stop_backend) ==
         (child.handle, child.tree, "owner-tree-v1"), "restore owner-controlled whole-tree stop")
    return end


def check_request(req, child, owner):
    need(type(req) is Request and all(token(x) for x in req.identity()) and
         req.owner == owner and req.operation in ("start", "export") and relative(req.path),
         "supply a canonical owner request")
    need(type(child) is Child and all(token(x) for x in (child.run, child.handle, child.tree)),
         "supply an owner-bound staged child handle")


def authorize(authority, req, now):
    fields = ("owner", "actor", "project", "task", "revision")
    try:
        g = authority.grant(req)
        need(type(g) is dict and set(g) == set(fields) | {"expires", "operations", "paths"}
             and tuple(g[k] for k in fields) == req.identity()
             and positive(g["expires"]) and now < g["expires"]
             and type(g["operations"]) is list and all(token(x) for x in g["operations"])
             and len(set(g["operations"])) == len(g["operations"])
             and req.operation in g["operations"]
             and type(g["paths"]) is list and all(relative(p) for p in g["paths"])
             and len(set(g["paths"])) == len(g["paths"]) and req.path in g["paths"],
             "obtain a current exact owner grant")
        return digest(g), g["expires"]
    except Exception:
        raise Denied("obtain a current exact owner grant") from None


def private(path, directory=False):
    s = path.lstat()
    need((stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
         and s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == (0o700 if directory else 0o600),
         "restore private owner-controlled ledger storage")


def rootpath(directory):
    p = Path(directory)
    need(p.is_absolute() and p == p.resolve(strict=True), "use a real absolute private ledger directory")
    private(p, True)
    return p


class Controller:
    """One ledger per trusted owner; initialize ONCE outside project/worker control."""
    @staticmethod
    def initialize(directory, owner):
        root = rootpath(directory)
        need(token(owner), "invalid ledger owner")
        # A partial initialization stays closed; never auto-repair or recreate.
        for name in ("stop.lock", "stop.sqlite"):
            fd = os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
            os.close(fd)
        with closing(sqlite3.connect((root / "stop.sqlite").as_uri()+"?mode=rw", uri=True)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE meta(owner TEXT PRIMARY KEY, floor INTEGER NOT NULL)")
                db.execute("INSERT INTO meta VALUES (?,0)", (owner,))
                db.execute("CREATE TABLE bans(scope TEXT,k1 TEXT,k2 TEXT,PRIMARY KEY(scope,k1,k2))")
                db.execute("""CREATE TABLE runs(run TEXT PRIMARY KEY, handle TEXT UNIQUE NOT NULL,
                    tree TEXT UNIQUE NOT NULL, owner TEXT NOT NULL, actor TEXT NOT NULL,
                    project TEXT NOT NULL, task TEXT NOT NULL, revision TEXT NOT NULL, grant_hash TEXT NOT NULL,
                    control_hash TEXT NOT NULL, start_path TEXT NOT NULL,
                    phase TEXT NOT NULL, exported INTEGER NOT NULL, UNIQUE(project,task))""")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def __init__(self, directory, *, owner, authority: Authority, probe: Probe, effects: Effects,
                 clock=None):
        self.root = rootpath(directory)
        self.owner, self.authority, self.probe, self.effects = owner, authority, probe, effects
        self.clock = clock if clock is not None else lambda: int(time.time())
        need(token(owner), "invalid ledger owner")
        with self._locked():
            pass

    @contextmanager
    def _locked(self):
        rootpath(self.root)
        lock, ledger = self.root / "stop.lock", self.root / "stop.sqlite"
        private(lock)
        fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            private(ledger)
            with closing(sqlite3.connect(ledger.as_uri()+"?mode=rw", uri=True, timeout=1)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=FULL")
                row = db.execute("SELECT owner FROM meta").fetchall()
                need(len(row) == 1 and row[0]["owner"] == self.owner, "restore correct owner ledger")
                yield db
        finally:
            os.close(fd)

    def _now(self, db):
        try:
            now = self.clock()
        except Exception:
            raise Denied("restore trusted monotonic UTC source") from None
        need(type(now) is int and 0 < now < 2**63 and
             now >= db.execute("SELECT floor FROM meta").fetchone()[0],
             "restore trusted monotonic UTC source")
        with db:
            db.execute("UPDATE meta SET floor=?", (now,))
        return now

    @staticmethod
    def _allowed(db, req):
        ban = db.execute("""SELECT 1 FROM bans WHERE scope='global' OR
            (scope='actor' AND k1=?) OR (scope='task' AND k1=? AND k2=?) LIMIT 1""",
            (req.actor, req.project, req.task)).fetchone()
        need(not ban, "owner revocation is permanent in this ledger")
        pending = db.execute("""SELECT 1 FROM runs WHERE actor=? AND phase IN
            ('unknown_start','unknown_stop','unknown_export') LIMIT 1""", (req.actor,)).fetchone()
        need(not pending, "quarantined actor requires owner investigation; do not retry")

    def _inspect(self, db, req, child):
        self._allowed(db, req)
        now = self._now(db)
        grant, expiry = authorize(self.authority, req, now)
        try:
            policy = self.authority.baseline(req, child)
        except Exception:
            raise Denied("restore trusted policy baseline") from None
        end = doctor(req, child, policy, self.probe, now, self.clock)
        latest = self._now(db)
        need(end <= latest < expiry and authorize(self.authority, req, latest)[0] == grant,
             "refresh expired or changed grant")
        return grant, digest([policy.copy, policy.original, policy.mount_table_sha256,
                              policy.audit_sink, policy.ceilings])

    @staticmethod
    def _match(db, req, child):
        r = db.execute("SELECT * FROM runs WHERE run=?", (child.run,)).fetchone()
        need(r is not None and tuple(r[k] for k in ("owner","actor","project","task","revision")) ==
             req.identity() and (r["handle"],r["tree"]) == (child.handle,child.tree),
             "child binding differs from the ledger")
        return r

    def _stop(self, db, scope, project="", task="", actor=""):
        where, args, key = {"global": ("1", (), ("","")),
                            "actor": ("actor=?", (actor,), (actor,"")),
                            "task": ("project=? AND task=?", (project,task), (project,task))}[scope]
        # All matching actors are quarantined BEFORE the first adapter call.
        # Unknown-stop is deliberately excluded from the selection: never replay.
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO bans VALUES (?,?,?)", (scope,*key))
            rows = db.execute("SELECT * FROM runs WHERE "+where+
                              " AND phase IN ('active','unknown_export','unknown_start')", args).fetchall()
            for r in rows:
                db.execute("UPDATE runs SET phase='unknown_stop' WHERE run=?", (r["run"],))
        for r in rows:
            c = Child(r["run"],r["handle"],r["tree"])
            n = secrets.token_hex(24)
            try:
                reply = self.effects.terminate_tree(c, n)
                confirmed = (type(reply) is Termination and
                             (reply.run, reply.handle, reply.tree, reply.nonce, reply.outcome) ==
                             (c.run, c.handle, c.tree, n, "empty"))
            except Exception:
                confirmed = False
            if confirmed:
                with db:
                    db.execute("UPDATE runs SET phase='stopped' WHERE run=? AND phase='unknown_stop'", (c.run,))
        unresolved = db.execute("SELECT count(*) FROM runs WHERE "+where+
                                " AND phase='unknown_stop'", args).fetchone()[0]
        return "quarantined" if unresolved else "revoked"

    def revoke(self, scope, *, operator, project="", task="", actor=""):
        """Permanent within this ledger: task means all actors/revisions in that project."""
        need((scope == "global" and project == task == actor == "") or
             (scope == "actor" and token(actor) and project == task == "") or
             (scope == "task" and token(project) and token(task) and actor == ""),
             "invalid owner revocation scope")
        with self._locked() as db:
            try:
                verified = self.authority.may_revoke(self.owner, operator, scope, project, task, actor)
            except Exception:
                verified = False
            need(verified is True, "owner authorization required to revoke")
            return self._stop(db, scope, project, task, actor)

    def start(self, req: Request, child: Child):
        check_request(req, child, self.owner)
        need(req.operation == "start", "start operation required")
        with self._locked() as db:
            grant, controls = self._inspect(db, req, child)
            try:
                with db:
                    db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,'unknown_start',0)",
                               (child.run,child.handle,child.tree,*req.identity(),grant,controls,req.path))
            except sqlite3.IntegrityError:
                raise Denied("task, tree or child already reserved; do not replay") from None
            try:
                ok = self.effects.start_isolated(req, child) is True
            except Exception:
                ok = False
            if not ok:
                self._stop(db, "task", req.project, req.task)
                raise Denied("start not confirmed; task revoked")
            with db:
                db.execute("UPDATE runs SET phase='active' WHERE run=?", (child.run,))
            return "started"

    def _live(self, db, req, child):
        r = self._match(db, req, child)
        need(r["phase"] == "active", "task is not active; do not replay")
        try:
            need(req.operation != "start" or req.path == r["start_path"], "use the original task path")
            grant, controls = self._inspect(db, req, child)
            need(grant == r["grant_hash"] and controls == r["control_hash"],
                 "restore approved grant and pinned security baseline")
        except Denied as failure:
            self._stop(db, "task", req.project, req.task)
            raise Denied(str(failure) + "; task revoked") from None
        except Exception:
            self._stop(db, "task", req.project, req.task)
            raise Denied("task revoked; correct owner controls before a new task") from None
        return r

    def during(self, req: Request, child: Child):
        check_request(req, child, self.owner)
        need(req.operation == "start", "use original start request for continuing checks")
        with self._locked() as db:
            self._live(db, req, child)
            return "healthy"

    def export(self, req: Request, child: Child):
        check_request(req, child, self.owner)
        need(req.operation == "export", "export operation required")
        with self._locked() as db:
            r = self._live(db, req, child)
            need(not r["exported"], "export already consumed; do not replay")
            with db:
                db.execute("UPDATE runs SET phase='unknown_export',exported=1 WHERE run=?", (child.run,))
            try:
                ok = self.effects.export_verified(req, child) is True
            except Exception:
                ok = False
            if not ok:
                self._stop(db, "task", req.project, req.task)
                raise Denied("export not confirmed; task revoked, never retry")
            with db:
                db.execute("UPDATE runs SET phase='active' WHERE run=?", (child.run,))
            return "exported"
