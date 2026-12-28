"""Bind Autopilot project tasks to one registry grant. Owner side only."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
import re
import sqlite3
import time

import policy

from .cli import clean
from .registry import Denied, Registry, _directory, _id, _json, _need, _read, _sha


_FIELDS = {'state', 'project', 'actor', 'task'}
_SCHEMA = 'CREATE TABLE IF NOT EXISTS project_tasks(task TEXT PRIMARY KEY, tid TEXT UNIQUE NOT NULL)'
_LOG = '''CREATE TABLE IF NOT EXISTS activity(seq INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL,
          task TEXT NOT NULL, tid TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
          outcome TEXT NOT NULL, detail TEXT NOT NULL)'''
_KEEP = 5000


def _book(binding):
    return Registry(binding['state'], 'uid-' + str(os.geteuid()), sanitizer=clean,
                    copy_gate=lambda *_: False)


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _lookup(db, table, task):
    return db.execute('SELECT * FROM ' + table + ' WHERE task=?', (task,)).fetchone() if _exists(db, table) else None


def claimed(db, task):
    """A grant serves one task or one plan in one queue, even after that work ends."""
    return _lookup(db, 'project_tasks', task) is not None


def _active(book, db, binding, plan):
    role, grant, manifest = book._active(db, _id(binding['task']), _id(binding['project']),
                                         int(time.time()), include_manifest=True)
    _need(role == 'primary' and grant['actor'] == _id(binding['actor'])
          and {'read', 'write'} <= set(grant['operations']) and set(plan['files']) <= set(grant['paths'])
          and set(plan['create']) <= set(grant.get('create', ()))
          and set(plan.get('delete', ())) <= set(grant.get('delete', ())))
    return grant, manifest


def bind(plan, tree):
    """Check a new plan against its grant and return the pinned binding."""
    given = plan['trusted']
    _need(type(given) is dict and set(given) == _FIELDS)
    _need((plan['regression'] or plan.get('tests')) and plan['executor'] != 'direct')
    book = _book(given)
    with book._tx() as db:
        grant, manifest = _active(book, db, given, plan)
        _need(db.execute('SELECT root,kind FROM projects WHERE alias=?', (given['project'],)).fetchone()
              == (plan['source'], plan.get('source_kind', 'git')))
        _need(all(sha256(body).hexdigest() == manifest[path] for path, body, _ in tree))
        _need(not claimed(db, given['task']) and _lookup(db, 'copy_queue', given['task']) is None)
    return dict(given, revision=grant['revision'], expires=grant['expires'],
                grant_sha256=sha256(_json(grant)).hexdigest())


def claim(plan, holder):
    book = _book(plan['trusted'])
    with book._tx(write=True) as db:
        db.execute(_SCHEMA)
        _need(re.fullmatch('[a-f0-9]{32}', holder)
              and _lookup(db, 'copy_queue', plan['trusted']['task']) is None)
        db.execute('INSERT INTO project_tasks VALUES(?,?)', (plan['trusted']['task'], holder))
        _write(db, plan['trusted']['task'], holder, plan['trusted']['actor'], 'claim', 'ALLOWED',
               dict(revision=plan['trusted']['revision'], expires=plan['trusted']['expires']))


def _holder(plan, tid):
    return plan['operator']['plan'] if 'operator' in plan else tid


@contextmanager
def held(plan, tid, *, write=True):
    """Recheck the grant and source. With write, no revocation can land until exit."""
    binding = plan['trusted']
    book = _book(binding)
    try:
        with book._tx(write=write) as db:
            grant, _ = _active(book, db, binding, plan)
            _need(sha256(_json(grant)).hexdigest() == binding['grant_sha256']
                  and _lookup(db, 'project_tasks', binding['task']) == (binding['task'], _holder(plan, tid)))
            yield db
    except sqlite3.Error:
        raise Denied('Registry unavailable') from None


def check(plan, tid):
    with held(plan, tid, write=False):
        pass


def _write(db, task, tid, actor, action, outcome, detail):
    text = json.dumps(detail, sort_keys=True)
    try:
        policy.scan(text.encode())
        _need(len(text) <= 8192)
    except ValueError:
        text = '{"withheld": true}'
    db.execute(_LOG)
    db.execute('INSERT INTO activity(at_ms,task,tid,actor,action,outcome,detail) VALUES(?,?,?,?,?,?,?)',
               (time.time_ns() // 10**6, task, tid, actor, action, outcome, text))
    db.execute('DELETE FROM activity WHERE seq<=(SELECT max(seq) FROM activity)-?', (_KEEP,))


def log(plan, tid, action, outcome, *, db=None, **detail):
    """Record one bounded owner-side event. A failure to record stops the caller."""
    binding = plan['trusted']
    row = (binding['task'], tid, binding['actor'], action, outcome, detail)
    if db is not None:
        return _write(db, *row)
    try:
        with _book(binding)._tx(write=True) as own:
            _write(own, *row)
    except sqlite3.Error:
        raise Denied('Activity log unavailable') from None


def last_activity(plan, tid):
    """Time of the last recorded action of one task, or 0 if the registry cannot be read."""
    try:
        with _book(plan['trusted'])._tx() as db:
            return db.execute('SELECT max(at_ms) FROM activity WHERE tid=?', (tid,)).fetchone()[0] or 0
    except (sqlite3.Error, ValueError, OSError):
        return 0


def activity(book, task=None):
    with book._tx() as db:
        if not _exists(db, 'activity'):
            return []
        rows = db.execute('SELECT seq,at_ms,task,tid,actor,action,outcome,detail FROM activity '
                          'WHERE ? IS NULL OR task=? OR tid=? ORDER BY seq DESC LIMIT 500', (task,) * 3).fetchall()
    return [dict(zip(('seq', 'at_ms', 'task', 'task_id', 'actor', 'action', 'outcome'), row[:-1]),
                 detail=json.loads(row[-1])) for row in reversed(rows)]


def stop(book, scope, name=''):
    """Revoke first, then remove running containers. The revocation survives a restart."""
    if scope == 'task':
        book.revoke(name)
        tasks = [name]
    else:
        tasks = book.stop(scope, name)
    with book._tx(write=True) as db:
        ids = []
        for task in tasks:
            row = _lookup(db, 'project_tasks', task)
            ids += [row[1]] if row else []
            _write(db, task, row[1] if row else '', name if scope == 'executor' else '', 'stop', 'REVOKED',
                   dict(scope=scope))
    from autopilot import job_container
    cleared = True
    for tid in ids:
        try:
            job_container.sweep(tid)
        except Exception:
            cleared = False
    return dict(stopped=scope, grants_revoked=tasks, containers_cleared=cleared)


def allow(book, scope, name=''):
    book.allow(scope, name)
    return dict(allowed=scope, note='Revoked grants stay revoked. Issue a new grant.')


def _reference(book, db, binding):
    row = db.execute("SELECT project FROM grants WHERE task=? AND role='secondary' AND revoked=0",
                     (binding['task'],)).fetchone()
    if row is None:
        return None
    role, grant, manifest = book._active(db, binding['task'], row[0], int(time.time()), include_manifest=True)
    _need(role == 'secondary' and grant['actor'] == binding['actor'] and grant['operations'] == ['read'])
    return grant, manifest


def references(plan):
    """Paths of the separately granted read-only project, if there is one."""
    book = _book(plan['trusted'])
    with book._tx() as db:
        found = _reference(book, db, plan['trusted'])
    return dict(project=found[0]['project'], files=found[0]['paths']) if found else None


def read_reference(plan, path):
    book = _book(plan['trusted'])
    with book._tx() as db:
        found = _reference(book, db, plan['trusted'])
        _need(found is not None)
        grant, manifest = found
        _need(path in grant['paths'])
        root, = db.execute('SELECT root FROM projects WHERE alias=?', (grant['project'],)).fetchone()
        with _directory(root) as fd:
            data = _read(fd, path, 256 * 1024)
        _need(_sha(data) == manifest[path])
    clean(path, data)
    return data.decode()


def summary(plan):
    return {k: v for k, v in plan['trusted'].items() if k != 'state'}
