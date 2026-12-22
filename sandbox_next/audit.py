"""Local POSIX owner-side activity journal and conservative UTF-8 preflight.

The caller supplies a trusted, isolated directory descriptor and host measurements.
No log record contains arbitrary strings, paths, command arguments or source text.
This module is not a permission grant, DLP proof, or a sink for child telemetry.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
import stat
import unicodedata
from typing import Iterator

try:
    import fcntl
except ImportError:  # no emulation of locking on unsupported platforms
    fcntl = None

MAX_BYTES = 256 * 1024
MAX_LINE = 16 * 1024
MAX_RECORD = 512
MAX_SEGMENTS = 1024
MAX_INT = (1 << 53) - 1
_CHANNELS = frozenset(("input", "history", "diagnostic", "error", "patch"))
_OPS = frozenset(("read", "write", "check", "snapshot", "restore", "diff",
                  "stop", "permission", *("scan_" + k for k in _CHANNELS)))
_OUTCOMES = frozenset(("allow", "deny", "fail", "complete"))
_USAGE = frozenset(("wall_ms", "cpu_ms", "peak_rss_bytes", "read_bytes", "written_bytes"))
_FIELDS = frozenset(("v", "seq", "utc", "task_ref", "operation", "outcome", "usage"))
_NAME = re.compile(r"[0-9]{16}\.jsonl")
# Frozen preflight categories, extended with cookie jars, escaped and non-text input.
_RULES = tuple(re.compile(expr, re.I | re.M | re.ASCII) for expr in (
    r"-----BEGIN[ -](?:[A-Z0-9 -]{0,40})PRIVATE KEY|openssh-key-v1|PuTTY-User-Key-File",
    r"\b(?:gh[pousr]_[\w-]{12,}|github_pat_[\w-]{12,}|xox[bpors]-[\w-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"sk-(?:proj-|svcacct-|admin-)?[\w-]{12,}|sk_(?:live|test)_[\w-]{8,}|AIza[\w-]{30,}|ya29\.[\w.-]{8,})",
    r"\b(?:bearer|basic)\s+[A-Za-z0-9+/=_.-]{4,}|\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    r"\b[\w-]{0,64}(?:api[_-]?key|access[_-]?key|password|passwd|pwd|token|secret|"
    r"api[_-]?hash|wallet[_-]?key|private[_-]?key|session(?:[_-]?(?:id|key|string))?|"
    r"authorization|cookie[s]?|mnemonic|seed[_ -]?phrase|recovery[_ -]?words)"
    r"""["']?\s*[:=]""",
    r"\b(?:set-cookie|cookie|authorization|proxy-authorization|x-api-key)\s*:",
    r"(?:Netscape HTTP Cookie File|\#HttpOnly_|(?:^|\n)[^\n\t ]+\t(?:TRUE|FALSE)\t/)",
    r"://[^/@\s]{0,256}:[^/\s@]{1,256}@|\b[0-9]{6,12}:[\w-]{30,}|\bStringSession\s*\(",
    r"\b(?:xprv[1-9A-HJ-NP-Za-km-z]{60,}|0x[0-9a-f]{64}|(?:ssh-rsa|ssh-ed25519)\s+AAAA)",
    r"(?<![\w+/=-])[\w+/=-]{48,}(?![\w+/=-])",
    r"^ *[a-z]{2,8}(?: +[a-z]{2,8}){11}(?:(?: +[a-z]{2,8}){3}){0,4} *$",
    r"""(?:^|[\s"'/\\])(?:\.env(?:\.\w+)?|\.netrc|\.ssh|\.aws|id_rsa|id_ed25519|wallet\.dat)(?:$|[\s"'/\\])""",
    r"(?:/home/|/Users/|[A-Z]:\\Users\\)[^/\\\s]+|[\w.%+-]{1,64}@[\w.-]{1,253}\.[A-Z]{2,63}",
    r"""\\(?:u[0-9a-f]{4}|U[0-9a-f]{8}|x[0-9a-f]{2}|[0-7]{3})|%[0-9a-f]{2}""",
))


def safe_bytes(data: bytes) -> bool:
    """Reject missing, opaque, oversized or suspicious text. No findings or raw echo."""
    if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
        return False
    if data.startswith((b"%PDF-", b"GIF87a", b"GIF89a", b"MZ", b"SQLite format 3", b"PK\x03\x04")):
        return False
    try:
        text = data.decode("utf-8", "strict")
    except UnicodeError:
        return False
    if any(c not in "\r\n\t" and unicodedata.category(c)[0] == "C" for c in text):
        return False
    if "\u2028" in text or "\u2029" in text:
        return False
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if len(text) > MAX_BYTES or any(len(line) > MAX_LINE for line in lines):
        return False
    def clean(view: str) -> bool:
        return not any(p.search(view) for p in _RULES)
    if not clean(text):
        return False
    # Inspect old/new payload independently; prefixed hunk lines can otherwise hide
    # line-anchored and multiline matches. Reject, don't redact and then forward.
    if any(line.startswith(("+", "-", " ")) for line in lines):
        for omit in ("+", "-"):
            parts = (line[1:] if line[:1] in ("+", "-", " ") else line
                     for line in lines if not line.startswith(omit))
            if not clean("\n".join(parts)):
                return False
    return True


class AuditDenied(ValueError):
    """Fixed public message, including for filesystem errors; no raw cause in output."""


def _require(condition: bool) -> None:
    if not condition:
        raise AuditDenied("audit refused")


def _number(value: object, low: int = 0, high: int = MAX_INT) -> bool:
    return type(value) is int and low <= value <= high


def _enum(value: object, allowed: frozenset) -> bool:
    return type(value) is str and value in allowed


def _keys(value: object, keys: frozenset) -> bool:
    return (type(value) is dict and len(value) == len(keys)
            and all(type(k) is str for k in value) and value.keys() == keys)


def _line(rec: dict) -> bytes:
    _require(_keys(rec, _FIELDS) and _number(rec["v"], 1, 1)
             and _number(rec["seq"], 1) and _number(rec["utc"]) and _number(rec["task_ref"], 1)
             and _enum(rec["operation"], _OPS) and _enum(rec["outcome"], _OUTCOMES))
    _require(_keys(rec["usage"], _USAGE) and all(_number(v) for v in rec["usage"].values()))
    _require(not rec["operation"].startswith("scan_") or rec["outcome"] in ("allow", "deny"))
    raw = json.dumps(rec, sort_keys=True, ensure_ascii=False, allow_nan=False,
                     separators=(",", ":")).encode("utf-8") + b"\n"
    _require(len(raw) <= MAX_RECORD)
    return raw


class ActivityLog:
    """One dedicated mode-0700 directory on a trusted local POSIX filesystem.

    owner_fd is borrowed, must remain open and must not be reassigned. One immutable
    JSONL segment per event; concatenate in lexical order. Only whole oldest segments
    expire. Retention bounds apply across cooperating processes with identical limits.
    """
    def __init__(self, owner_fd: int, *, keep: int = 256, age_seconds: int = 7 * 86400):
        _require(fcntl is not None and _number(owner_fd) and _number(keep, 1, MAX_SEGMENTS)
                 and _number(age_seconds, 1, 365 * 86400))
        self._fd, self._keep, self._age = owner_fd, keep, age_seconds

    @contextmanager
    def _locked(self) -> Iterator[int]:
        try:
            # Fresh open description: even concurrent calls on one instance contend.
            flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(".", flags, dir_fd=self._fd)
            try:
                st = os.fstat(fd)
                _require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
                         and stat.S_IMODE(st.st_mode) == 0o700 and st.st_nlink > 0)
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield fd
            finally:
                os.close(fd)
        except (OSError, AttributeError, NotImplementedError, OverflowError):
            raise AuditDenied("audit unavailable") from None

    def _load(self, fd: int, now: int) -> list:
        _require(_number(now))
        names = []
        with os.scandir(fd) as entries:
            for entry in entries:
                _require(len(names) < self._keep and _NAME.fullmatch(entry.name) is not None)
                names.append(entry.name)
        rows = []
        for name in sorted(names):
            meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
            _require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
                     and meta.st_uid == os.geteuid() and stat.S_IMODE(meta.st_mode) == 0o600
                     and 0 < meta.st_size <= MAX_RECORD)
            rf = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
            try:
                _require(os.path.samestat(meta, os.fstat(rf)))
                raw = os.read(rf, MAX_RECORD + 1)
                _require(len(raw) == meta.st_size and not os.read(rf, 1))
            finally:
                os.close(rf)
            try:
                rec = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):
                raise AuditDenied("audit refused") from None
            # Re-encoding rejects repeated keys, noncanonical whitespace and partial writes.
            _require(_line(rec) == raw and rec["seq"] == int(name[:16]) and rec["utc"] <= now)
            if rows:
                _require(rec["seq"] == rows[-1][1]["seq"] + 1 and rec["utc"] >= rows[-1][1]["utc"])
            rows.append((name, rec))
        return rows

    def _retire(self, fd: int, rows: list, now: int, reserve: int) -> list:
        count = 0
        for name, rec in rows:
            if len(rows) - count + reserve <= self._keep and now - rec["utc"] < self._age:
                break
            os.unlink(name, dir_fd=fd)
            count += 1
        if count:
            os.fsync(fd)
        return rows[count:]

    def events(self, *, now: int) -> tuple[dict, ...]:
        """Owner-only ordered snapshot. Also performs age retention on read/tick."""
        with self._locked() as fd:
            rows = self._retire(fd, self._load(fd, now), now, 0)
            return tuple(rec for _, rec in rows)

    def record(self, *, now: int, task_ref: int, operation: str, outcome: str, usage: dict) -> None:
        """Trusted control plane only. An unknown/failed write must stop the action."""
        _require(_keys(usage, _USAGE))
        rec = dict(v=1, seq=1, utc=now, task_ref=task_ref, operation=operation,
                   outcome=outcome, usage=dict(usage))
        _line(rec)  # Reject bad caller input before any expiration or filesystem change.
        with self._locked() as fd:
            rows = self._load(fd, now)
            if rows:
                rec["seq"] = rows[-1][1]["seq"] + 1
            raw = _line(rec)
            self._retire(fd, rows, now, 1)
            name = "%016d.jsonl" % rec["seq"]
            wf = os.open(name, os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_WRONLY |
                         os.O_CLOEXEC | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                os.fchmod(wf, 0o600)
                _require(os.write(wf, raw) == len(raw))
                os.fsync(wf)
            finally:
                os.close(wf)
            os.fsync(fd)

    def screen(self, channel: str, data: bytes, *, now: int, task_ref: int, usage: dict) -> bool:
        """Host supplies channel, counters, clock and opaque numeric reference, never child."""
        _require(_enum(channel, _CHANNELS))
        ok = safe_bytes(data)
        self.record(now=now, task_ref=task_ref, operation="scan_" + channel,
                    outcome="allow" if ok else "deny", usage=usage)
        return ok
