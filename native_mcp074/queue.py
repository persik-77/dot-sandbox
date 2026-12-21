"""Durable owner-side queue. Never import or execute a callback from task data."""
from contextlib import contextmanager, closing
from pathlib import Path
import fcntl
import os
import sqlite3
import stat
import time

from native_mcp074.workspace import digest, identifier, private_dir, require


class Queue:
    """One trusted owner and fixed worker per private queue directory."""
    def __init__(self, directory):
        self.root = Path(directory)
        private_dir(self.root)
        self.path = self.root / 'jobs.sqlite'
        self.lock = self.root / 'worker.lock'
        for path in (self.path, self.lock):
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                s = os.fstat(fd)
                require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and
                        s.st_nlink == 1 and not s.st_mode & 0o077)
            finally:
                os.close(fd)
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                task TEXT UNIQUE NOT NULL, binding TEXT NOT NULL, state TEXT NOT NULL,
                queued INTEGER NOT NULL, started INTEGER, finished INTEGER, proof TEXT)""")

    @contextmanager
    def db(self):
        private_dir(self.root)
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db

    def enqueue(self, task, approved):
        identifier(task)
        require(type(approved) is bytes and 0 < len(approved) <= 65536)
        pin = digest(approved)
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO jobs(task,binding,state,queued) VALUES(?,?,'ready',?)",
                       (task, pin, int(time.time())))
            row = db.execute('SELECT * FROM jobs WHERE task=?',(task,)).fetchone()
            require(row['binding'] == pin)
            return dict(row)

    def snapshot(self):
        with self.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM jobs ORDER BY rowid')]

    def tick(self, dispatch, verify):
        """At most one launch. Recovery is lookup-only and blocks later jobs until resolved."""
        require(callable(dispatch) and callable(verify))
        with self.lock.open('r+b') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.path.lexists(self.root/'pause'):
                return 'paused'
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute("SELECT * FROM jobs WHERE state!='verified' ORDER BY rowid LIMIT 1").fetchone()
                if row is None:
                    return 'idle'
                task, binding = row['task'], row['binding']
                launch = row['state']=='ready'
                require(launch or row['state']=='unknown')
                if launch:
                    db.execute("UPDATE jobs SET state='unknown',started=? WHERE task=?",(int(time.time()),task))
            if launch:
                dispatch(task, binding)
            evidence = verify(task, binding)
            if evidence is None:
                return 'unknown'
            require(type(evidence) is bytes and 0 < len(evidence) <= 2097152)
            with self.db() as db:
                changed = db.execute("UPDATE jobs SET state='verified',finished=?,proof=? WHERE task=? AND binding=? AND state='unknown'",
                                     (int(time.time()),digest(evidence),task,binding))
                require(changed.rowcount==1)
            return 'verified'
