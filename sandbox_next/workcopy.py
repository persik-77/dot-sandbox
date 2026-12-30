"""Durable working copy and checkpoints of one Trusted task. The worker never sees this file."""
from contextlib import closing, contextmanager
import json
import os
import re
import sqlite3
import time

import core
from autopilot import release
from autopilot.job_container import MAX_BYTES, require
from autopilot.verification import _patch

_SCHEMA = ('CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, body BLOB NOT NULL, mode INTEGER NOT NULL)',
           '''CREATE TABLE IF NOT EXISTS points(id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL,
              at_ms INTEGER NOT NULL, digest TEXT NOT NULL)''',
           '''CREATE TABLE IF NOT EXISTS point_files(id INTEGER NOT NULL, path TEXT NOT NULL, body BLOB NOT NULL,
              mode INTEGER NOT NULL, PRIMARY KEY(id,path))''',
           'CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL)')
MAX_POINTS = 32
MAX_OPERATIONS = 512


class Work:
    def __init__(self, directory, tid, *, create=False):
        require(re.fullmatch('[a-f0-9]{32}', tid))
        root = core.private(directory/'work')
        self.path = root/(tid + '.sqlite')
        if create and not os.path.lexists(self.path):
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
        release._private_file(self.path)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=5,
                                     isolation_level=None)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            for command in _SCHEMA:
                db.execute(command)
            yield db
            db.execute('COMMIT')

    @staticmethod
    def _tree(db):
        return tuple((p, bytes(b), bool(m)) for p, b, m in db.execute('SELECT * FROM files ORDER BY path'))

    @staticmethod
    def _put(db, tree):
        _patch.freeze({p: (b, m) for p, b, m in tree}, MAX_BYTES)
        db.execute('DELETE FROM files')
        db.executemany('INSERT INTO files VALUES(?,?,?)', tree)

    def _point(self, db, label):
        tree = self._tree(db)
        now = _patch.fingerprint(tree)
        last = db.execute('SELECT id,digest FROM points ORDER BY id DESC LIMIT 1').fetchone()
        if last and last[1] == now:
            return dict(checkpoint=last[0], sha256=now)
        # Keep the first checkpoint: it is the task's starting copy.
        old = [row[0] for row in db.execute('SELECT id FROM points ORDER BY id')][1:]
        for number in old[:max(0, len(old) + 2 - MAX_POINTS)]:
            db.execute('DELETE FROM points WHERE id=?', (number,))
            db.execute('DELETE FROM point_files WHERE id=?', (number,))
        number = db.execute('INSERT INTO points(label,at_ms,digest) VALUES(?,?,?)',
                            (label, time.time_ns() // 10**6, now)).lastrowid
        db.executemany('INSERT INTO point_files VALUES(?,?,?,?)', [(number, *row) for row in tree])
        return dict(checkpoint=number, sha256=now)

    def start(self, tree):
        """Set the starting copy once. A restart keeps the saved work."""
        with self._db() as db:
            if not self._tree(db):
                self._put(db, tree)
                self._point(db, 'start')

    def tree(self):
        with self._db() as db:
            return self._tree(db)

    def save(self, tree, label):
        with self._db() as db:
            self._put(db, tree)
            return self._point(db, label)

    def points(self):
        with self._db() as db:
            return [dict(zip(('checkpoint', 'label', 'at_ms', 'sha256'), row))
                    for row in db.execute('SELECT id,label,at_ms,digest FROM points ORDER BY id')]

    def checkpoint(self, label):
        with self._db() as db:
            return self._point(db, label)

    def restore(self, number, db=None):
        """Bring back one checkpoint. The current copy is saved first, so nothing is lost."""
        if db is None:
            with self._db() as own:
                return self.restore(number, own)
        row = db.execute('SELECT digest FROM points WHERE id=?', (number,)).fetchone()
        require(row)
        tree = tuple((p, bytes(b), bool(m)) for p, b, m in db.execute(
            'SELECT path,body,mode FROM point_files WHERE id=? ORDER BY path', (number,)))
        require(_patch.fingerprint(tree) == row[0])
        saved = self._point(db, 'before restore')
        self._put(db, tree)
        return dict(restored=number, sha256=row[0], previous=saved['checkpoint'])

    def bump(self, name, cap):
        """Count bounded work across restarts."""
        with self._db() as db:
            key = 'count:' + name
            row = db.execute('SELECT result FROM operations WHERE id=?', (key,)).fetchone()
            used = int(row[0]) if row else 0
            db.execute("INSERT OR REPLACE INTO operations VALUES(?,'',?)", (key, str(min(cap, used) + 1)))
            return used < cap

    def once(self, key, digest, change, limit=MAX_OPERATIONS):
        """Apply one identified change atomically. A repeat returns the first result."""
        with self._db() as db:
            row = db.execute('SELECT digest,result FROM operations WHERE id=?', (key,)).fetchone()
            if row:
                require(row[0] == digest)
                return dict(json.loads(row[1]), repeated=True)
            # Keys with a colon are internal. A client cannot create one.
            require(db.execute("SELECT count(*) FROM operations WHERE id NOT LIKE '%:%'").fetchone()[0]
                    < limit)
            result = change(db)
            db.execute('INSERT INTO operations VALUES(?,?,?)', (key, digest, json.dumps(result)))
            return result

    def record(self, fingerprint, result, key=None):
        """Keep the last finished check of one exact copy, so a lost reply does not run it again."""
        with self._db() as db:
            for name in ('check:' + fingerprint, *(['checked:' + key] if key else [])):
                db.execute('INSERT OR REPLACE INTO operations VALUES(?,?,?)', (name, fingerprint, json.dumps(result)))

    def recorded(self, fingerprint, key=None):
        with self._db() as db:
            row = db.execute('SELECT digest,result FROM operations WHERE id=?',
                             ('checked:' + key if key else 'check:' + fingerprint,)).fetchone()
        if not row:
            return None
        require(row[0] == fingerprint)
        return json.loads(row[1])
