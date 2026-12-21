"""Canonical Darwin paths, including the /tmp alias and names with spaces."""
import os
from pathlib import Path


def canonical(path, *, must_exist=False):
    path = Path(path)
    if not path.is_absolute() or path == Path('/'):
        raise ValueError('absolute path required')
    if path.is_symlink():
        raise ValueError('symlink path rejected')
    if path.exists() or must_exist:
        resolved = path.resolve(strict=True)
    else:
        # A first-time home may sit under parents that do not exist yet,
        # such as a fresh HOME without Library/Application Support.
        missing = []
        ancestor = path
        while not ancestor.exists():
            if ancestor == ancestor.parent:
                raise ValueError('absolute path required')
            missing.append(ancestor.name)
            ancestor = ancestor.parent
        if ancestor.is_symlink():
            raise ValueError('symlink path rejected')
        resolved = ancestor.resolve(strict=True)
        for name in reversed(missing):
            resolved = resolved / name
    if resolved.is_symlink():
        raise ValueError('symlink path rejected')
    return resolved


def private_dir(path):
    resolved = canonical(path, must_exist=True)
    info = resolved.stat()
    if not resolved.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('private directory required')
    return resolved
