"""Trusted host utilities. No imports from a project or disposable checkout."""
import contextlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

if sys.platform == "win32":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows.posix_compat import install as _win_install
    _win_install()
import fcntl

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
ARCHES = {"amd64": "amd64", "x86_64": "amd64", "AMD64": "amd64", "arm64": "arm64", "aarch64": "arm64"}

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
    if sys.platform == "win32":
        # Creating the directory first applies the inherited ACL, which
        # ensure_private_dir must refuse to rewrite. Create it private.
        from windows.win_os import ensure_private_dir
        return ensure_private_dir(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("Expected a private owner-only directory")
    return path


def state_root():
    path = Path(os.environ['DOT_HOME']) if 'DOT_HOME' in os.environ else Path.home() / '.local/state/dot-sandbox'
    if not path.is_absolute():
        raise ValueError("DOT_HOME must be absolute")
    return private(path)


def atomic_json(path, value):
    out = tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8", dir=path.parent, delete=False)
    tmp = Path(out.name)
    try:
        with out:
            json.dump(value, out, sort_keys=True, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
            out.seek(0)
            json.load(out)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def bounded_read(path, limit, *, owner=None, private_file=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        s = os.fstat(stream.fileno())
        if sys.platform == "win32":
            if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > limit):
                raise ValueError("Unsafe local file")
        elif (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > limit
                or owner is not None and s.st_uid != owner
                or private_file and s.st_mode & 0o077):
            raise ValueError("Unsafe local file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Local file exceeds the size limit")
        return data


def windows_lock_path(path):
    # Windows refuses to rename a directory while a child handle is open.
    # Keep both lifecycle and foreground leases outside the movable tree.
    path = Path(path)
    if path.name not in ('provider.lock','lifecycle.lock'):
        return path
    from windows.win_os import ensure_private_dir, private_ok
    home = path.parent
    if not home.is_absolute() or home.resolve(strict=True) != home or not private_ok(home):
        raise ValueError('Unsafe provider directory')
    directory = home.with_name('.'+home.name+'.dot-locks')
    return ensure_private_dir(directory) / path.name


def windows_lock_fd(path):
    """Only a private, regular file, never a directory or a writable reopen."""
    from windows.win_os import private_ok, reject_reparse
    target = windows_lock_path(path)
    if target != Path(path) and os.path.lexists(path):
        # Never silently ignore a legacy instance holding an in-tree lock.
        previous = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(previous)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_ok(Path(path)):
                raise ValueError('Unsafe legacy lock')
            fcntl.flock(previous, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(previous)
    path = target
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError('Unsafe lock path')
    for component in path.parents:
        reject_reparse(component)
    if not private_ok(path.parent):
        raise ValueError('Unsafe lock parent')
    if os.path.lexists(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    else:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_ok(path)
                or not os.path.samestat(info, path.lstat())):
            raise ValueError('Unsafe local lock')
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def locked(path, *, wait=True):
    if sys.platform == 'win32':
        fd = windows_lock_fd(path)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            yield
        finally:
            os.close(fd)
        return
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as lock:
        s = os.fstat(lock.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1 or s.st_mode & 0o077:
            raise ValueError("Unsafe local lock")
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
