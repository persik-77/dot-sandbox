"""Crash-safe, non-replaying bridge admission for the frozen 070 provider ledger.

This module stores no payload, answer, grant, URL, or user-supplied log text.
The host supplies an exclusive provider connection and trusted guarded transport.
Reconciliation is a read operation, never permission to dispatch.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from typing import Protocol


class Refused(Exception):
    """No new authority was issued; do not retry an uncertain operation."""


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{%d}" % size, value) is not None


def _fingerprint(value):
    wire = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")
    return hashlib.sha256(wire).hexdigest()


@dataclass(frozen=True, slots=True)
class Claim:
    # Provider-generated scoped HMACs k/scope and original validated jobs.d.
    key: str
    scope: str
    digest: str
    # Provider-calculated legacy identity for the old unscoped jobs guard.
    legacy: str

    def __post_init__(self):
        if not all(_hex(v) for v in (self.key, self.scope, self.digest)):
            raise Refused("invalid scoped claim")
        if type(self.legacy) is not str or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", self.legacy):
            raise Refused("invalid legacy identity")


@dataclass(frozen=True, slots=True)
class Tab:
    # Trusted opaque attested fingerprints, never a URL/title from the client.
    target: str
    generation: str

    def __post_init__(self):
        if not (_hex(self.target) and _hex(self.generation)):
            raise Refused("missing tab binding")

    def binding(self):
        return _fingerprint({"target": self.target, "generation": self.generation})


@dataclass(frozen=True, slots=True)
class Ticket:
    claim: Claim
    tab: Tab
    token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Accepted:
    claim: Claim
    tab: Tab


class GuardedPort(Protocol):
    def authorized_and_current(self, claim: Claim, tab: Tab) -> bool:
        """Trusted read: match approved task/operation/path, expiry, revocation and tab."""
        ...

    def submit_if_current(self, claim: Claim, tab: Tab, tag: str) -> Accepted:
        """Exactly one effect with a final atomic grant + target/generation check.

        Uses only the host's immutable request bound to claim.digest. Never retry
        or switch transports. Return Accepted only on independently bound ack.
        """
        ...


@dataclass(frozen=True, slots=True)
class State:
    status: str
    attempts: int
    # There is deliberately no retry/send flag. Only an original Ticket can send.


def _allowed(port: GuardedPort, claim: Claim, tab: Tab) -> bool:
    # Treat a failed authorization read exactly like denial, not provider text.
    try:
        return port.authorized_and_current(claim, tab) is True
    except Exception:
        return False


class ProviderLedger:
    """Narrow adapter over existing jobs/dispatch070/context070. Exclusive service.

    Construct once, at host startup; invoke recover_exclusive only before any
    admissions. Never construct from an untrusted path or an ambient database.
    All connection operations and existing ledger writers must be serialized.
    """
    def __init__(self, connection: sqlite3.Connection):
        if not isinstance(connection, sqlite3.Connection):
            raise Refused("provider connection required")
        self._db = connection
        with self._tx() as db:
            if db.execute("PRAGMA synchronous").fetchone()[0] < 2:
                raise Refused("provider durability not enabled")
            for sql in ("SELECT k,d,result,ts FROM jobs LIMIT 0",
                        "SELECT k,scope,stage,attempts,tag FROM dispatch070 LIMIT 0",
                        "SELECT scope FROM context070 LIMIT 0"):
                db.execute(sql)
            db.execute("CREATE TABLE IF NOT EXISTS reconnect075(k TEXT PRIMARY KEY NOT NULL,"
                       "binding TEXT NOT NULL, token_hash TEXT NOT NULL)")

    @contextmanager
    def _tx(self):
        db = self._db
        if db.in_transaction:
            raise Refused("nested provider transaction")
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                if db.in_transaction:
                    db.rollback()
                raise
        except sqlite3.Error:
            raise Refused("ledger unavailable; do not resend") from None

    @staticmethod
    def _row(db, claim):
        if type(claim) is not Claim:
            raise Refused("invalid claim")
        row = db.execute("SELECT d.stage,d.attempts,d.tag,r.binding,r.token_hash "
                         "FROM dispatch070 d JOIN jobs j USING(k) JOIN reconnect075 r USING(k) "
                         "WHERE d.k=? AND d.scope=? AND j.d=?",
                         (claim.key, claim.scope, claim.digest)).fetchone()
        if row is None:
            raise Refused("claim unavailable")
        stage, n, tag, binding, token_hash = row
        if (type(n) is not int or n not in (0, 1) or not _hex(tag, 12) or
                not _hex(binding) or not _hex(token_hash)):
            raise Refused("invalid ledger state")
        legal = (("queued","cancelled","revoked","inspected") if n == 0 else
                 ("sending","submitted","unknown","complete","failed","inspected","revoked"))
        if stage not in legal:
            raise Refused("invalid ledger stage")
        return row

    def admit(self, claim: Claim, tab: Tab, port: GuardedPort) -> Ticket:
        if type(claim) is not Claim or type(tab) is not Tab:
            raise Refused("invalid admission")
        if not _allowed(port, claim, tab):
            raise Refused("admission denied")
        token, tag = secrets.token_hex(32), secrets.token_hex(6)
        with self._tx() as db:
            if (db.execute("SELECT 1 FROM dispatch070 WHERE stage='unknown' LIMIT 1").fetchone() or
                    db.execute("SELECT 1 FROM jobs WHERE k=?", (claim.key,)).fetchone() or
                    db.execute("SELECT 1 FROM jobs j WHERE j.k=? AND NOT EXISTS "
                               "(SELECT 1 FROM dispatch070 d WHERE d.k=j.k)", (claim.legacy,)).fetchone()):
                raise Refused("existing or unresolved claim; do not resend")
            db.execute("INSERT INTO jobs(k,d,result,ts) VALUES(?,?,NULL,?)",
                       (claim.key, claim.digest, int(time.time())))
            db.execute("INSERT INTO dispatch070(k,scope,stage,attempts,tag) VALUES(?,?,'queued',0,?)",
                       (claim.key, claim.scope, tag))
            db.execute("INSERT INTO reconnect075(k,binding,token_hash) VALUES(?,?,?)",
                       (claim.key, tab.binding(), _fingerprint(token)))
        return Ticket(claim, tab, token)

    @staticmethod
    def _ticket(db, ticket):
        if (type(ticket) is not Ticket or type(ticket.tab) is not Tab or
                not _hex(ticket.token) or type(ticket.claim) is not Claim):
            raise Refused("missing original ticket")
        row = ProviderLedger._row(db, ticket.claim)
        if not (hmac.compare_digest(row[3], ticket.tab.binding()) and
                hmac.compare_digest(row[4], _fingerprint(ticket.token))):
            raise Refused("ticket mismatch")
        return row

    def interrupt(self, ticket: Ticket):
        """Close a live claim conservatively. Never withdraw or resubmit a draft."""
        with self._tx() as db:
            stage = self._ticket(db, ticket)[0]
            key = ticket.claim.key
            if stage == "queued":
                db.execute("UPDATE dispatch070 SET stage='cancelled' WHERE k=?", (key,))
            elif stage in ("sending","submitted"):
                db.execute("UPDATE dispatch070 SET stage='unknown' WHERE k=?", (key,))
                db.execute("DELETE FROM context070 WHERE scope=?", (ticket.claim.scope,))

    def submit_once(self, ticket: Ticket, port: GuardedPort):
        """Commit the attempt fence before the first possible transport effect."""
        with self._tx() as db:
            stage, _, tag, _, _ = self._ticket(db, ticket)
            if stage != "queued":
                raise Refused("already consumed")
            if db.execute("SELECT 1 FROM dispatch070 WHERE stage IN "
                          "('sending','submitted','unknown') LIMIT 1").fetchone():
                raise Refused("transport occupied or uncertain")
            if not _allowed(port, ticket.claim, ticket.tab):
                db.execute("UPDATE dispatch070 SET stage='cancelled' WHERE k=?", (ticket.claim.key,))
                denied = True
            else:
                db.execute("UPDATE dispatch070 SET stage='sending',attempts=1 WHERE k=?", (ticket.claim.key,))
                denied = False
        if denied:
            raise Refused("stale tab or authorization")
        try:
            receipt = port.submit_if_current(ticket.claim, ticket.tab, tag)
            if type(receipt) is not Accepted or receipt != Accepted(ticket.claim, ticket.tab):
                raise Refused("unbound submission receipt")
            with self._tx() as db:
                if self._ticket(db, ticket)[0] != "sending":
                    raise Refused("submission no longer live")
                db.execute("UPDATE dispatch070 SET stage='submitted' WHERE k=?", (ticket.claim.key,))
        except BaseException as exc:
            self.interrupt(ticket)
            if not isinstance(exc, Exception):
                raise
            raise Refused("submission uncertain; do not resend") from None

    def recover_exclusive(self):
        """At host startup only; queued counts as never sent but is not replayable."""
        with self._tx() as db:
            db.execute("UPDATE dispatch070 SET stage='cancelled' WHERE stage='queued' AND attempts=0 "
                       "AND k IN (SELECT k FROM reconnect075)")
            db.execute("UPDATE dispatch070 SET stage='unknown' WHERE stage IN ('sending','submitted') "
                       "AND k IN (SELECT k FROM reconnect075)")
            db.execute("DELETE FROM context070 WHERE scope IN (SELECT d.scope FROM dispatch070 d "
                       "JOIN reconnect075 r USING(k) WHERE d.stage='unknown')")

    def reconcile(self, claim: Claim, tab: Tab) -> State:
        """Owner-scoped observation only; even confirmed completion is not reissued."""
        if type(tab) is not Tab:
            raise Refused("missing tab")
        with self._tx() as db:
            stage, n, _, binding, _ = self._row(db, claim)
            if not hmac.compare_digest(binding, tab.binding()):
                raise Refused("stale tab")
            return State(stage, n)
