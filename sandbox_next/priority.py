"""Isolated private 0.8.0 scheduler. This module never executes or sends a job."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from enum import IntEnum
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time
from typing import Callable, Protocol


class QueueError(ValueError):
    pass


class Priority(IntEnum):
    DIRECT = 0
    TOOL_CONTINUATION = 1
    INTERACTIVE = 2
    RADAR = 3
    MEMORY = 4
    ANALYTICS = 5


# Service opportunities per round: 16, 8, 4, 2, 1, 1. Empty slots are skipped.
_CYCLE = tuple((n & -n).bit_length() - 1 for n in range(1, 33))
_IDENT = ("owner", "actor", "project", "task", "revision")
_APP = 0x44515138


def _need(condition):
    if not condition:
        raise QueueError("invalid or unauthorized queue operation")


def _word(s):
    _need(type(s) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", s))
    return s


def _path(s):
    _need(type(s) is str and 0 < len(s) <= 240)
    parts = s.split("/")
    _need(len(parts) <= 16 and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}", p)
                                   and ".." not in p and not p.endswith(".") for p in parts))
    return s


def _utc(n):
    _need(type(n) is int and 0 <= n <= 253402300799)
    return n


def _sha(s):
    _need(type(s) is str and re.fullmatch("[0-9a-f]{64}", s))
    return s


def _hash(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fields(obj, names):
    _need(type(obj) is dict and set(obj) == set(names) and all(type(k) is str for k in obj))


def _scope(seq, parse):
    _need(type(seq) is list and 0 < len(seq) <= 256)
    out = [parse(x) for x in seq]
    _need(len(set(out)) == len(out))
    return out


@dataclass(frozen=True, slots=True)
class Ticket:
    # Only non-secret opaque digests, routing class and expiry are persisted.
    key: str
    binding: str
    priority: Priority
    expires: int


def describe(request, grant, *, body_sha256: str, priority: Priority) -> Ticket:
    """Create pins, not approval. body_sha256 is computed by trusted ingress."""
    _need(type(priority) is Priority)
    _sha(body_sha256)
    _fields(request, (*_IDENT, "operation", "path"))
    _fields(grant, (*_IDENT, "expires", "operations", "paths"))
    r = {k: _word(request[k]) for k in _IDENT[:4]}
    rev = request["revision"]
    if type(rev) is int:
        _need(0 <= rev <= 2**63 - 1)
    else:
        _word(rev)
    r.update(revision=rev, operation=_word(request["operation"]), path=_path(request["path"]))
    _need(all(type(grant[k]) is type(r[k]) and grant[k] == r[k] for k in _IDENT))
    g = {k: r[k] for k in _IDENT}
    g.update(expires=_utc(grant["expires"]), operations=_scope(grant["operations"], _word),
             paths=_scope(grant["paths"], _path))
    _need(r["operation"] in g["operations"] and r["path"] in g["paths"])
    # The same logical task cannot be re-admitted by changing its actor, revision,
    # grant, payload or priority. A secondary project needs its own verified grant.
    key = _hash(["priority080.task.v1", r["owner"], r["project"], r["task"]])
    pin = _hash(["priority080.binding.v1", r, g, body_sha256, priority.value])
    return Ticket(key, pin, priority, g["expires"])


@dataclass(frozen=True, slots=True)
class Claim:
    ticket: Ticket
    attempt: str


@dataclass(frozen=True, slots=True)
class Terminal:
    claim: Claim
    outcome: str
    evidence_sha256: str


class Authority(Protocol):
    def allowed(self, ticket: Ticket, now: int, /) -> bool:
        """Trusted local exact-pins check of ingress grant, route and current stop fences."""
        ...

    def terminal(self, claim: Claim, /) -> Terminal | None:
        """Read-only trusted ledger lookup. Only known irreversible terminal outcomes.
        Verify identity, binding AND attempt, and that no late send can still occur.
        None for missing, uncertain or incomplete evidence. No I/O with a provider.
        """
        ...


def _dbpath(directory, enabled):
    _need(enabled is True and os.name == "posix")
    p = Path(directory)
    _need(p.is_absolute() and p.resolve(strict=True) == p)
    st = p.stat()
    _need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    return p / "provider-priority-080.sqlite3"


class Queue:
    """One local Provider lane. Offline, disabled by default; no global instances."""

    @classmethod
    def provision(cls, directory, *, enabled=False):
        """One-time operator setup. Never call to repair a missing/corrupt store."""
        p = _dbpath(directory, enabled)
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        db = sqlite3.connect(p.as_uri() + "?mode=rw", uri=True, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(f"""
                BEGIN IMMEDIATE;
                PRAGMA application_id={_APP};
                PRAGMA user_version=1;
                CREATE TABLE meta (id INTEGER PRIMARY KEY CHECK(id=1),
                    cursor INTEGER NOT NULL CHECK(cursor BETWEEN 0 AND 31),
                    highwater INTEGER NOT NULL CHECK(highwater>=0));
                INSERT INTO meta VALUES (1,0,0);
                CREATE TABLE jobs (seq INTEGER PRIMARY KEY AUTOINCREMENT, k TEXT NOT NULL UNIQUE,
                    pin TEXT NOT NULL, p INTEGER NOT NULL CHECK(p BETWEEN 0 AND 5),
                    expires INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN
                    ('queued','issued','unknown','complete','failed','cancelled','denied')),
                    attempt TEXT, proof TEXT);
                CREATE INDEX fifo ON jobs(state,p,seq);
                CREATE UNIQUE INDEX one_lane ON jobs((1)) WHERE state IN ('issued','unknown');
                COMMIT;""")
        finally:
            db.close()
        fd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def __init__(self, directory, *, authority: Authority, enabled=False,
                 clock: Callable[[], int] | None = None):
        p = _dbpath(directory, enabled)
        st = p.lstat()
        _need(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
              and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600)
        _need(callable(getattr(authority, "allowed", None)) and callable(getattr(authority, "terminal", None)))
        self.auth = authority
        self.clock = clock if clock is not None else lambda: int(time.time())
        self.db = sqlite3.connect(p.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA synchronous=FULL")
            _need(self.db.execute("PRAGMA journal_mode").fetchone() == ("delete",))
            _need(self.db.execute("PRAGMA application_id").fetchone() == (_APP,))
            _need(self.db.execute("PRAGMA user_version").fetchone() == (1,))
            _need(self.db.execute("SELECT COUNT(*) FROM meta WHERE id=1").fetchone() == (1,))
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def _tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _now(self):
        now = _utc(self.clock())
        (previous,) = self.db.execute("SELECT highwater FROM meta WHERE id=1").fetchone()
        _need(now >= previous)
        self.db.execute("UPDATE meta SET highwater=? WHERE id=1", (now,))
        return now

    def _allowed(self, t, now):
        if now >= t.expires:
            return False
        # An adapter error/ambiguous type rolls the transaction back, not a grant.
        try:
            result = self.auth.allowed(t, now)
        except Exception:
            raise QueueError("admission evidence unavailable") from None
        _need(type(result) is bool)
        return result

    def enqueue(self, request, grant, *, body_sha256, priority):
        t = describe(request, grant, body_sha256=body_sha256, priority=priority)
        with self._tx():
            _need(self._allowed(t, self._now()))
            row = self.db.execute("SELECT pin FROM jobs WHERE k=?", (t.key,)).fetchone()
            if row:
                _need(row == (t.binding,))
            else:
                self.db.execute("INSERT INTO jobs(k,pin,p,expires,state) VALUES(?,?,?,?,'queued')",
                                (t.key, t.binding, t.priority.value, t.expires))
        return t

    def state(self, key: str) -> str | None:
        row = self.db.execute("SELECT state FROM jobs WHERE k=?", (_sha(key),)).fetchone()
        return row[0] if row else None

    def cancel(self, key: str) -> bool:
        """Owner-side queued cancellation only. Tombstone survives restart."""
        with self._tx():
            return self.db.execute("UPDATE jobs SET state='cancelled' WHERE k=? AND state='queued'",
                                   (_sha(key),)).rowcount == 1

    def claim(self) -> Claim | None:
        """Commit a single non-recoverable right to submit; no network effects here.
        None means no dispatch: empty, lane busy/quarantined, or sweep budget reached.
        Never call a transport just because a stored item exists.
        """
        with self._tx():
            if self.db.execute("SELECT 1 FROM jobs WHERE state IN ('issued','unknown')").fetchone():
                return None
            now = self._now()
            (cursor,) = self.db.execute("SELECT cursor FROM meta WHERE id=1").fetchone()
            skipped = 0
            for offset in range(len(_CYCLE)):
                index = (cursor + offset) % len(_CYCLE)
                p = _CYCLE[index]
                while skipped < 128:
                    row = self.db.execute("SELECT k,pin,expires FROM jobs WHERE state='queued' "
                                          "AND p=? ORDER BY seq LIMIT 1", (p,)).fetchone()
                    if not row:
                        break
                    t = Ticket(_sha(row[0]), _sha(row[1]), Priority(p), _utc(row[2]))
                    if not self._allowed(t, now):
                        self.db.execute("UPDATE jobs SET state='denied' WHERE k=?", (t.key,))
                        skipped += 1
                        continue
                    a = secrets.token_hex(16)
                    self.db.execute("UPDATE jobs SET state='issued',attempt=? WHERE k=?", (a, t.key))
                    self.db.execute("UPDATE meta SET cursor=? WHERE id=1", ((index+1) % len(_CYCLE),))
                    return Claim(t, a)
                if skipped == 128:
                    return None
            return None

    def _active(self):
        r = self.db.execute("SELECT k,pin,p,expires,attempt FROM jobs "
                            "WHERE state IN ('issued','unknown')").fetchone()
        if not r:
            return None
        _need(type(r[4]) is str and re.fullmatch("[0-9a-f]{32}", r[4]))
        return Claim(Ticket(_sha(r[0]), _sha(r[1]), Priority(r[2]), _utc(r[3])), r[4])

    def mark_unknown(self, claim: Claim):
        """On ambiguous handoff quarantine. Absence of this call is equally safe."""
        with self._tx():
            _need(type(claim) is Claim and self._active() == claim)
            self.db.execute("UPDATE jobs SET state='unknown' WHERE k=?", (claim.ticket.key,))

    def reconcile(self) -> bool:
        """Does not return a claim or requeue work. Only a pinned terminal ledger
        receipt can free the lane, including after a crash before actual dispatch.
        """
        with self._tx():
            active = self._active()
            if active is None:
                return False
            try:
                r = self.auth.terminal(active)
            except Exception:
                raise QueueError("terminal evidence unavailable") from None
            if r is None:
                return False
            _need(type(r) is Terminal and type(r.claim) is Claim and r.claim == active)
            _need(type(r.outcome) is str and r.outcome in ("complete", "failed"))
            self.db.execute("UPDATE jobs SET state=?,proof=? WHERE k=?",
                            (r.outcome, _sha(r.evidence_sha256), active.ticket.key))
            return True
