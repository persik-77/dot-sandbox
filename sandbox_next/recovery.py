"""Disabled-by-default, local 0.8.0 workflow journal. Never executes a stage."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Protocol


class Refused(ValueError):
    """No permission or insufficiently bound evidence; never infer success."""


def need(ok):
    if not ok:
        raise Refused("Unverified workflow checkpoint")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def name(value):
    need(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value))
    return value


def digest(value):
    need(type(value) is str and re.fullmatch("[0-9a-f]{64}", value))
    return value


def path(value):
    need(type(value) is str and 0 < len(value) <= 512)
    for part in value.split("/"):
        name(part)
    return value


def moment(value):
    need(type(value) is int and 0 <= value <= 253402300799)
    return value


@dataclass(frozen=True)
class Stage:
    label: str
    operation: str
    path: str
    input_sha256: str


@dataclass(frozen=True)
class Ticket:
    workflow: str
    plan: str
    index: int
    prior: str
    nonce: str
    started: int


@dataclass(frozen=True)
class Evidence:
    ticket: Ticket
    output_sha256: str
    finished: int


@dataclass(frozen=True)
class View:
    state: str
    completed: tuple[str, ...]
    next_label: str | None


class Owner(Protocol):
    def authorized(self, grant_sha256: str, plan_sha256: str, now: int) -> bool:
        """Verify live exact owner approval, controls, revision and non-revocation."""

    def revoked(self, grant_sha256: str, plan_sha256: str, now: int) -> bool:
        """Verify an authentic durable owner revocation, not a transient denial."""

    def evidence(self, ticket: Ticket) -> Evidence | None:
        """Read independently verified durable evidence; never perform the operation."""


@dataclass(frozen=True)
class _Plan:
    key: str
    grant: str
    plan: str
    expires: int
    stages: tuple[Stage, ...]


def _plan(grant, stages):
    keys = ("owner", "actor", "project", "task", "revision")
    need(type(grant) is dict and set(grant) == set(keys) | {"expires", "operations", "paths"})
    for field in keys:
        name(grant[field])
    expires = moment(grant["expires"])
    for field, check in (("operations", name), ("paths", path)):
        values = grant[field]
        need(type(values) is list and 1 <= len(values) <= 256)
        need(len(set(check(v) for v in values)) == len(values))
    need(type(stages) is tuple and 1 <= len(stages) <= 256)
    rows = []
    for s in stages:
        need(type(s) is Stage)
        rows.append([name(s.label), name(s.operation), path(s.path), digest(s.input_sha256)])
        need(s.operation in grant["operations"] and s.path in grant["paths"])
    need(len({r[0] for r in rows}) == len(rows))
    g = sha(canonical(grant))
    k = sha(canonical([grant["owner"], grant["project"], grant["task"]]))
    return _Plan(k, g, sha(canonical(["recovery-0.8.0/1", k, g, rows])), expires, stages)


_VERSION = "disposable.recovery/0.8.0/1"
_SCHEMA = (
    "CREATE TABLE rec_meta(version TEXT PRIMARY KEY NOT NULL)",
    "CREATE TABLE rec_tasks(k TEXT PRIMARY KEY NOT NULL, plan TEXT NOT NULL, high INTEGER NOT NULL)",
    "CREATE TABLE rec_stops(k TEXT PRIMARY KEY NOT NULL, plan TEXT NOT NULL, stopped INTEGER NOT NULL)",
    "CREATE TABLE rec_steps(k TEXT NOT NULL REFERENCES rec_tasks(k), i INTEGER NOT NULL,"
    " prior TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, started INTEGER NOT NULL,"
    " output TEXT, finished INTEGER, PRIMARY KEY(k,i),"
    " CHECK ((output IS NULL) = (finished IS NULL)))",
)


def _connection(db, enabled):
    need(enabled is True and type(db) is sqlite3.Connection and
         db.isolation_level is None and not db.in_transaction and db.row_factory is None)
    entries = db.execute("PRAGMA database_list").fetchall()
    need(len(entries) == 1 and entries[0][1] == "main" and bool(entries[0][2]))
    need(db.execute("PRAGMA main.synchronous").fetchone()[0] in (2, 3))
    need(db.execute("PRAGMA main.journal_mode").fetchone()[0] in ("delete", "wal"))
    need(db.execute("PRAGMA foreign_keys").fetchone()[0] == 1)


@contextmanager
def _write(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def initialize(db, *, enabled=False):
    """Owner provisioning only, explicitly empty dedicated private disk database."""
    _connection(db, enabled)
    with _write(db):
        need(not db.execute("SELECT 1 FROM main.sqlite_master LIMIT 1").fetchone())
        for sql in _SCHEMA:
            db.execute(sql)
        db.execute("INSERT INTO rec_meta VALUES (?)", (_VERSION,))


class Journal:
    def __init__(self, db: sqlite3.Connection, owner: Owner, clock: Callable[[], int],
                 *, enabled=False):
        _connection(db, enabled)
        need(callable(clock) and callable(getattr(owner, "authorized", None)) and
             callable(getattr(owner, "evidence", None)) and callable(getattr(owner, "revoked", None)))
        self.db, self.owner, self.clock = db, owner, clock

    @contextmanager
    def _checked(self, p, *, register=False):
        _connection(self.db, True)
        with _write(self.db):
            need(self.db.execute("SELECT version FROM main.rec_meta").fetchall() == [(_VERSION,)])
            now = moment(self.clock())
            need(not self.db.execute("SELECT 1 FROM main.rec_stops WHERE k=?", (p.key,)).fetchone())
            need(now < p.expires and self.owner.authorized(p.grant, p.plan, now) is True and
                 self.owner.revoked(p.grant, p.plan, now) is False)
            row = self.db.execute("SELECT plan,high FROM main.rec_tasks WHERE k=?",
                                  (p.key,)).fetchone()
            if row is None:
                need(register)
                self.db.execute("INSERT INTO main.rec_tasks VALUES (?,?,?)", (p.key,p.plan,now))
            else:
                need(row[0] == p.plan and moment(row[1]) <= now)
                self.db.execute("UPDATE main.rec_tasks SET high=? WHERE k=?", (now,p.key))
            yield now

    def _receipt(self, ticket, output, finished, now):
        evidence = self.owner.evidence(ticket)
        need(type(evidence) is Evidence and type(evidence.ticket) is Ticket)
        t = evidence.ticket
        need(type(t.index) is int and type(t.started) is int and
             t == ticket and digest(evidence.output_sha256) == output)
        end = moment(evidence.finished)
        need(ticket.started <= end <= now and (finished is None or end == finished))
        return end

    def _history(self, p, now):
        rows = self.db.execute("SELECT i,prior,nonce,started,output,finished FROM main.rec_steps"
                               " WHERE k=? ORDER BY i LIMIT 257", (p.key,)).fetchall()
        need(len(rows) <= len(p.stages))
        chain, outputs, pending, last = p.plan, [], None, 0
        for i, row in enumerate(rows):
            stored_i, prior, nonce, start, output, end = row
            need(pending is None and type(stored_i) is int and stored_i == i and prior == chain)
            need(last <= moment(start) <= now)
            ticket = Ticket(p.key,p.plan,i,prior,digest(nonce),start)
            if output is None:
                need(end is None)
                pending = ticket
                continue
            end = moment(end)
            self._receipt(ticket, digest(output), end, now)
            chain = sha(canonical([chain,i,nonce,start,output,end]))
            outputs.append(output)
            last = end
        return tuple(outputs), chain, pending

    def record_revocation(self, grant: dict, stages: tuple[Stage, ...]) -> None:
        """Owner control-plane call. The sticky stop has no reset in this API."""
        p = _plan(grant, stages)
        _connection(self.db, True)
        with _write(self.db):
            need(self.db.execute("SELECT version FROM main.rec_meta").fetchall() == [(_VERSION,)])
            now = moment(self.clock())
            need(self.owner.revoked(p.grant, p.plan, now) is True)
            row = self.db.execute("SELECT plan,high FROM main.rec_tasks WHERE k=?",
                                  (p.key,)).fetchone()
            need(row is None or (row[0] == p.plan and moment(row[1]) <= now))
            self.db.execute("INSERT INTO main.rec_stops VALUES (?,?,?) ON CONFLICT(k) DO NOTHING",
                            (p.key,p.plan,now))

    def register(self, grant: dict, stages: tuple[Stage, ...]):
        p = _plan(grant, stages)
        with self._checked(p, register=True) as now:
            self._history(p, now)
        return p.plan

    def inspect(self, grant: dict, stages: tuple[Stage, ...]) -> View:
        p = _plan(grant, stages)
        with self._checked(p) as now:
            outputs, _, pending = self._history(p, now)
            if pending is not None:
                return View("quarantined", outputs, None)
            if len(outputs) == len(stages):
                return View("complete", outputs, None)
            return View("ready", outputs, stages[len(outputs)].label)

    def reserve(self, grant: dict, stages: tuple[Stage, ...], *, expected_label: str) -> Ticket:
        """Return one new durable reservation only after commit. Never reissue it."""
        p = _plan(grant, stages)
        with self._checked(p) as now:
            outputs, chain, pending = self._history(p, now)
            i = len(outputs)
            need(pending is None and i < len(stages) and name(expected_label) == stages[i].label)
            ticket = Ticket(p.key,p.plan,i,chain,secrets.token_hex(32),now)
            self.db.execute("INSERT INTO main.rec_steps VALUES (?,?,?,?,?,NULL,NULL)",
                            (p.key,i,chain,ticket.nonce,now))
        return ticket

    def reconcile(self, grant: dict, stages: tuple[Stage, ...], *, expected_label: str,
                  result_bytes: bytes) -> str:
        """Read receipt for pending reservation; a read, not a resubmission."""
        p = _plan(grant, stages)
        need(type(result_bytes) is bytes and len(result_bytes) <= 8 * 1024 * 1024)
        output = sha(result_bytes)
        with self._checked(p) as now:
            _, _, ticket = self._history(p, now)
            need(ticket is not None and stages[ticket.index].label == name(expected_label))
            end = self._receipt(ticket, output, None, now)
            n = self.db.execute("UPDATE main.rec_steps SET output=?,finished=? WHERE k=? AND"
                                " i=? AND nonce=? AND output IS NULL",
                                (output,end,p.key,ticket.index,ticket.nonce)).rowcount
            need(n == 1)
        return output
