"""Opt-in, byte-only snapshots of an already isolated regular-file tree (POSIX).

All fds and authority come from the trusted owner-side Host, never from a task,
model, repository or receipt stored alongside source. No shell, network or cwd.
"""
from __future__ import annotations

from contextlib import contextmanager, AbstractContextManager
from dataclasses import dataclass
import hashlib
import json
import os
import re
import stat
from typing import Iterator, Protocol


MAX_FILE = 1 << 20
MAX_TOTAL = 8 << 20
MAX_FILES = 256
MAX_DEPTH = 12
MAX_DIFF = 8 << 20


class Denied(ValueError):
    """Fixed diagnostics only; never include raw input, paths or OS exception text."""


@dataclass(frozen=True, slots=True)
class Scope:
    owner: str
    actor: str
    project: str
    task: str
    revision: str


@dataclass(frozen=True, slots=True)
class View:
    source_fd: int                 # frozen, sanitized, disposable clean copy
    baseline: dict[str, str]       # owner-side registry value
    destination_fd: int | None = None  # private dedicated disposable slot
    candidate_fd: int | None = None    # separate frozen copy (diff only)
    candidate: dict[str, str] | None = None


class Host(Protocol):
    def lease(self, scope: Scope, operation: str) -> AbstractContextManager[View]:
        """Hold an exclusive host isolation/authority lease through publication.

        Certify fd provenance/disjointness from ALL originals, freeze editors,
        exclude mount aliases and other writers. Check persistent revocation on
        admission; serialize revocation/expiry with the commit decision. Refuse
        if those controls are unavailable. Do not suppress exceptions.
        """
        ...

    def permits(self, scope: Scope, access: str, path: str) -> bool:
        """Check exact task grant against current authoritative state, UTC time."""
        ...

    def safe_bytes(self, data: bytes) -> bool: ...

    def tests_passed(self, scope: Scope, source: str, candidate: str) -> bool:
        """Independently verified passing protected tests on exact normalized trees."""
        ...


@dataclass(frozen=True, slots=True)
class Snapshot:
    scope: Scope
    rows: tuple[tuple[str, bytes], ...]


@dataclass(frozen=True, slots=True)
class Difference:
    data: bytes
    sha256: str


def _need(condition: bool, why: str) -> None:
    if not condition:
        raise Denied(why)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(s: object) -> bool:
    return type(s) is str and re.fullmatch(r"[a-f0-9]{64}", s) is not None


def _scope(s: Scope) -> None:
    _need(type(s) is Scope and _digest(s.revision), "invalid scope")
    _need(all(type(x) is str and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,95}", x)
              for x in (s.owner, s.actor, s.project, s.task)), "invalid identity")


def _component(part: str) -> bool:
    # Frozen base/policy.py exclusions, restricted further to ASCII components.
    q = part.casefold()
    if q in {"__pycache__", "node_modules", "credentials", "secrets", "auth",
             "endpoint.private", "id_rsa", "id_dsa", "id_ed25519", "id_ecdsa",
             "wallet.dat", "cookies", "cookies.txt", "cookies.json", "tdata"}:
        return False
    if q.startswith(("credentials.", "secrets.", "id_rsa.", "id_ed25519.")) or ".session." in q:
        return False
    if q.endswith((".pem", ".key", ".sqlite", ".sqlite3", ".db", ".pfx", ".p12",
                   ".session", ".secret", ".token", ".keystore", ".jks", ".kdbx",
                   ".session-journal", ".session-wal", ".session-shm")):
        return False
    return re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", part) is not None


def _path(p: str) -> bool:
    if type(p) is not str or len(p) > 512:
        return False
    parts = p.split("/")
    return len(parts) <= MAX_DEPTH and all(_component(part) for part in parts)


def _manifest(m: dict[str, str] | None, empty: bool = False) -> dict[str, str]:
    _need(type(m) is dict and (0 if empty else 1) <= len(m) <= MAX_FILES, "manifest bounds")
    result = m.copy()
    _need(all(_path(k) and _digest(v) for k, v in result.items()), "invalid manifest")
    folded: dict[str, str] = {}
    for path in result:
        bits = path.split("/")
        for i in range(1, len(bits) + 1):
            prefix = "/".join(bits[:i])
            _need(folded.setdefault(prefix.casefold(), prefix) == prefix, "path collision")
            _need(i == len(bits) or prefix not in result, "path collision")
    return result


@contextmanager
def _boundary() -> Iterator[None]:
    try:
        _need(os.name == "posix" and hasattr(os, "O_NOFOLLOW")
              and hasattr(os, "O_DIRECTORY"), "unsupported filesystem")
        yield
    except Exception:
        raise Denied("snapshot control or filesystem unavailable") from None


def _df() -> int:
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK


@contextmanager
def _child(parent: int, name: str) -> Iterator[int]:
    fd = os.open(name, _df(), dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _identity(s: os.stat_result) -> tuple[int, int]:
    return s.st_dev, s.st_ino


def _sig(s: os.stat_result) -> tuple[int, ...]:
    return (*_identity(s), s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _root(fd: int | None) -> os.stat_result:
    _need(type(fd) is int and fd >= 0, "missing directory capability")
    s = os.fstat(fd)
    _need(stat.S_ISDIR(s.st_mode), "invalid directory capability")
    return s


def _ancestors(fd: int) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    cur = os.dup(fd)
    try:
        for _ in range(256):
            old = _identity(os.fstat(cur))
            _need(old not in result, "ambiguous directory topology")
            result.add(old)
            par = os.open("..", _df(), dir_fd=cur)
            os.close(cur)
            cur = par
            if _identity(os.fstat(cur)) == old:
                return result
        raise Denied("directory depth exceeds limit")
    finally:
        os.close(cur)


def _separate(a: int, b: int | None) -> None:
    aa, bb = _identity(_root(a)), _identity(_root(b))
    _need(aa not in _ancestors(b) and bb not in _ancestors(a), "overlapping directories")


def _safe(host: Host, data: bytes) -> None:
    # UTF-8 only; preserve exact CR/LF and final-newline boundaries. Refuse
    # nonprinting characters other than normal source line/tab separators.
    text = data.decode("utf-8")
    _need(all(c in "\t\r\n" or c.isprintable() for c in text), "non-text input")
    _need(host.safe_bytes(data) is True, "content screening denied")


def _allow(host: Host, scope: Scope, access: str, paths) -> None:
    for p in paths:
        _need(host.permits(scope, access, p) is True, "permission denied")
        _safe(host, p.encode("ascii"))


def _tree(fd: int, manifest: dict[str, str], host: Host, *, private: bool = False) -> dict[str, bytes]:
    dev = _root(fd).st_dev
    children: dict[str, set[str]] = {"": set()}
    for p in manifest:
        parent = ""
        for part in p.split("/"):
            children.setdefault(parent, set()).add(part)
            parent = (parent + "/" + part).lstrip("/")
    total = 0
    out: dict[str, bytes] = {}

    def walk(directory: int, prefix: str) -> None:
        nonlocal total
        before = os.fstat(directory)
        if private:
            _need(before.st_uid == os.geteuid() and stat.S_IMODE(before.st_mode) == 0o700,
                  "unexpected restore directory mode")
        expected = children[prefix]
        seen: set[str] = set()
        # Open "." instead of dup: scandir must not share a caller's directory offset.
        with _child(directory, ".") as fresh, os.scandir(fresh) as names:
            for ent in names:
                n = ent.name
                _need(n in expected and n not in seen, "unexpected tree entry")
                seen.add(n)
                p = (prefix + "/" + n).lstrip("/")
                st = os.stat(n, dir_fd=directory, follow_symlinks=False)
                _need(st.st_dev == dev, "filesystem crossing")
                if p not in manifest:
                    _need(stat.S_ISDIR(st.st_mode), "invalid directory")
                    with _child(directory, n) as sub:
                        _need(_sig(os.fstat(sub)) == _sig(st), "directory changed")
                        walk(sub, p)
                else:
                    _need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1
                          and not (st.st_mode & 0o7000), "invalid regular file")
                    if private:
                        _need(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o600,
                              "unexpected restore file mode")
                    _need(st.st_size <= min(MAX_FILE, MAX_TOTAL - total), "size limit")
                    file_fd = os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                      dir_fd=directory)
                    with os.fdopen(file_fd, "rb") as f:
                        _need(_sig(os.fstat(file_fd)) == _sig(st), "file changed")
                        data = f.read(st.st_size + 1)
                        _need(len(data) == st.st_size and _sig(os.fstat(file_fd)) == _sig(st),
                              "file changed")
                    _need(_sha(data) == manifest[p], "manifest drift")
                    _safe(host, data)
                    total += len(data)
                    out[p] = data
                final = os.stat(n, dir_fd=directory, follow_symlinks=False)
                _need(_sig(final) == _sig(st), "tree changed")
        _need(seen == expected and _sig(os.fstat(directory)) == _sig(before), "tree drift")

    walk(fd, "")
    return out


def _base(host: Host, scope: Scope, v: View) -> tuple[dict[str, str], dict[str, bytes]]:
    _need(type(v) is View, "unverified view")
    m = _manifest(v.baseline)
    _need(_sha(_json(m)) == scope.revision, "base revision mismatch")
    _allow(host, scope, "read", m)
    return m, _tree(v.source_fd, m, host)


def _rows(data: dict[str, bytes]) -> tuple[tuple[str, bytes], ...]:
    return tuple(sorted(data.items()))


def _bound(snap: Snapshot, scope: Scope, current: dict[str, bytes]) -> None:
    _need(type(snap) is Snapshot and type(snap.scope) is Scope and snap.scope == scope
          and type(snap.rows) is tuple and len(snap.rows) == len(current), "foreign snapshot")
    for row, expected in zip(snap.rows, _rows(current), strict=True):
        _need(type(row) is tuple and len(row) == 2 and type(row[0]) is str
              and type(row[1]) is bytes and row == expected, "snapshot drift")


def capture(host: Host, scope: Scope) -> Snapshot:
    with _boundary():
        _scope(scope)
        with host.lease(scope, "capture") as v:
            m, current = _base(host, scope, v)
            _allow(host, scope, "read", m)
            return Snapshot(scope, _rows(current))
    raise Denied("incomplete capture")


def _slot(v: View) -> int:
    d = v.destination_fd
    _separate(v.source_fd, d)
    s = _root(d)
    _need(s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o700, "unsafe restore slot")
    return d


def _layout(d: int, required: tuple[str, ...]) -> None:
    found = set()
    with _child(d, ".") as fresh, os.scandir(fresh) as it:
        for item in it:
            _need(item.name in required and item.name not in found, "slot occupied or interrupted")
            found.add(item.name)
    _need(found == set(required), "incomplete restore slot")


def _put(directory: int, bits: list[str], data: bytes) -> None:
    name = bits[0]
    if len(bits) == 1:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as f:
            os.fchmod(fd, 0o600)
            f.write(data)
            f.flush()
            os.fsync(fd)
    else:
        try:
            os.mkdir(name, 0o700, dir_fd=directory)
        except FileExistsError:
            pass
        with _child(directory, name) as sub:
            _put(sub, bits[1:], data)
            os.fsync(sub)
    os.fsync(directory)


def restore(host: Host, scope: Scope, snap: Snapshot) -> str:
    """Atomically publish into a NEW empty trusted slot, never over a working tree.

    No automatic cleanup/retry on interruption. A dirty slot is quarantined.
    A reader must use read_restored, never consume a directory by existence.
    """
    with _boundary():
        _scope(scope)
        with host.lease(scope, "restore") as v:
            m, current = _base(host, scope, v)
            _bound(snap, scope, current)
            d = _slot(v)
            _layout(d, ())
            _allow(host, scope, "write", m)
            os.mkdir(".restoring", 0o700, dir_fd=d)
            os.fsync(d)
            os.mkdir(".staging", 0o700, dir_fd=d)
            with _child(d, ".staging") as stage:
                for p, data in current.items():
                    _put(stage, p.split("/"), data)
                _tree(stage, m, host, private=True)
                os.fsync(stage)
            os.fsync(d)
            _layout(d, (".restoring", ".staging"))
            _allow(host, scope, "read", m)
            _allow(host, scope, "write", m)
            # Exclusive host lease is a REQUIRED precondition for absent target.
            os.rename(".staging", "workspace", src_dir_fd=d, dst_dir_fd=d)
            os.fsync(d)
            os.rmdir(".restoring", dir_fd=d)
            os.fsync(d)
            return scope.revision
    raise Denied("incomplete restore")


def read_restored(host: Host, scope: Scope) -> Snapshot:
    with _boundary():
        _scope(scope)
        with host.lease(scope, "read_restored") as v:
            m, _ = _base(host, scope, v)
            d = _slot(v)
            _layout(d, ("workspace",))
            with _child(d, "workspace") as recovered:
                content = _tree(recovered, m, host, private=True)
            os.fsync(d)
            _allow(host, scope, "read", m)
            return Snapshot(scope, _rows(content))
    raise Denied("incomplete restore")


def sanitized_diff(host: Host, scope: Scope, snap: Snapshot) -> Difference:
    """Canonical JSON edit records with exact before/after UTF-8, bound to tests.

    This data is NOT instructions, a patch application API or an approval.
    """
    with _boundary():
        _scope(scope)
        with host.lease(scope, "diff") as v:
            m, old = _base(host, scope, v)
            _bound(snap, scope, old)
            cm = _manifest(v.candidate, empty=True)
            _separate(v.source_fd, v.candidate_fd)
            _allow(host, scope, "read", cm)
            changed = sorted(p for p in old.keys() | cm.keys() if m.get(p) != cm.get(p))
            _allow(host, scope, "write", changed)
            cand = _sha(_json(cm))
            _need(host.tests_passed(scope, scope.revision, cand) is True, "unverified tests")
            new = _tree(v.candidate_fd, cm, host)
            rows = []
            size = 0
            for p in changed:
                row = {"path": p, "before_sha256": m.get(p), "after_sha256": cm.get(p),
                       "before": old[p].decode("utf-8") if p in old else None,
                       "after": new[p].decode("utf-8") if p in new else None}
                size += len(_json(row)) + 1
                _need(size <= MAX_DIFF, "diff exceeds limit")
                rows.append(row)
            data = _json({"version": 1, "source": scope.revision, "candidate": cand,
                          "changes": rows})
            _need(len(data) <= MAX_DIFF, "diff exceeds limit")
            _safe(host, data)
            _allow(host, scope, "read", m.keys() | cm.keys())
            _allow(host, scope, "write", changed)
            _need(host.tests_passed(scope, scope.revision, cand) is True, "unverified tests")
            return Difference(data, _sha(data))
    raise Denied("incomplete diff")
