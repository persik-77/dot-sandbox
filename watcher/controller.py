"""Independent R3 and Dot 3 pilot controller (Python 3.10+, POSIX).

All authority comes from a trusted plan and injected, bounded adapters. No code,
destinations, commands, deadlines or task IDs are taken from the watched trees.
Provision a fresh, private journal ONCE with initialize_journal; never recreate a
missing journal automatically. An operator must reconcile an ambiguous outcome.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import stat
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from types import MappingProxyType, MethodType
from typing import Callable, ClassVar, Iterator, Mapping, Sequence

PROJECT = "integrate46r3"
PILOT_PROJECT = "pilot15h"
_MAX_CHALLENGE = 4096
ACTIVE_ROOTS = frozenset({"3", "4", "9"})

NOTIFY_CODES = frozenset({
    "CHECK_FAILED", "NO_ADMISSION", "NO_ISOLATION", "TIMED_OUT", "UNCERTAIN",
    "INVALID_SUBMISSION", "CHANGED", "BLOCKED", "DEADLINE",
    "DISPATCH_UNCERTAIN", "REVIEW_UNCERTAIN", "ACCESS_ERROR",
})
_REVIEW_HOLD = frozenset({
    "NO_ADMISSION", "NO_ISOLATION", "TIMED_OUT", "UNCERTAIN", "INVALID_SUBMISSION",
})
_ID = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,127}")
_PART = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_MAX_FILE = 2 * 1024 * 1024
_MAX_TOTAL = 8 * 1024 * 1024
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_DIR = _READ | os.O_DIRECTORY
_READY = f"{PROJECT}:journal:1\n".encode("ascii")


@dataclass(frozen=True)
class Task:
    # Preserve the exact R3 asdict wire shape, journal seeds and approval IDs.
    project: ClassVar[str] = PROJECT
    challenge_sha256: ClassVar[str | None] = None
    root: str
    slot: int
    author: str
    expected: tuple[str, ...]  # exact manifest relative to out/files
    deadline: float            # absolute Unix timestamp (UTC)
    timeout: float             # seconds since first observed START
    next_id: str | None = None
    cards: tuple[str, ...] = ()  # exact manifest relative to out/cards, if any


@dataclass(frozen=True, kw_only=True)
class PilotTask(Task):
    """Only this exact additional type may bind the new Dot 3 exercise."""

    project: str = PILOT_PROJECT
    challenge_sha256: str | None = None


def _valid_scope(task: object) -> bool:
    if type(task) is Task:
        return (type(task.project) is str and task.project == PROJECT
                and task.challenge_sha256 is None)
    return (type(task) is PilotTask
            and type(task.project) is str and task.project == PILOT_PROJECT
            and type(task.root) is str and task.root == "3"
            and type(task.slot) is int and task.slot in (1, 2)
            and (task.next_id is None) == (task.slot == 2)
            and type(task.expected) is tuple and task.expected == ("watcher/result.txt",)
            and type(task.cards) is tuple and not task.cards
            and type(task.challenge_sha256) is str
            and re.fullmatch(r"[a-f0-9]{64}", task.challenge_sha256) is not None)


@dataclass(frozen=True)
class _Dispatch:
    """An additional restriction, never a capability or a substitute for PASS."""
    task: Task
    key: str
    digest: str
    deadline: float
    cutoff: float
    valid: Callable[[], bool]


# Runner.dispatch is deliberately still bool-only and consumes PASS once.
# SQLiteCoordinator captures this synchronous scope before starting its worker.
_DISPATCH: ContextVar[_Dispatch | None] = ContextVar("watcher_dispatch", default=None)


@dataclass(frozen=True)
class Submission:
    task: Task
    digest: str
    files: Mapping[str, bytes]
    remaining: float | None = None  # seconds left at the review boundary


@dataclass(frozen=True)
class Review:
    status: str
    code: str = ""


@dataclass(frozen=True)
class Event:
    root: str
    slot: int
    status: str
    code: str = ""
    key: str = ""


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot_digest(files: Mapping[str, bytes]) -> str:
    """Canonical commitment to relative names AND exact file bytes."""
    return _sha(_json([[name, _sha(files[name])] for name in sorted(files)]))


def _number(value: object) -> bool:
    try:
        return type(value) in (float, int) and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def _path(value: Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError("an explicit path is required")
    path = Path(value)
    if (path.anchor != "/" or path == path.parent or ".." in path.parts
            or "\0" in str(path)
            or any(re.fullmatch(r"(?:dot[-_]?)?lab[0-9]*", p, re.I) for p in path.parts)):
        raise ValueError("use an absolute, non-root path outside Lab")
    return path


def _manifest(names: tuple[str, ...]) -> None:
    if type(names) is not tuple or len(names) > 256:
        raise ValueError("a bounded tuple of paths is required")
    files, dirs = set(), set()
    for name in names:
        if type(name) is not str:
            raise ValueError("invalid file name")
        parts = name.split("/")
        if len(parts) > 8 or any(p in (".", "..") or not _PART.fullmatch(p) for p in parts):
            raise ValueError("unsafe file name")
        if name in files:
            raise ValueError("duplicate file name")
        files.add(name)
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    if files & dirs:
        raise ValueError("file is also a directory")


def validate_plan(journal: Path, roots: Mapping[str, Path], tasks: Sequence[Task]
                  ) -> tuple[Mapping[str, Path], tuple[Task, ...]]:
    """Validate active bindings without filesystem access.

    The external four-root configuration reserves 1 as null. It must not be
    passed here, even as a placeholder. Fixtures can use a subset of 3/4/9.
    """
    if (not isinstance(roots, Mapping) or not 1 <= len(roots) <= len(ACTIVE_ROOTS)
            or any(type(a) is not str or a not in ACTIVE_ROOTS for a in roots)):
        raise ValueError("only active roots 3, 4 and 9 are allowed")
    if not isinstance(tasks, Sequence) or not 1 <= len(tasks) <= 6 * len(roots):
        raise ValueError("expected 1..6 assignments per active root")
    paths = {alias: _path(path) for alias, path in roots.items()}
    plan = tuple(tasks)
    locations = [_path(journal), *paths.values()]
    for i, path in enumerate(locations):
        for other in locations[:i]:
            if path == other or path in other.parents or other in path.parents:
                raise ValueError("roots and journal must be disjoint")
    slots, assignments = set(), set()
    for task in plan:
        if (not _valid_scope(task) or type(task.root) is not str or task.root not in paths
                or type(task.slot) is not int or not 1 <= task.slot <= 6
                or type(task.author) is not str or not _ID.fullmatch(task.author)
                or not _number(task.deadline) or not _number(task.timeout)
                or not task.expected or (task.root, task.slot) in slots):
            raise ValueError("invalid or duplicate task")
        slots.add((task.root, task.slot))
        if task.next_id is not None:
            if (type(task.next_id) is not str or not _ID.fullmatch(task.next_id)
                    or task.next_id in assignments):
                raise ValueError("invalid or duplicate next assignment")
            assignments.add(task.next_id)
        _manifest(task.expected)
        _manifest(task.cards)
    if any(type(t) is PilotTask for t in plan):
        if (set(paths) != {"3"} or any(type(t) is not PilotTask for t in plan)
                or len({t.challenge_sha256 for t in plan}) != len(plan)):
            raise ValueError("pilot requires distinct Dot 3 challenges and no other roots")
    return MappingProxyType(paths), plan


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    """Walk even the approved root's ancestors without following a symlink."""
    # Ancestors need traversal, never listing or read access.
    walk = getattr(os, "O_PATH", os.O_RDONLY) | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open("/", walk)
    try:
        for index, name in enumerate(path.parts[1:], 1):
            flags = _DIR if index == len(path.parts) - 1 else walk
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _child(parent: int, name: str) -> Iterator[int]:
    fd = os.open(name, _DIR, dir_fd=parent)
    try:
        if os.fstat(fd).st_dev != os.fstat(parent).st_dev:
            raise ValueError("cross-device subtree")
        yield fd
    finally:
        os.close(fd)


def _identity(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _read(fd: int, limit: int) -> bytes:
    chunks = bytearray()
    while len(chunks) <= limit:
        chunk = os.read(fd, min(65536, limit + 1 - len(chunks)))
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)
    raise ValueError("file too large")


def _file(parent: int, name: str, limit: int) -> tuple[bytes, str]:
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_size > limit or before.st_dev != os.fstat(parent).st_dev):
        raise ValueError("not a bounded local regular file")
    fd = os.open(name, _READ, dir_fd=parent)
    try:
        if _identity(os.fstat(fd)) != _identity(before):
            raise ValueError("file replaced")
        content = _read(fd, limit)
        if len(content) != before.st_size or _identity(os.fstat(fd)) != _identity(before):
            raise ValueError("file changed while reading")
        return content, _sha(_json([_identity(before), _sha(content)]))
    finally:
        os.close(fd)


def _names(fd: int, limit: int) -> set[str]:
    with os.scandir(fd) as entries:
        result = set()
        for entry in entries:
            result.add(entry.name)
            if len(result) > limit:
                raise ValueError("unexpected entry")
        return result


@dataclass(frozen=True)
class _Snapshot:
    marker: str
    start: str = ""
    seal: str = ""
    submission: Submission | None = None


def _inspect(out: int, task: Task, challenge: tuple[bytes, str] | None = None) -> _Snapshot:
    """Read only fixed markers and approved paths. Extras are never opened."""
    initial = _identity(os.fstat(out))
    # Temporary test copies may exist while a task is in progress. Do not
    # enumerate these trees; require the exact clean manifest upon DONE.
    def present(name: str) -> bool:
        try:
            os.stat(name, dir_fd=out, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True

    done, blocked = present("DONE.txt"), present("BLOCKED.txt")
    if not present("START.txt"):
        if done or blocked:
            raise ValueError("terminal marker before START")
        return _Snapshot("WAITING")
    if type(task) is PilotTask:
        start, stamp = _file(out, "START.txt", _MAX_CHALLENGE)
        if challenge is None or start != challenge[0]:
            raise ValueError("START must reproduce the exact challenge bytes")
        stamp = _sha(_json([stamp, challenge[1]]))
    else:
        start, stamp = _file(out, "START.txt", 16)
        if start not in (str(task.slot).encode() + suffix for suffix in (b"", b"\n", b"\r\n")):
            raise ValueError("wrong START")
    if done and blocked:
        raise ValueError("conflicting markers")
    if blocked:
        _file(out, "BLOCKED.txt", 65536)
        return _Snapshot("BLOCKED", stamp)
    if not done:
        return _Snapshot("START", stamp)
    expected = {"START.txt", "DONE.txt", "REPORT.md", "files"}
    if task.cards:
        expected.add("cards")
    if _names(out, len(expected)) != expected:
        raise ValueError("incomplete or unexpected package")
    _, end_stamp = _file(out, "DONE.txt", 65536)
    report, report_stamp = _file(out, "REPORT.md", 262144)
    if not report.strip():
        raise ValueError("empty report")
    seals = {"START.txt": stamp, "DONE.txt": end_stamp, "REPORT.md": report_stamp}
    files: dict[str, bytes] = {}
    remaining = _MAX_TOTAL

    def walk(fd: int, prefix: str, manifest: tuple[str, ...], keep: bool) -> None:
        nonlocal remaining
        identity = _identity(os.fstat(fd))
        tree: dict[str, list[str]] = {}
        for path in manifest:
            head, _, tail = path.partition("/")
            tree.setdefault(head, []).append(tail)
        if _names(fd, len(tree)) != tree.keys():
            raise ValueError("inexact manifest")
        for name, tails in tree.items():
            path = prefix + "/" + name
            if tails == [""]:
                content, seals[path] = _file(fd, name, min(remaining, _MAX_FILE))
                remaining -= len(content)
                if keep:
                    files[path[len("files/"):]] = content
            else:
                with _child(fd, name) as child:
                    walk(child, path, tuple(tails), keep)
        if _identity(os.fstat(fd)) != identity:
            raise ValueError("directory changed while reading")
        seals[prefix] = _sha(_json(identity))

    with _child(out, "files") as folder:
        walk(folder, "files", task.expected, True)
    if task.cards:
        with _child(out, "cards") as folder:
            walk(folder, "cards", task.cards, False)
    if _identity(os.fstat(out)) != initial:
        raise ValueError("package changed while reading")
    submission = Submission(task, snapshot_digest(files), MappingProxyType(files))
    return _Snapshot("DONE", stamp, _sha(_json([initial, seals])), submission)


def _scan(root: Path, task: Task, identity: tuple[int, int]) -> _Snapshot:
    if not _valid_scope(task):
        raise ValueError("unapproved scope")
    with _directory(root) as approved:
        if _inode(os.fstat(approved)) != identity:
            raise ValueError("root replaced")
        try:
            with _child(approved, "AP100") as ap, _child(ap, task.project) as project, \
                    _child(project, str(task.slot)) as slot:
                challenge = None
                if type(task) is PilotTask:
                    challenge = _file(slot, "challenge", _MAX_CHALLENGE)
                    if not challenge[0] or _sha(challenge[0]) != task.challenge_sha256:
                        raise ValueError("challenge does not match the operator plan")
                try:
                    with _child(slot, "out") as out:
                        try:
                            package = _inspect(out, task, challenge)
                        except FileNotFoundError as exc:
                            raise ValueError("incomplete or changed submission") from exc
                except FileNotFoundError:
                    return _Snapshot("WAITING")
                if challenge is not None and _file(slot, "challenge", _MAX_CHALLENGE) != challenge:
                    raise ValueError("challenge replaced during inspection")
                return package
        except FileNotFoundError as exc:
            if type(task) is PilotTask:
                raise ValueError("unprovisioned pilot challenge") from exc
            return _Snapshot("WAITING")


def _inode(info) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _seed(root: Path, task: Task, identity: tuple[int, int]) -> str:
    return _sha(_json([task.project, 1, str(root), identity, asdict(task)]))


def _log(task: Task) -> str:
    return f"{task.root}-{task.slot}.jsonl"


@dataclass(frozen=True)
class _State:
    phase: str = "WAITING"
    first: float | None = None
    start: str = ""
    seal: str = ""
    code: str = ""
    notice: str = ""


_FENCES = ("start", "review", "dispatch", "stop", "notify")


def _intent(state: _State) -> str:
    if state.notice == "PENDING":
        return "stop"
    if state.notice == "INTENT":
        return "notify"
    return {"START": "start", "REVIEWING": "review",
            "DISPATCHING": "dispatch"}.get(state.phase, "")


def _record(prev: str, state: _State) -> tuple[str, bytes]:
    body = _json(asdict(state))
    digest = _sha(prev.encode("ascii") + b"\n" + body)
    return digest, digest.encode("ascii") + b" " + body + b"\n"


def _append(fd: int, data: bytes) -> None:
    while data:
        count = os.write(fd, data)
        if count <= 0:
            raise OSError("incomplete journal write")
        data = data[count:]
    os.fsync(fd)


def _create(folder: int, name: str, content: bytes) -> None:
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                 0o600, dir_fd=folder)
    try:
        _append(fd, content)
    finally:
        os.close(fd)


def initialize_journal(journal: Path, roots: Mapping[str, Path], tasks: Sequence[Task]) -> None:
    """Trusted, offline provisioning only. Never called by Controller or on restart."""
    paths, plan = validate_plan(journal, roots, tasks)
    target = _path(journal)
    identities = {}
    for alias in sorted({task.root for task in plan}):
        with _directory(paths[alias]) as fd:
            identities[alias] = _inode(os.fstat(fd))
    if len(set(identities.values())) != len(identities):
        raise ValueError("duplicate physical root")
    with _directory(target.parent) as parent:
        os.mkdir(target.name, 0o700, dir_fd=parent)
        with _child(parent, target.name) as folder:
            for task in plan:
                seed = _seed(paths[task.root], task, identities[task.root])
                _create(folder, _log(task), _record(seed, _State())[1])
            os.fsync(folder)
            _create(folder, "READY", _journal_tag(plan[0]))
            os.fsync(folder)
        os.fsync(parent)


def _private(info, *, directory: bool = False) -> None:
    correct = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    )
    if not correct or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("journal must be private")


def _journal_tag(task: Task) -> bytes:
    return b"pilot15h:journal:1\n" if type(task) is PilotTask else _READY


def _ready(folder: int, task: Task) -> None:
    expected = _journal_tag(task)
    _private(os.fstat(folder), directory=True)
    _private(os.stat("READY", dir_fd=folder, follow_symlinks=False))
    if _file(folder, "READY", len(expected))[0] != expected:
        raise ValueError("unprovisioned journal")


class _Ledger:
    """One append-only, fsynced, exclusively locked chain per approved slot."""

    def __init__(self, path: Path, task: Task, fd: int, seed: str):
        self.path, self.task, self.fd, self.seed = path, task, fd, seed
        self.prev = seed
        records = _read(fd, 65536).splitlines(keepends=True)
        if not records:
            raise ValueError("empty journal")
        fences: dict[str, bytes] = {}
        for index, line in enumerate(records):
            state = _State(**json.loads(line[65:]))
            self.prev, canonical = _record(self.prev, state)
            if canonical != line or (index == 0 and state != _State()):
                raise ValueError("broken chain, changed assignment or root")
            if action := _intent(state):
                if action in fences:
                    raise ValueError("duplicate intent")
                fences[action] = self.prev.encode("ascii")
            self.state = state

        # A hash chain alone accepts a valid, shorter prefix. Verify durable
        # fences before trusting even START or an apparently idle terminal slot.
        with _directory(path) as folder:
            _ready(folder, task)
            for action in _FENCES:
                name = _log(task) + "." + action
                try:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    if action in fences:
                        raise ValueError("missing journal fence")
                    continue
                _private(info)
                if _file(folder, name, 64)[0] != fences.get(action):
                    raise ValueError("journal rollback or changed fence")

    def save(self, *, intent: str = "", **fields) -> None:
        state = replace(self.state, **fields)
        if intent != _intent(state):
            raise ValueError("invalid intent")
        digest, line = _record(self.prev, state)
        _append(self.fd, line)
        # A detached log cannot protect a subsequent external effect.
        with _directory(self.path) as folder:
            _ready(folder, self.task)
            link = os.stat(_log(self.task), dir_fd=folder, follow_symlinks=False)
            _private(link)
            if _inode(link) != _inode(os.fstat(self.fd)):
                raise ValueError("journal replaced")
            if intent:
                # A complete-line truncation is invisible to a hash chain. Keep
                # a separate create-once fence even after a successful ACK.
                _create(folder, _log(self.task) + "." + intent, digest.encode("ascii"))
                os.fsync(folder)
        self.state, self.prev = state, digest

    def key(self, action: str) -> str:
        return _sha(_json([self.seed, self.state.seal, action]))

    def event(self, status: str, code: str = "", key: str = "") -> Event:
        return Event(self.task.root, self.task.slot, status, code, key)


class _Busy(Exception):
    """A live process owns the slot; this is not a storage failure."""


@contextmanager
def _locked(path: Path, task: Task, seed: str) -> Iterator[_Ledger]:
    with _directory(path) as folder:
        _ready(folder, task)
        name = _log(task)
        link = os.stat(name, dir_fd=folder, follow_symlinks=False)
        _private(link)
        flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=folder)
        try:
            _private(os.fstat(fd))
            if _inode(link) != _inode(os.fstat(fd)):
                raise ValueError("journal replaced")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise _Busy from exc
            yield _Ledger(path, task, fd, seed)
        finally:
            os.close(fd)


Pause = bool | Callable[[], bool]


def _paused(flag: Pause) -> bool:
    # An unreadable or malformed pause switch cannot grant permission.
    try:
        return (flag() if callable(flag) else flag) is not False
    except Exception:
        return True


class Controller:
    """One bounded sweep per tick; inject only trusted, bounded adapters.

    The reviewer receives a detached immutable snapshot. The notifier/dispatcher
    must independently verify the exact Task and its grant. Only literal True
    after a bound receiver ACK is valid, never a successful outbox insert.
    A DONE with no next_id denotes review alone. A DISPATCH_PENDING event
    permits only one evidence check, not another dispatch. Terminal states
    require operator action to re-arm.
    """

    def __init__(self, roots: Mapping[str, Path], tasks: Sequence[Task], journal: Path, *,
                 review: Callable[[Submission], Review] | None,
                 notify: Callable[[Task, str, str], bool] | None = None,
                 dispatch: Callable[[Task, str], bool] | None = None,
                 clock: Callable[[], float] = time.time, max_workers: int = 3):
        if type(max_workers) is not int or not 1 <= max_workers <= 3:
            raise ValueError("use 1..3 concurrent slots")
        self.max_workers = max_workers
        self.roots, self.tasks = validate_plan(journal, roots, tasks)
        self.journal = _path(journal)
        self.review, self.notify, self.dispatch = review, notify, dispatch
        self.clock = clock
        self._quarantine = {task: threading.Event() for task in self.tasks}

    def tick(self, *, paused: Pause = False) -> list[Event]:
        """Claim each slot once, with up to three concurrent bounded checks.

        The caller is a worker too. A thread-start failure reduces concurrency;
        it must not resubmit a slot that another thread may already have taken.
        Journal, admission, isolation and timeout checks are identical either way.
        """
        # A receiver may require its own watchdog thread. Leave it available
        # by running slots on the caller, never by relaxing the ACK deadline.
        workers = min(self.max_workers, len(self.tasks))
        if workers == 1:
            return [self._one(task, paused) for task in self.tasks]

        pending = iter(enumerate(self.tasks))
        guard = threading.Lock()
        results: dict[int, Event] = {}
        errors: list[BaseException] = []

        def consume() -> None:
            while True:
                with guard:
                    item = None if errors else next(pending, None)
                if item is None:
                    return
                index, task = item
                try:
                    event = self._one(task, paused)
                except BaseException as error:
                    # Propagate process-style interruptions on the caller.
                    with guard:
                        errors.append(error)
                    return
                with guard:
                    results[index] = event

        running: list[threading.Thread] = []
        try:
            for _ in range(workers - 1):
                worker = threading.Thread(target=consume)
                try:
                    worker.start()
                except RuntimeError:
                    break
                running.append(worker)
            consume()
        finally:
            for worker in running:
                worker.join()
        if errors:
            raise errors[0]
        return [results[i] for i in range(len(self.tasks))]

    def _one(self, task: Task, paused: Pause) -> Event:
        if _paused(paused):
            return Event(task.root, task.slot, "PAUSED")
        quarantine = self._quarantine[task]
        if quarantine.is_set():
            return Event(task.root, task.slot, "HOLD", "ACCESS_ERROR")
        try:
            root = self.roots[task.root]
            with _directory(root) as fd:
                identity = _inode(os.fstat(fd))
            with _locked(self.journal, task, _seed(root, task, identity)) as log:
                return self._step(log, root, identity, paused)
        except _Busy:
            return Event(task.root, task.slot, "BUSY")
        except Exception:
            # No trustworthy journal/root/clock: local signal, no automatic
            # resume. Reconcile this slot manually before an operator restart.
            quarantine.set()
            return Event(task.root, task.slot, "HOLD", "ACCESS_ERROR")

    def _now(self) -> float:
        now = self.clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
            raise ValueError("unusable clock")
        return now

    def _expired(self, log: _Ledger, now: float | None = None) -> str:
        if now is None:
            now = self._now()
        if now >= log.task.deadline:
            return "DEADLINE"
        if log.state.first is not None:
            if now < log.state.first:
                return "ACCESS_ERROR"
            if now - log.state.first >= log.task.timeout:
                return "TIMED_OUT"
        return ""

    def _terminal(self, log: _Ledger, paused: Pause) -> Event:
        state = log.state
        key = log.key("notify")
        if state.notice == "PENDING":
            if _paused(paused):
                return log.event("PAUSED")
            if self.notify is None:
                log.save(notice="DENIED")
            else:
                log.save(notice="INTENT", intent="notify")
                if _paused(paused):
                    return log.event("PAUSED")
                try:
                    ack = self.notify(log.task, state.code, key) is True
                except Exception:
                    ack = False
                log.save(notice="ACK" if ack else "UNKNOWN")
        elif state.notice == "INTENT":
            # Crash before or after a possible delivery: never send twice.
            log.save(notice="UNKNOWN")
        status = state.phase if log.state.notice == "ACK" else "HOLD"
        return log.event(status, state.code, key)

    def _stop(self, log: _Ledger, paused: Pause, code: str, phase: str = "HOLD") -> Event:
        if code not in NOTIFY_CODES:
            raise ValueError("unknown reason")
        log.save(phase=phase, code=code, notice="PENDING", intent="stop")
        return self._terminal(log, paused)

    def _bridge(self, task):
        """Only the fixed Runner adapter may resume, never an arbitrary callback.

        This intentionally couples recovery to the bundled Runner's verified
        bound method and _coordinator field. No PASS or volatile review data
        are read, regenerated or consumed here.
        """
        if type(self.dispatch) is not MethodType:
            return None
        if __package__:
            from .runner import Runner
            from .coordinator import SQLiteCoordinator
        else:
            from runner import Runner
            from coordinator import SQLiteCoordinator
        owner = self.dispatch.__self__
        if (type(owner) is Runner and self.dispatch.__func__ is Runner.dispatch
                and type(owner._coordinator) is SQLiteCoordinator
                and owner._trusted(task) is not None and not owner._paused()):
            return owner._coordinator
        return None

    @contextmanager
    def _bounds(self, log, root, identity, paused, digest, cutoff):
        task, state = log.task, log.state
        if state.first is None:
            raise ValueError("missing first observation")

        def valid():
            return (not _paused(paused) and not self._expired(log)
                    and _scan(root, task, identity).seal == state.seal
                    and time.monotonic() < cutoff)

        bounds = _Dispatch(task, log.key("dispatch"), digest,
                           min(task.deadline, state.first + task.timeout), cutoff, valid)
        token = _DISPATCH.set(bounds)
        try:
            yield bounds
        finally:
            _DISPATCH.reset(token)

    def _recover(self, log, root, identity, paused):
        """DISPATCHING may also mean a crash *before* any send. Only an
        independently bound PENDING row may enter the second phase.
        """
        task, key = log.task, log.key("dispatch")
        if reason := self._expired(log):
            return self._stop(log, paused, reason)
        try:
            bridge = self._bridge(task)
            if bridge is not None:
                package = _scan(root, task, identity)
                if (package.submission is None or package.seal != log.state.seal
                        or package.start != log.state.start):
                    return self._stop(log, paused, "CHANGED")
                digest = package.submission.digest
                # This limit only restricts the saved window. The queue and
                # receiver also enforce their original monotonic + UTC limits.
                end = min(task.deadline, log.state.first + task.timeout)
                cutoff = time.monotonic() + (end - self._now())
                with self._bounds(log, root, identity, paused, digest, cutoff) as bounds:
                    if (bounds.valid() and bridge.reconcile(task, key, digest) is True
                            and bounds.valid()):
                        log.save(phase="DONE")
                        return log.event("DONE", key=key)
        except (OSError, ValueError):
            return self._stop(log, paused, "ACCESS_ERROR")
        return self._stop(log, paused, "DISPATCH_UNCERTAIN")

    def _step(self, log: _Ledger, root: Path, identity: tuple[int, int], paused: Pause) -> Event:
        task, state = log.task, log.state
        if state.phase == "DONE":
            # Never authorize the next pilot step from a changed first tree.
            # Do not alter an already closed journal or replay its effects.
            if type(task) is PilotTask:
                try:
                    current = _scan(root, task, identity)
                except (OSError, ValueError):
                    return log.event("HOLD", "CHANGED")
                if (current.marker != "DONE" or current.seal != state.seal
                        or current.start != state.start):
                    return log.event("HOLD", "CHANGED")
            return log.event("DONE", key=log.key("dispatch") if task.next_id else "")
        if state.phase in ("HOLD", "FAIL", "BLOCKED"):
            return self._terminal(log, paused)
        if state.phase in ("DISPATCHING", "PENDING"):
            return self._recover(log, root, identity, paused)
        if state.phase == "REVIEWING":
            return self._stop(log, paused, "REVIEW_UNCERTAIN")
        if state.phase not in ("WAITING", "START"):
            raise ValueError("invalid state")
        if reason := self._expired(log):
            return self._stop(log, paused, reason)
        try:
            package = _scan(root, task, identity)
        except (ValueError, NotADirectoryError):
            return self._stop(log, paused, "INVALID_SUBMISSION")
        except OSError:
            return self._stop(log, paused, "ACCESS_ERROR")
        if state.start and package.start != state.start:
            return self._stop(log, paused, "CHANGED")
        if package.marker == "WAITING":
            return log.event("WAITING")
        if not state.start:
            log.save(phase="START", first=self._now(), start=package.start, intent="start")
        if package.marker == "BLOCKED":
            return self._stop(log, paused, "BLOCKED", "BLOCKED")
        if package.marker == "START":
            return log.event("START")
        if package.marker != "DONE" or package.submission is None:
            return self._stop(log, paused, "INVALID_SUBMISSION")
        if _paused(paused):
            return log.event("PAUSED")
        if self.review is None:
            return self._stop(log, paused, "NO_ADMISSION")
        if reason := self._expired(log):
            return self._stop(log, paused, reason)

        log.save(phase="REVIEWING", seal=package.seal, intent="review")
        if _paused(paused):
            return self._stop(log, paused, "UNCERTAIN")
        now = self._now()
        if reason := self._expired(log, now):
            return self._stop(log, paused, reason)
        if log.state.first is None:
            raise ValueError("missing first observation")
        remaining = min(task.deadline - now, task.timeout - (now - log.state.first))
        cutoff = time.monotonic() + remaining
        try:
            result = self.review(replace(package.submission, remaining=float(remaining)))
        except Exception:
            return self._stop(log, paused, "REVIEW_UNCERTAIN")

        def unchanged() -> bool:
            try:
                return _scan(root, task, identity).seal == package.seal
            except (OSError, ValueError):
                return False

        if not unchanged():
            return self._stop(log, paused, "CHANGED")
        if reason := self._expired(log):
            return self._stop(log, paused, reason)
        if (type(result) is not Review or type(result.status) is not str
                or type(result.code) is not str):
            return self._stop(log, paused, "REVIEW_UNCERTAIN")
        if result.status == "FAIL" and result.code in ("", "CHECK_FAILED"):
            return self._stop(log, paused, "CHECK_FAILED", "FAIL")
        if result.status == "HOLD" and result.code in _REVIEW_HOLD:
            return self._stop(log, paused, result.code)
        if result != Review("PASS"):
            return self._stop(log, paused, "REVIEW_UNCERTAIN")

        # A volatile PASS is not a grant to resume later, even without a job.
        if _paused(paused):
            return self._stop(log, paused, "UNCERTAIN")
        if time.monotonic() >= cutoff:
            return self._stop(log, paused, "TIMED_OUT")
        key = ""
        if task.next_id is not None:
            if self.dispatch is None:
                return self._stop(log, paused, "NO_ADMISSION")
            key = log.key("dispatch")
            log.save(phase="DISPATCHING", intent="dispatch")
            # Disk waits can outlast an approval, file set or pause state.
            if not unchanged():
                return self._stop(log, paused, "CHANGED")
            if _paused(paused):
                return self._stop(log, paused, "UNCERTAIN")
            if reason := self._expired(log):
                return self._stop(log, paused, reason)
            if time.monotonic() >= cutoff:
                return self._stop(log, paused, "TIMED_OUT")
            digest = package.submission.digest
            with self._bounds(log, root, identity, paused, digest, cutoff) as bounds:
                try:
                    ack = self.dispatch(task, key) is True
                    bridge = None if ack else self._bridge(task)
                    pending = bridge is not None and bridge.pending(task, key, digest) is True
                    # A returned ACK cannot authorize progress on a stale snapshot.
                    ack = ack and bounds.valid()
                except Exception:
                    ack = pending = False
            if pending:
                log.save(phase="PENDING")
                return log.event("HOLD", "DISPATCH_PENDING", key)
            if not ack:
                return self._stop(log, paused, "DISPATCH_UNCERTAIN")
        log.save(phase="DONE")
        return log.event("DONE", key=key)

