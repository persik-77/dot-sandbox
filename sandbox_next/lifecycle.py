"""Private 0.7.5 lifecycle planner and disposable transaction harness. No host installer."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import ContextManager, Protocol


class Held(ValueError):
    """Fixed diagnostics; never include profile or package contents."""


class Uncertain(RuntimeError):
    """Read the durable receipt; do not retry an uncertain operation."""


def need(ok, message="invalid lifecycle input"):
    if not ok:
        raise Held(message)


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def ident(s):
    return type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", s)


def pin(s):
    return type(s) is str and re.fullmatch(r"[0-9a-f]{64}", s)


def utc(n):
    return type(n) is int and 0 <= n < 2**63


def portable(s):
    if type(s) is not str or len(s) > 200 or not s.startswith("managed/"):
        return False
    parts = s.split("/")
    return len(parts) <= 12 and all(
        re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", p) and not p.endswith(".")
        and p.split(".")[0] not in ("aux", "con", "nul", "prn")
        and not re.fullmatch(r"(com|lpt)[0-9]", p.split(".")[0])
        for p in parts)


_CONTROL = "lifecycle/manifest"
_ID = ("owner", "actor", "project", "task", "revision")


def _scope(g, r):
    need(type(g) is dict and g.keys() == set(_ID + ("expires", "operations", "paths")))
    need(type(r) is dict and r.keys() == set(_ID + ("operation", "path")))
    need(all(ident(g[k]) for k in _ID[:-1]) and pin(g["revision"]))
    need(all(type(r[k]) is str and r[k] == g[k] for k in _ID))
    paths = g["paths"]
    need(type(g["operations"]) is list and g["operations"] == ["write"] and utc(g["expires"]))
    need(type(paths) is list and 1 <= len(paths) <= 129 and all(
        p == _CONTROL or portable(p) for p in paths))
    need(paths == sorted(set(paths)) and _CONTROL in paths)
    need(r["path"] == _CONTROL and r["operation"] == "write")
    return canon(g), canon(r)


@dataclass(frozen=True)
class Bundle:
    version: str
    files: tuple[tuple[str, bytes], ...]


def _encode(bundle):
    if bundle is None:
        return None
    need(type(bundle) is Bundle and bundle.version in ("0.7.4", "0.7.5"))
    fs = bundle.files
    need(type(fs) is tuple and 1 <= len(fs) <= 128)
    need(all(type(t) is tuple and len(t) == 2 and portable(t[0]) and type(t[1]) is bytes for t in fs))
    names = [name for name, _ in fs]
    need(len(set(names)) == len(names) and not any(
        "/".join(name.split("/")[:n]) in names for name in names for n in range(1, name.count("/")+1)))
    need(sum(len(v) for _, v in fs) <= 2**20, "package too large")
    return canon({"version": bundle.version, "files": {p: v.hex() for p, v in fs}})


def _manifest(encoded):
    if encoded is None:
        return None
    obj = json.loads(encoded)
    return {"version": obj["version"], "files": {k: sha(bytes.fromhex(v)) for k,v in obj["files"].items()}}


class Authority(Protocol):
    def utc_now(self) -> int: ...
    def revoked(self, grant: bytes, request: bytes) -> bool: ...
    def fence(self, grant: bytes, request: bytes, manifest: bytes) -> ContextManager[bool]:
        """Hold exact live owner approval, grant, tested source/suite, revocation
        and disposable identity stable until commit. Never derive them from logs.
        A real authority must bind approval to one task and this exact manifest.
        """
        ...


@dataclass(frozen=True)
class Plan:
    manifest: bytes

    @property
    def digest(self):
        return sha(self.manifest)


class Disposable:
    """Owns its random private temp fixture. Never accepts an installation path."""

    def __init__(self, *, owner, project, settings, baseline=None):
        need(ident(owner) and ident(project))
        need(type(settings) is bytes and len(settings) <= 65536)
        initial = _encode(baseline)
        self._tmp = tempfile.TemporaryDirectory(prefix="lifecycle075-")
        self._db = Path(self._tmp.name) / "fixture.sqlite"
        self._alive = True
        try:
            with closing(self._connect()) as c, c:
                c.execute("CREATE TABLE state (id TEXT, owner TEXT, project TEXT, epoch INTEGER, "
                          "settings BLOB, current BLOB, previous BLOB, reversible INTEGER)")
                c.execute("CREATE TABLE stopped (task TEXT PRIMARY KEY)")
                c.execute("CREATE TABLE used (task TEXT PRIMARY KEY, digest TEXT NOT NULL, epoch INTEGER NOT NULL)")
                c.execute("INSERT INTO state VALUES(?,?,?,0,?,?,NULL,0)",
                          (secrets.token_hex(16), owner, project, settings, initial))
        except BaseException:
            self.close()
            raise

    def _connect(self):
        need(self._alive, "fixture closed")
        c = sqlite3.connect(self._db, isolation_level=None, timeout=1)
        c.execute("PRAGMA synchronous=FULL")
        return c

    def close(self):
        self._alive = False
        self._tmp.cleanup()

    @contextmanager
    def _transaction(self, write=False):
        with closing(self._connect()) as c:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield c
            finally:
                if c.in_transaction:
                    c.rollback()

    @staticmethod
    def _row(c):
        return c.execute("SELECT id,owner,project,epoch,settings,current,previous,reversible FROM state").fetchone()

    def view(self):
        """Inspection of the synthetic fixture; profile bytes remain opaque."""
        with self._transaction() as c:
            row = self._row(c)
            return {"epoch": row[3], "settings": row[4], "package": _manifest(row[5]),
                    "trusted": False, "elevated": False, "sandbox": "local"}

    @staticmethod
    def _build(c, grant, request, op, bundle, suite, now):
        g, r = json.loads(grant), json.loads(request)
        id_, owner, project, epoch, settings, cur, prev, reversible = Disposable._row(c)
        need(g["owner"] == owner and g["project"] == project and utc(now) and now < g["expires"],
             "scope or expiry mismatch")
        need(c.execute("SELECT 1 FROM stopped WHERE task=?", (g["task"],)).fetchone() is None,
             "task stopped")
        need(c.execute("SELECT 1 FROM used WHERE task=?", (g["task"],)).fetchone() is None,
             "task already consumed")
        need(type(suite) is bytes and 0 < len(suite) <= 2**20)
        need(type(op) is str and op in ("install", "update", "remove", "rollback"))
        if op in ("install","update"):
            target = _encode(bundle)
            need(target is not None and bundle.version == "0.7.5")
            need((op == "install") == (cur is None) and cur != target, "invalid transition")
        else:
            need(bundle is None)
            if op == "remove":
                need(cur is not None, "nothing installed")
                target = None
            else:
                need(reversible == 1, "no rollback snapshot")
                target = prev
        before, after = _manifest(cur), _manifest(target)
        a = before["files"] if before else {}
        b = after["files"] if after else {}
        # Require the entire before/after sets for the full snapshot replacement.
        need(set(a).union(b, {_CONTROL}) == set(g["paths"]), "exact file scope required")
        proposal = {"schema": "lifecycle075/1", "fixture": id_, "epoch": epoch, "operation": op,
                    "grant":sha(grant), "request":sha(request), "suite":sha(suite),
                    "before":before, "after":after, "settings_sha256":sha(settings),
                    "settings_policy":"preserve-opaque", "trusted":False,"elevated":False,"sandbox":"local"}
        return Plan(canon(proposal)), target

    def plan(self, grant, request, operation, *, bundle=None, suite, now):
        g, r = _scope(grant, request)
        with self._transaction() as c:
            return self._build(c, g, r, operation, bundle, suite, now)[0]

    def apply(self, grant, request, operation, *, bundle=None, suite, displayed, authority: Authority,
              fixture_fault=None):
        """Owner-reviewed disposable commit only. No fallback or implicit retry."""
        need(type(displayed) is Plan and type(displayed.manifest) is bytes)
        need(fixture_fault in (None, "after_stage", "after_receipt", "lost_reply"))
        g, r = _scope(grant, request)
        task = json.loads(g)["task"]
        commit_attempted = False
        try:
            with self._transaction(True) as c:
                now = authority.utc_now()
                current, target = self._build(c, g,r,operation,bundle,suite,now)
                need(current == displayed, "stale or foreign plan")
                with authority.fence(g,r,current.manifest) as allowed:
                    need(allowed is True, "owner fence refused")
                    then = authority.utc_now()
                    need(utc(then) and now <= then < json.loads(g)["expires"], "time or grant changed")
                    row = self._row(c)
                    next_epoch = row[3] + 1
                    old = row[5] if operation != "rollback" else None
                    c.execute("UPDATE state SET current=?,previous=?,reversible=?,epoch=?",
                              (target,old,int(operation != "rollback"),next_epoch))
                    if fixture_fault == "after_stage":
                        raise Held("interrupted staging")
                    c.execute("INSERT INTO used VALUES(?,?,?)",
                              (json.loads(g)["task"],current.digest,next_epoch))
                    post = self._row(c)
                    need(post[3:] == (next_epoch,row[4],target,old,int(operation != "rollback")),
                         "staged verification failed")
                    if fixture_fault == "after_receipt":
                        raise Held("interrupted receipt")
                    commit_attempted = True
                    c.commit()
                # A suppressing/untrusted context manager cannot manufacture success.
                need(commit_attempted and self.receipt(task,displayed.digest) == next_epoch,"receipt unavailable")
                if fixture_fault == "lost_reply":
                    raise Uncertain("inspect committed receipt")
                return next_epoch
        except Uncertain:
            raise
        except Held:
            if commit_attempted:
                raise Uncertain("inspect committed receipt") from None
            raise
        except Exception:
            pass
        raise Uncertain("effect uncertain; inspect fixture receipt")

    def record_stop(self, grant, request, *, authority: Authority):
        """Mirror an authenticated owner-side stop; no unstop or deletion API."""
        g, r = _scope(grant, request)
        with self._transaction(True) as c:
            row = self._row(c)
            scope = json.loads(g)
            need((scope["owner"],scope["project"]) == (row[1],row[2]), "foreign stop")
            try:
                verified = authority.revoked(g,r)
            except Exception:
                verified = None
            need(verified is True, "stop not attested")
            c.execute("INSERT OR IGNORE INTO stopped VALUES(?)",(scope["task"],))
            c.commit()

    def receipt(self, task, expected_digest):
        need(ident(task) and pin(expected_digest))
        with self._transaction() as c:
            result = c.execute("SELECT digest,epoch FROM used WHERE task=?", (task,)).fetchone()
            if result is None:
                return None
            need(result[0] == expected_digest, "receipt differs")
            return result[1]
