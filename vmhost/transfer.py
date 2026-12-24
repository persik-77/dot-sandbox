"""Bounded byte-for-byte copies between host and guest. No shared folders."""
import io
import os
from pathlib import Path, PurePosixPath
import re
import tarfile

from . import VMError

LIMIT = 64 * 1024 * 1024
MEMBERS = 4096
_RESERVED = re.compile(r'(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?', re.I)


def relative(name):
    """Accept only names that mean the same file on Linux, macOS and Windows."""
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or str(path) != name
            or any(p == '..' or p[-1] in '. ' or re.search(r'[\x00-\x1f<>:"\\|?*]', p)
                   or _RESERVED.fullmatch(p) for p in path.parts)):
        raise VMError('unsafe_path', 'Refusing a file name that is unsafe on this host: ' + ascii(name))
    return path


def pack(files):
    """Build a deterministic tar from (name, bytes, executable) entries."""
    stream, seen, total = io.BytesIO(), set(), 0
    with tarfile.open(fileobj=stream, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for name, data, executable in files:
            relative(name)
            total += len(data)
            if name.casefold() in seen or len(seen) >= MEMBERS or total > LIMIT:
                raise VMError('transfer', 'Duplicate file names, or too many or too large files')
            seen.add(name.casefold())
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if executable else 0o644
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def unpack(payload, target):
    """Create target from an untrusted guest archive of regular files only."""
    if len(payload) > 2 * LIMIT:
        raise VMError('transfer', 'The VM returned too much data')
    files, seen, total = [], set(), 0
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as archive:
            for info in archive:
                if info.isdir():
                    continue
                name = info.name.removeprefix('./')
                relative(name)
                total += info.size
                if (not info.isreg() or name.casefold() in seen
                        or len(seen) >= MEMBERS or total > LIMIT):
                    raise VMError('transfer', 'The VM returned an unexpected file')
                seen.add(name.casefold())
                files.append((name, archive.extractfile(info).read()))
    except tarfile.TarError:
        raise VMError('transfer', 'The VM returned an incomplete archive') from None
    if not files:
        raise VMError('transfer', 'The VM returned no files')
    target = Path(target)
    target.mkdir(mode=0o700)
    for name, data in files:
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0)
        with os.fdopen(os.open(path, flags, 0o600), 'wb') as f:
            f.write(data)
    return [name for name, _ in files]
