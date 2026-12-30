"""Durable claims, not durable request bodies. One exclusive provider per desktop."""
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
import time

from core_inputs import InputError


def scoped(key, *fields):
    return hmac.new(key.encode(), json.dumps(fields).encode(), hashlib.sha256).hexdigest()


class Ledger:
    def __init__(self, root):
        self.db = sqlite3.connect(Path(root)/'turns.db')
        # Keep each crash boundary durable. Avoid creating and unlinking a
        # rollback journal for every queue, submission and delivery transition.
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs(k TEXT PRIMARY KEY,d TEXT,result TEXT,ts REAL);
            CREATE TABLE IF NOT EXISTS dispatch070(
                k TEXT PRIMARY KEY,scope TEXT NOT NULL,stage TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, tag TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS dispatch_stage ON dispatch070(stage);
            CREATE INDEX IF NOT EXISTS dispatch_scope ON dispatch070(scope);
            CREATE TABLE IF NOT EXISTS context070(
                scope TEXT PRIMARY KEY, n INTEGER, history TEXT, config TEXT, helper TEXT,
                last TEXT, remote TEXT, tools INTEGER, samples TEXT, ts REAL);
            CREATE INDEX IF NOT EXISTS context_helper073 ON context070(remote,helper);
            CREATE TABLE IF NOT EXISTS helper073(
                ident TEXT PRIMARY KEY, owner TEXT, ts REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS helper_expiry073 ON helper073(ts);
            CREATE TABLE IF NOT EXISTS tool_batch100(
                ident TEXT PRIMARY KEY, ts REAL NOT NULL, scope TEXT NOT NULL,
                reservation TEXT, digest TEXT);
            UPDATE dispatch070 SET stage='unknown' WHERE stage IN ('sending','submitted');
            DELETE FROM context070 WHERE scope IN (SELECT scope FROM dispatch070 WHERE stage='unknown');
        ''')
        # Older batch IDs are opaque: never guess their owner or reissue them.
        if 'scope' not in {row[1] for row in self.db.execute('PRAGMA table_info(tool_batch100)')}:
            self.db.executescript('''
                BEGIN;
                DELETE FROM tool_batch100;
                ALTER TABLE tool_batch100 ADD COLUMN scope TEXT NOT NULL;
                ALTER TABLE tool_batch100 ADD COLUMN reservation TEXT;
                ALTER TABLE tool_batch100 ADD COLUMN digest TEXT;
                COMMIT;
            ''')
        with self.db:
            self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS batch_claim100 ON tool_batch100(reservation)')
            # A crash while reserved is not proof of non-delivery.
            self.db.execute('DELETE FROM tool_batch100 WHERE reservation IS NOT NULL')
        self.expire()

    def expire(self):
        # Keep the no-resend claims, even when the answer itself has expired.
        cutoff = time.time()-86400
        with self.db:
            self.db.execute("UPDATE jobs SET result='' WHERE result IS NOT NULL AND result<>'' AND ts<?", (cutoff,))
            self.db.execute('DELETE FROM context070 WHERE ts<?', (cutoff,))
            self.db.execute('DELETE FROM helper073 WHERE ts<?', (cutoff,))
            self.db.execute('DELETE FROM tool_batch100 WHERE ts<?', (cutoff,))
        self.next_expiry = time.monotonic()+600

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def blocked(self, scope=None):
        if scope is None:
            return bool(self.one("SELECT 1 FROM dispatch070 WHERE stage='unknown' LIMIT 1"))
        return bool(self.one("SELECT 1 FROM dispatch070 WHERE stage='unknown' AND scope=? LIMIT 1", scope))

    def blocked_ids(self, scope=None):
        if scope is None:
            rows = self.db.execute("SELECT k FROM dispatch070 WHERE stage IN ('unknown','sending','submitted') ORDER BY rowid")
        else:
            rows = self.db.execute("SELECT k FROM dispatch070 WHERE stage IN ('unknown','sending','submitted') "
                                   "AND scope=? ORDER BY rowid", (scope,))
        return ['chatcmpl-' + row[0] for row in rows]

    def status(self, k, scope):
        row = self.one('SELECT stage,attempts FROM dispatch070 WHERE k=? AND scope=?', k, scope)
        if row:
            return dict(id='chatcmpl-'+k, stage=row[0], attempts=row[1])

    def outstanding(self, scope):
        return [dict(id='chatcmpl-'+k, stage=s, attempts=n) for k,s,n in self.db.execute(
            "SELECT k,stage,attempts FROM dispatch070 WHERE scope=? AND stage IN ('queued','sending','submitted','unknown') ORDER BY rowid", (scope,))]

    def prior(self, k, d, legacy):
        if time.monotonic() >= self.next_expiry:
            self.expire()
        row = self.one('SELECT d,result,ts,stage,attempts FROM jobs LEFT JOIN dispatch070 USING(k) WHERE k=?', k)
        if not row:
            # Never grant access to results written before owner scoping.
            if self.one('SELECT 1 FROM jobs LEFT JOIN dispatch070 USING(k) WHERE k=? AND stage IS NULL', legacy):
                raise InputError('legacy request; inspect before retry', 409, 'legacy_claim', 'Idempotency-Key')
            return None
        if row[0] == d:
            if row[3]=='complete' and row[1] and time.time()-86400 <= row[2] <= time.time():
                return json.loads(row[1])
            if row[3] in ('queued','not_submitted') and row[4]==0:
                return None  # resupply original body after restart, no previous send
        code = ('idempotency_conflict' if row[0] != d else
                'delivery_unknown' if row[3] in ('unknown','sending','submitted') else 'replay_unavailable')
        raise InputError('request cannot be replayed; inspect request status, do not resend',
                         409, code, 'Idempotency-Key')

    def _reserve_batch(self, batch, k):
        # In the sending transaction. After a definitive pre-send refusal only
        # the same result may be delivered again, within the original lifetime.
        now = time.time()
        ident,digest = batch
        scope, = self.one('SELECT scope FROM dispatch070 WHERE k=?', k)
        if not self.db.execute('''UPDATE tool_batch100 SET reservation=?,digest=?
                WHERE ident=? AND scope=? AND ts BETWEEN ? AND ? AND reservation IS NULL
                AND (digest IS NULL OR digest=?)''', (k,digest,ident,scope,now-86400,now,digest)).rowcount:
            raise InputError('unknown, changed, expired or consumed tool batch; inspect before retry',
                             409, 'tool_conflict')

    def enqueue(self, k, scope, d, tag):
        with self.db:
            row = self.one("SELECT tag FROM dispatch070 WHERE k=? AND scope=? AND stage IN ('queued','not_submitted') AND attempts=0", k, scope)
            if row:
                self.db.execute("UPDATE dispatch070 SET stage='queued' WHERE k=?", (k,))
                return row[0]
            self.db.execute('INSERT INTO jobs VALUES(?,?,NULL,?)', (k,d,time.time()))
            self.db.execute("INSERT INTO dispatch070(k,scope,stage,tag) VALUES(?,?,'queued',?)", (k,scope,tag))
        return tag

    def stage(self, k, value, *, batch=None):
        with self.db:
            if value=='sending' and batch:
                self._reserve_batch(batch,k)
            elif value=='unsent':
                self.db.execute('UPDATE tool_batch100 SET reservation=NULL WHERE reservation=?', (k,))
            elif value in ('submitted','unknown','failed'):
                self.db.execute('DELETE FROM tool_batch100 WHERE reservation=?', (k,))
            self.db.execute('UPDATE dispatch070 SET stage=?,attempts=attempts+? WHERE k=?', (value,int(value=='sending'),k))
            if value in ('unknown','failed'):
                self.db.execute('DELETE FROM context070 WHERE scope=(SELECT scope FROM dispatch070 WHERE k=?)', (k,))

    def helper_allowed(self, scope, remote, helper):
        """Check before exposing text. A new ID is not proof of a launch.

        An opaque owner is provider_api.owner (key, client, user AND binding).
        A NULL owner is a tombstone, never a shared stateless session.
        """
        if not remote or not isinstance(helper, str) or helper == 'ERROR' or not re.fullmatch(r'[A-Za-z0-9_./:-]{1,120}', helper):
            return False
        row = self.one('SELECT owner FROM helper073 WHERE ident=? AND ts>=?',
                       scoped(remote, helper), time.time()-86400)
        if row and (not scope or row[0] != scope):
            return False
        # Also protect still-live context from before the 073 upgrade.
        return not self.one('SELECT 1 FROM context070 WHERE remote=? AND helper=? AND scope IS NOT ? AND ts>=?',
                            remote, helper, scope, time.time()-86400)

    def previous(self, scope, remote):
        if not scope or not remote:
            return None
        now = time.time()
        row = self.one('''SELECT n,history,config,helper,last,tools,samples,ts FROM context070 c
                          JOIN dispatch070 d ON d.k=substr(c.last,10) AND d.scope=c.scope
                          WHERE c.scope=? AND remote=? AND ts BETWEEN ? AND ?
                          AND c.last='chatcmpl-'||d.k AND d.stage='complete' ''', scope,remote,now-86400,now)
        if row and self.helper_allowed(scope, remote, row[3]):
            return row
        return None

    def accept_helper(self, scope, remote, helper, expected, *, claim=None, parent=None):
        """Server hook: once per response, before the first payload leaves.

        A fresh dispatch must not report even a formerly owned helper. A
        continuation needs the currently resumable ID, not just a known ID.
        """
        # A key rotation changes every owner and remote digest. Keep a second
        # non-resumable parent fence across that transition, never a new owner.
        fence = 'seen:'+scoped(parent,helper) if parent else None
        seen = fence and self.one('SELECT 1 FROM helper073 WHERE ident=? AND ts>=?',fence,time.time()-86400)
        if expected is None:
            if not seen and self.helper_allowed(None, remote, helper):
                # Crash-safe before the first SSE delta. Only completion of
                # this exact dispatch can turn quarantine into ownership.
                if claim:
                    with self.db:
                        if fence:
                            self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,NULL,?)',(fence,time.time()))
                        self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,?,?)',
                                        (scoped(remote,helper),'pending:'+claim,time.time()))
                return True
        elif scope and helper == expected:
            prev = self.previous(scope, remote)
            if prev and prev[3] == helper:
                if fence:
                    with self.db:
                        self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,NULL,?)',(fence,time.time()))
                return True
        if remote and isinstance(helper, str):
            self.quarantine_helper(remote,helper,parent)
        return False

    def quarantine_helper(self, remote, helper, parent):
        # A rejected ID (including one never seen before a failed resume)
        # must not become a fresh ID when the local bearer key is rotated.
        with self.db:
            now = time.time()
            if parent:
                self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,NULL,?)',
                                ('seen:'+scoped(parent,helper),now))
            self.db.execute('DELETE FROM context070 WHERE remote=? AND helper=?', (remote,helper))
            self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,NULL,?)',
                            (scoped(remote,helper),now))

    def complete(self, k, result, context, helper, remote, *, batch=None):
        with self.db:
            scope = context[0] if context else None
            if context and (not scope or context[4:7] != (helper,'chatcmpl-'+k,remote) or
                            not self.one('SELECT 1 FROM dispatch070 WHERE k=? AND scope=?', k, scope)):
                raise InputError('context does not match dispatch', 409)
            self.db.execute('DELETE FROM helper073 WHERE ident=? AND owner=?',
                            (scoped(remote,helper),'pending:'+k))
            allowed = self.helper_allowed(scope, remote, helper)
            if allowed and batch:
                # Stateless means no resumable context, not an anonymous owner.
                self.db.execute('''INSERT INTO tool_batch100(ident,ts,scope)
                                   VALUES(?,?,(SELECT scope FROM dispatch070 WHERE k=?))''', (batch,time.time(),k))
            self.db.execute('UPDATE jobs SET result=?,ts=? WHERE k=?', (result if allowed else None,time.time(),k))
            self.db.execute("UPDATE dispatch070 SET stage='complete' WHERE k=?", (k,))
            # Do not transfer a recycled helper to its latest reporter. Keep
            # just a parent-scoped digest and a non-resumable tombstone.
            self.db.execute('INSERT OR REPLACE INTO helper073 VALUES(?,?,?)',
                            (scoped(remote, helper), scope if allowed else None, time.time()))
            self.db.execute('DELETE FROM context070 WHERE helper=? AND remote=?', (helper,remote))
            if context and allowed:
                self.db.execute('INSERT OR REPLACE INTO context070 VALUES(?,?,?,?,?,?,?,?,?,?)', (*context,time.time()))
            elif scope:
                self.db.execute('DELETE FROM context070 WHERE scope=?', (scope,))

    def invalidate_prefix(self, scope):
        with self.db:
            self.db.execute('DELETE FROM context070 WHERE scope=?', (scope,))

    def forget(self, scope):
        with self.db:
            self.db.execute('DELETE FROM tool_batch100 WHERE scope=?', (scope,))
            self.db.execute('UPDATE helper073 SET owner=NULL WHERE owner=?', (scope,))
            self.db.execute('DELETE FROM context070 WHERE scope=?', (scope,))
            self.db.execute("UPDATE jobs SET result='' WHERE k IN (SELECT k FROM dispatch070 WHERE scope=?) AND result IS NOT NULL", (scope,))
            self.db.execute("UPDATE dispatch070 SET stage='revoked' WHERE scope=? AND stage IN ('queued','not_submitted')", (scope,))