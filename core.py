"""Trusted host utilities. No imports from a project or disposable checkout."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
ARCHES = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}

# Also part of the fixed Core digest. Recovery must not load the environment
# builder, its CLI imports or a possibly damaged profile manifest to list it.
RECIPE_FILES = ('Dockerfile','requirements.lock','requirements-test.lock','profiles/manifest.json',
                'examples/profile-smoke.py','.dockerignore','LICENSE','NOTICE','profiles/package.json',
                'examples/fullstack/api.py','examples/fullstack/test_api.py',
                *(f'examples/{example}/{file}' for example in ('react','fullstack')
                  for file in ('package.json','index.html','src/main.jsx')))


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("Use a lowercase name with digits and hyphens")
    return value


def private(path):
    path = Path(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("Expected a private owner-only directory")
    return path


def state_root():
    path = Path(os.environ.get("DOT_HOME", Path.home() / ".local/state/dot-sandbox"))
    if not path.is_absolute():
        raise ValueError("DOT_HOME must be absolute")
    return private(path)


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(value, out, sort_keys=True, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
            out.seek(0)
            json.load(out)  # Reject a malformed or incomplete write before replacing the old record.
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def bounded_read(path, limit, *, owner=None, private_file=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        s = os.fstat(stream.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > limit
                or owner is not None and s.st_uid != owner
                or private_file and s.st_mode & 0o077):
            raise ValueError("Unsafe local file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Local file exceeds the size limit")
        return data


@contextlib.contextmanager
def locked(path, *, wait=True):
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as lock:
        s = os.fstat(lock.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1 or s.st_mode & 0o077:
            raise ValueError("Unsafe local lock")
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
