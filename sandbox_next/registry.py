"""Owner-side registry for selected files. No command, network or filesystem mutation API
for projects. POSIX only. SQLite state is outside all project trees. See REPORT.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol


class Denied(ValueError):
    """Stable public error: never embeds user input, file contents or real paths."""


class Sanitizer(Protocol):
    def __call__(self, path: str, data: bytes, /) -> bool: ...


class CopyGate(Protocol):
    def __call__(self, grant: dict, request: dict, now: int, /) -> bool:
        """Trusted host attests an isolated local copy, current pins and controls."""
        ...


def _need(condition):
    if not condition:
        raise Denied("Registry refused the operation")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _id(value):
    _need(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value))
    return value


def _time(value):
    _need(type(value) is int and 0 <= value < 2**63)
    return value


def _path(value):
    _need(type(value) is str and 0 < len(value) <= 1024)
    parts = value.split("/")
    _need(len(parts) <= 32)
    for part in parts:
        _need(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", part) and not part.endswith("."))
        _need(part.split(".")[0].upper() not in ("CON", "NUL", "AUX", "PRN") and
              not re.fullmatch(r"(?:COM|LPT)[1-9]", part.split(".")[0], re.I))
    return value


def _seq(values, check):
    _need(type(values) in (tuple, list) and 1 <= len(values) <= 256)
    result = sorted(check(value) for value in values)
    _need(len(result) == len(set(result)))
    return result


def _op(value):
    _need(type(value) is str and value in ("read", "write"))
    return value


def _abs(value):
    value = os.fspath(value)
    _need(type(value) is str and value.startswith("/") and value != "/" and len(value) <= 4096)
    _need(all(s not in ("", ".", "..") for s in value[1:].split("/")) and
          value.isprintable() and "\\" not in value)
    return value


def _dirflags():
    return os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


@contextmanager
def _directory(path, *, state=False):
    """Walk without symlinks. State ancestors must not be replaceable by outsiders."""
    _abs(path)
    fd = os.open("/", _dirflags())
    try:
        for part in path[1:].split("/"):
            if state:
                s = os.fstat(fd)
                _need(s.st_uid in (0, os.geteuid()) and
                      (not s.st_mode & 0o022 or (s.st_uid == 0 and s.st_mode & stat.S_ISVTX)))
            child = os.open(part, _dirflags(), dir_fd=fd)
            os.close(fd)
            fd = child
        if state:
            s = os.fstat(fd)
            _need(s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o700)
        yield fd
    finally:
        os.close(fd)


def _identity(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _read(fd, path, budget):
    parts = _path(path).split("/")
    handle = os.dup(fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, _dirflags(), dir_fd=handle)
            os.close(handle)
            handle = child
        s = os.stat(parts[-1], dir_fd=handle, follow_symlinks=False)
        _need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and
              not s.st_mode & (stat.S_ISUID | stat.S_ISGID) and s.st_size <= budget)
        leaf = os.open(parts[-1], os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY, dir_fd=handle)
        with os.fdopen(leaf, "rb") as stream:
            _need(_identity(os.fstat(leaf)) == _identity(s))
            data = stream.read(s.st_size + 1)
            _need(len(data) == s.st_size and _identity(os.fstat(leaf)) == _identity(s))
            _need(_identity(os.stat(parts[-1], dir_fd=handle, follow_symlinks=False)) == _identity(s))
            return data
    finally:
        os.close(handle)


def _scan(root, kind, paths, sanitizer):
    with _directory(root) as fd:
        s = os.fstat(fd)
        try:
            git = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            git = None
        _need((kind == "folder" and git is None) or
              (kind == "git" and git is not None and stat.S_ISDIR(git.st_mode)))
        hashes = {}
        budget = 64 * 1024**2
        for path in paths:
            data = _read(fd, path, min(16 * 1024**2, budget))
            _need(sanitizer(path, data) is True)
            budget -= len(data)
            hashes[path] = _sha(data)
        with _directory(root) as check_fd:
            end = os.fstat(check_fd)
            _need((end.st_dev, end.st_ino) == (s.st_dev, s.st_ino))
        return str(s.st_dev), str(s.st_ino), hashes


def _overlap(a, b):
    return os.path.commonpath((a, b)) in (a, b)


_SCHEMA = (
    "CREATE TABLE settings(owner TEXT PRIMARY KEY NOT NULL, version INTEGER NOT NULL)",
    """CREATE TABLE projects(alias TEXT PRIMARY KEY NOT NULL, root TEXT NOT NULL, kind TEXT NOT NULL,
       dev TEXT NOT NULL, ino TEXT NOT NULL, manifest BLOB NOT NULL, revision TEXT NOT NULL)""",
    """CREATE TABLE grants(task TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('primary','secondary')),
       project TEXT NOT NULL REFERENCES projects(alias), payload BLOB NOT NULL, issued INTEGER NOT NULL,
       revoked INTEGER NOT NULL CHECK(revoked IN (0,1)), PRIMARY KEY(task,role), UNIQUE(task,project))""",
)


def _payload(g):
    _need(type(g) is dict and set(g) - {"create", "delete"} ==
          {"owner", "actor", "project", "task", "revision", "expires", "operations", "paths"})
    for key in ("owner", "actor", "project", "task"):
        _id(g[key])
    _need(type(g["revision"]) is str and re.fullmatch("[0-9a-f]{64}", g["revision"]))
    _time(g["expires"])
    _need(type(g["operations"]) is list and g["operations"] == _seq(g["operations"], _op))
    _need(type(g["paths"]) is list and g["paths"] == _seq(g["paths"], _path))
    for key in ("create", "delete"):
        if key in g:
            _need(type(g[key]) is list and g[key] == _seq(g[key], _path) and "write" in g["operations"])
    _need(set(g.get("create", ())).isdisjoint(g["paths"]) and set(g.get("delete", ())) <= set(g["paths"]))
    return _json(g)


class _BoundRequest(dict):
    """Non-wire wrapper attached by the trusted dispatcher, never deserialized."""
    __slots__ = ("registry",)


def authorize(grant, request, now) -> bool:
    """Three-argument gate. A plain wire request alone carries no host authority."""
    if type(request) is not _BoundRequest or type(getattr(request, "registry", None)) is not Registry:
        return False
    return request.registry.authorize(grant, dict(request), now)


class Registry:
    """Keep this instance (including its management methods) out of the model's process."""

    def __init__(self, state_dir, owner, *, sanitizer: Sanitizer, copy_gate: CopyGate):
        self._state = _abs(state_dir)
        self._owner = _id(owner)
        _need(callable(sanitizer) and callable(copy_gate))
        self._sanitize, self._gate = sanitizer, copy_gate

    @classmethod
    def initialize(cls, state_dir, owner, *, sanitizer: Sanitizer, copy_gate: CopyGate):
        """Explicit first-time enrollment; never call automatically on open failure."""
        r = cls(state_dir, owner, sanitizer=sanitizer, copy_gate=copy_gate)
        with _directory(r._state, state=True) as parent:
            fd = os.open("registry.sqlite", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                         0o600, dir_fd=parent)
            os.close(fd)
            with r._tx(write=True, bootstrap=True) as db:
                for command in _SCHEMA:
                    db.execute(command)
                db.execute("INSERT INTO settings VALUES(?,1)", (r._owner,))
            os.fsync(parent)
        return r

    @contextmanager
    def _tx(self, *, write=False, bootstrap=False):
        with _directory(self._state, state=True) as fd:
            s = os.stat("registry.sqlite", dir_fd=fd, follow_symlinks=False)
            _need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and
                  s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o600)
            uri = Path(self._state, "registry.sqlite").as_uri() + "?mode=rw"
            db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)
            try:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                if not write:
                    db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if not bootstrap:
                    _need(db.execute("SELECT owner,version FROM settings").fetchall() == [(self._owner, 1)])
                yield db
                db.commit()
            finally:
                db.close()

    def register(self, alias, root, paths, *, kind):
        """Owner-only explicit worktree bytes selection. Return alias and manifest pin only."""
        try:
            alias, root = _id(alias), _abs(root)
            paths = _seq(paths, _path)
            _need(kind in ("git", "folder") and not _overlap(root, self._state))
            with self._tx(write=True) as db:
                old = db.execute("SELECT alias,root,dev,ino FROM projects").fetchall()
                _need(all(k != alias and not _overlap(root, path) for k, path, _, _ in old))
                dev, ino, m = _scan(root, kind, paths, self._sanitize)
                _need(all((dev, ino) != (d, i) for _, _, d, i in old))
                encoded = _json(m)
                rev = _sha(encoded)
                db.execute("INSERT INTO projects VALUES(?,?,?,?,?,?,?)",
                           (alias, root, kind, dev, ino, encoded, rev))
            return {"project": alias, "revision": rev}
        except Exception:
            raise Denied("Project registration refused") from None

    def _current(self, db, alias):
        row = db.execute("SELECT root,kind,dev,ino,manifest,revision FROM projects WHERE alias=?",
                         (_id(alias),)).fetchone()
        _need(row is not None)
        root, kind, dev, ino, encoded, rev = row
        _need(type(encoded) is bytes and len(encoded) <= 320000 and _sha(encoded) == rev)
        saved = json.loads(encoded)
        _need(type(saved) is dict and not _overlap(_abs(root), self._state))
        paths = _seq(list(saved), _path)
        newdev, newino, manifest = _scan(root, kind, paths, self._sanitize)
        _need((dev, ino) == (newdev, newino) and _json(manifest) == encoded)
        return rev, manifest

    def list_projects(self):
        """Enrollment metadata only; not a current authorization or an OS path."""
        try:
            with self._tx() as db:
                return tuple(_id(row[0]) for row in db.execute("SELECT alias FROM projects ORDER BY alias"))
        except Exception:
            raise Denied("Project list unavailable") from None

    def manifest(self, alias):
        """Owner-side fresh detached dict only; mutation cannot change the registry."""
        try:
            with self._tx() as db:
                return self._current(db, alias)[1]
        except Exception:
            raise Denied("Manifest unavailable") from None

    def _active(self, db, task, project, now, supplied=None, *, include_manifest=False):
        row = db.execute("SELECT role,payload,issued,revoked FROM grants WHERE task=? AND project=?",
                         (task, project)).fetchone()
        _need(row is not None)
        role, wire, issued, revoked = row
        _need(revoked == 0 and issued <= now and type(wire) is bytes and len(wire) <= 320000)
        _need(supplied is None or supplied == wire)
        g = json.loads(wire)
        _need(_payload(g) == wire and g["owner"] == self._owner and g["task"] == task and
              g["project"] == project and now < g["expires"])
        rev, m = self._current(db, project)
        _need(rev == g["revision"] and set(g["paths"]) <= m.keys() and m.keys().isdisjoint(g.get("create", ())))
        return (role, g, m) if include_manifest else (role, g)

    def _primary(self, db, task, now):
        row = db.execute("SELECT project FROM grants WHERE task=? AND role='primary'", (task,)).fetchone()
        _need(row is not None)
        return self._active(db, task, row[0], now)[1]

    def _issue(self, role, actor, task, project, revision, expires, operations, paths, now, **extra):
        try:
            _time(now)
            g = dict(owner=self._owner, actor=actor, task=task, project=project, revision=revision,
                     expires=expires, operations=_seq(operations, _op), paths=_seq(paths, _path),
                     **{key: _seq(names, _path) for key, names in extra.items() if names})
            encoded = _payload(g)
            _need(now < expires)
            with self._tx(write=True) as db:
                rev, m = self._current(db, project)
                _need(rev == revision and set(g["paths"]) <= m.keys() and m.keys().isdisjoint(g.get("create", ())))
                _need(not self._stops(db) & {("all", ""), ("executor", actor)})
                if role == "secondary":
                    p = self._primary(db, task, now)
                    _need(actor == p["actor"] and project != p["project"] and
                          expires <= p["expires"] and g["operations"] == ["read"])
                db.execute("INSERT INTO grants VALUES(?,?,?,?,?,0)", (task, role, project, encoded, now))
            return g
        except Exception:
            raise Denied("Grant issuance refused") from None

    def issue(self, *, actor, task, project, revision, expires, operations, paths, now, create=(), delete=()):
        return self._issue("primary", actor, task, project, revision, expires, operations, paths, now,
                           create=create, delete=delete)

    def issue_secondary(self, *, actor, task, project, revision, expires, paths, now):
        return self._issue("secondary", actor, task, project, revision, expires, ["read"], paths, now)

    def revoke(self, task):
        """Owner revocation of the complete task. Tombstones cannot be reissued."""
        try:
            with self._tx(write=True) as db:
                cursor = db.execute("UPDATE grants SET revoked=1 WHERE task=?", (_id(task),))
                _need(cursor.rowcount > 0)
        except Exception:
            raise Denied("Revocation not confirmed") from None

    @staticmethod
    def _stops(db):
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stops'").fetchone()
        return set(db.execute("SELECT scope,name FROM stops")) if exists else set()

    def stop(self, scope, name=""):
        """Revoke every matching grant and refuse new ones until the owner allows them again."""
        try:
            _need((scope == "all" and name == "") or (scope == "executor" and _id(name)))
            with self._tx(write=True) as db:
                db.execute("CREATE TABLE IF NOT EXISTS stops(scope TEXT, name TEXT, PRIMARY KEY(scope,name))")
                db.execute("INSERT OR IGNORE INTO stops VALUES(?,?)", (scope, name))
                tasks = [task for task, wire in db.execute("SELECT task,payload FROM grants WHERE revoked=0")
                         if scope == "all" or json.loads(wire)["actor"] == name]
                db.executemany("UPDATE grants SET revoked=1 WHERE task=?", [(task,) for task in tasks])
            return sorted(set(tasks))
        except Exception:
            raise Denied("Stop not confirmed") from None

    def allow(self, scope, name=""):
        """Lift a stop for future grants. Grants revoked by the stop stay revoked."""
        try:
            with self._tx(write=True) as db:
                _need((scope, name) in self._stops(db))
                db.execute("DELETE FROM stops WHERE scope=? AND name=?", (scope, name))
        except Exception:
            raise Denied("Stop not lifted") from None

    def revoke_secondary(self, task):
        """Retire the separate secondary grant without affecting the primary."""
        try:
            with self._tx(write=True) as db:
                cursor = db.execute("UPDATE grants SET revoked=1 WHERE task=? AND role='secondary'",
                                    (_id(task),))
                _need(cursor.rowcount == 1)
        except Exception:
            raise Denied("Revocation not confirmed") from None

    def bind_request(self, request):
        """Internal only; does not authenticate wire identities. Use trusted host fields."""
        _need(type(request) is dict)
        bound = _BoundRequest(request)
        bound.registry = self
        return bound

    def authorize(self, grant, request, now) -> bool:
        try:
            _time(now)
            supplied = _payload(grant)
            _need(type(request) is dict and set(request) ==
                  {"owner", "actor", "task", "project", "revision", "operation", "path"})
            r = dict(request)
            for k in ("owner", "actor", "task", "project"):
                _id(r[k])
            _op(r["operation"])
            _path(r["path"])
            _need(type(r["revision"]) is str and re.fullmatch("[0-9a-f]{64}", r["revision"]))
            candidate = json.loads(supplied)
            _need(candidate["owner"] == self._owner and now < candidate["expires"] and
                  all(r[k] == candidate[k] for k in ("owner", "actor", "task", "project", "revision")))
            _need(r["operation"] in candidate["operations"] and r["path"] in candidate["paths"])
            with self._tx() as db:
                role, g = self._active(db, r["task"], r["project"], now, supplied)
                if role == "secondary":
                    p = self._primary(db, r["task"], now)
                    _need(p["actor"] == g["actor"] and p["project"] != g["project"] and
                          g["operations"] == ["read"] and g["expires"] <= p["expires"])
                else:
                    _need(role == "primary")
                _need(self._gate(g, r, now) is True)
            return True
        except Exception:
            return False

    def inspect_reference(self, project, actor, task, operation, path, now):
        with self._tx() as db:
            role, grant, manifest = self._active(db, _id(task), _id(project), _time(now),
                                                include_manifest=True)
            primary = self._primary(db, task, now)
            _need(role == 'secondary' and grant['actor'] == _id(actor) == primary['actor']
                  and grant['expires'] <= primary['expires'] and project != primary['project']
                  and operation == 'read' and grant['operations'] == ['read'] and path in grant['paths'])
            request = {key: grant[key] for key in ('owner', 'actor', 'task', 'project', 'revision')}
            request.update(operation=operation, path=path)
            return grant, request, manifest[path]

    def review_source(self, project, actor, task, path):
        # Local owner review only. No worker authority or host file writes.
        import time
        with self._tx() as db:
            role, grant, manifest = self._active(db, _id(task), _id(project), int(time.time()),
                                                include_manifest=True)
            _need(role == 'primary' and _id(actor) == grant['actor'] and path in grant['paths']
                  and {'read','write'} <= set(grant['operations']))
            root, dev, ino = db.execute('SELECT root,dev,ino FROM projects WHERE alias=?', (project,)).fetchone()
            with _directory(root) as fd:
                info = os.fstat(fd)
                _need((str(info.st_dev), str(info.st_ino)) == (dev, ino))
                data = _read(fd, path, 65536)
            _need(_sha(data) == manifest[path] and int(time.time()) < grant['expires'])
            return grant, data

    def inspect_primary(self, project, actor, task, operation, path, now):
        """Owner preview only. Never substitutes for authorize or a worker fence."""
        with self._tx() as db:
            role, grant, manifest = self._active(db, _id(task), _id(project), _time(now),
                                                 include_manifest=True)
            _need(role == 'primary' and _id(actor) == grant['actor'])
            _need(operation in grant['operations'] and path in grant['paths'])
            request = {key: grant[key] for key in ('owner', 'actor', 'task', 'project', 'revision')}
            request.update(operation=operation, path=path)
            return grant, request, manifest[path]