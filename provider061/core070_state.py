"""Durable claims, not durable request bodies. One exclusive provider per desktop."""
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import time

from core070_inputs import InputError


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
            UPDATE dispatch070 SET stage='unknown' WHERE stage IN ('sending','submitted');
            DELETE FROM context070 WHERE scope IN (SELECT scope FROM dispatch070 WHERE stage='unknown');
        ''')
        with self.db:
            self.db.execute("UPDATE jobs SET result='' WHERE result IS NOT NULL AND result<>'' AND ts<?", (time.time()-86400,))
            self.db.execute('DELETE FROM context070 WHERE ts<?', (time.time()-86400,))

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def blocked(self):
        return bool(self.one("SELECT 1 FROM dispatch070 WHERE stage='unknown' LIMIT 1"))

    def status(self, k, scope):
        row = self.one('SELECT stage,attempts FROM dispatch070 WHERE k=? AND scope=?', k, scope)
        if row:
            return dict(id='chatcmpl-'+k, stage=row[0], attempts=row[1])

    def outstanding(self, scope):
        return [dict(id='chatcmpl-'+k, stage=s, attempts=n) for k,s,n in self.db.execute(
            "SELECT k,stage,attempts FROM dispatch070 WHERE scope=? AND stage IN ('queued','sending','submitted','unknown') ORDER BY rowid", (scope,))]

    def prior(self, k, d, legacy):
        row = self.one('SELECT d,result,ts,stage FROM jobs LEFT JOIN dispatch070 USING(k) WHERE k=?', k)
        if not row:
            # Never grant access to results written before owner scoping.
            if self.one('SELECT 1 FROM jobs LEFT JOIN dispatch070 USING(k) WHERE k=? AND stage IS NULL', legacy):
                raise InputError('legacy request; inspect before retry', 409)
            return None
        if row[0] == d:
            if row[3]=='complete' and row[1] and row[2] >= time.time()-86400:
                return json.loads(row[1])
            if row[3] in ('queued','cancelled'):
                return None  # resupply original body after restart, no previous send
        raise InputError('conflicting or unresolved request; inspect before retry', 409)

    def enqueue(self, k, scope, d, tag):
        with self.db:
            row = self.one("SELECT tag FROM dispatch070 WHERE k=? AND scope=? AND stage IN ('queued','cancelled') AND attempts=0", k, scope)
            if row:
                self.db.execute("UPDATE dispatch070 SET stage='queued' WHERE k=?", (k,))
                return row[0]
            self.db.execute('INSERT INTO jobs VALUES(?,?,NULL,?)', (k,d,time.time()))
            self.db.execute("INSERT INTO dispatch070(k,scope,stage,tag) VALUES(?,?,'queued',?)", (k,scope,tag))
        return tag

    def stage(self, k, value):
        with self.db:
            self.db.execute('UPDATE dispatch070 SET stage=?,attempts=attempts+? WHERE k=?', (value,int(value=='sending'),k))
            if value in ('unknown','failed'):
                self.db.execute('DELETE FROM context070 WHERE scope=(SELECT scope FROM dispatch070 WHERE k=?)', (k,))

    def previous(self, scope, remote):
        return self.one('SELECT n,history,config,helper,last,tools,samples,ts FROM context070 WHERE scope=? AND remote=? AND ts>=?',
                        scope,remote,time.time()-86400)

    def complete(self, k, result, context, helper, remote):
        with self.db:
            self.db.execute('UPDATE jobs SET result=?,ts=? WHERE k=?', (result,time.time(),k))
            self.db.execute("UPDATE dispatch070 SET stage='complete' WHERE k=?", (k,))
            # A helper recycled by the upstream must not remain resumable elsewhere.
            self.db.execute('DELETE FROM context070 WHERE helper=? AND remote=?', (helper,remote))
            if context:
                self.db.execute('INSERT OR REPLACE INTO context070 VALUES(?,?,?,?,?,?,?,?,?,?)', (*context,time.time()))

    def forget(self, scope):
        with self.db:
            self.db.execute('DELETE FROM context070 WHERE scope=?', (scope,))
            self.db.execute("UPDATE jobs SET result='' WHERE k IN (SELECT k FROM dispatch070 WHERE scope=?) AND result IS NOT NULL", (scope,))
            self.db.execute("UPDATE dispatch070 SET stage='revoked' WHERE scope=? AND stage IN ('queued','cancelled')", (scope,))
