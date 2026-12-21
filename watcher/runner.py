"""Local watcher for AP100/integrate46r3 (CPython 3.10+, Linux x86-64).

Only a private, pre-provisioned plan selects tasks and destinations. The
syntax-utf8-v1 profile checks a detached byte snapshot, never imports or runs
candidate code, and does not attest to functional correctness. A queue insert
is not an acknowledgement. The CLI has no receiver or transport.
"""
from __future__ import annotations

import errno
import json
import math
import os
from pathlib import Path
import struct
import sys

MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 256
WALL_SECONDS = 5.0
_READY = b"R"
_OK, _FAILED, _NO_ISOLATION, _UNCERTAIN = 20, 21, 22, 23
_KINDS = {".py": 1, ".json": 2, ".md": 3, ".txt": 3, ".diff": 3, ".patch": 3}


def _isolate() -> None:
    """Fail closed. Only Linux x86-64, CPython, clean isolated interpreter."""
    if sys.platform == "darwin":
        from darwin074.watcher import reason
        raise SystemExit(reason())
    if (sys.platform != "linux" or sys.implementation.name != "cpython"
            or os.uname().machine != "x86_64" or struct.calcsize("P") != 8
            or not sys.flags.isolated or not sys.flags.no_site
            or not sys.dont_write_bytecode):
        raise RuntimeError("unsupported worker")
    import ctypes as c
    import resource
    import warnings

    warnings.simplefilter("ignore")
    for number, cap in (
        (resource.RLIMIT_AS, 192 * 1024 * 1024), (resource.RLIMIT_CPU, 2),
        (resource.RLIMIT_STACK, 8 * 1024 * 1024), (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NOFILE, 3),
        (resource.RLIMIT_NPROC, 0),
    ):
        soft, hard = resource.getrlimit(number)
        bound = min(x for x in (soft, hard, cap) if x != resource.RLIM_INFINITY)
        resource.setrlimit(number, (bound, bound))
        if resource.getrlimit(number) != (bound, bound):
            raise RuntimeError("limits not installed")

    # Classic BPF over struct seccomp_data. Reject any other architecture,
    # including x32 syscall numbers. Default EPERM: no paths, sockets,
    # processes, executable mappings, signals to others or descriptor creation.
    class Insn(c.Structure):
        _fields_ = [("code", c.c_ushort), ("jt", c.c_ubyte),
                    ("jf", c.c_ubyte), ("k", c.c_uint)]

    class Filter(c.Structure):
        _fields_ = [("len", c.c_ushort), ("filter", c.POINTER(Insn))]

    load, equal, bit, ret = 0x20, 0x15, 0x45, 0x06
    allow = Insn(ret, 0, 0, 0x7FFF0000)
    deny = Insn(ret, 0, 0, 0x00050000 | errno.EPERM)
    ops = [Insn(load, 0, 0, 4), Insn(equal, 1, 0, 0xC000003E),
           deny, Insn(load, 0, 0, 0)]
    # read(stdin); write(stdout) for the single readiness byte.
    for call, fd in ((0, 0), (1, 1)):
        ops.extend([Insn(equal, 0, 4, call), Insn(load, 0, 0, 16),
                    Insn(equal, 0, 1, fd), allow, deny])
    # mmap: anonymous only, no PROT_EXEC. prctl: only two getters.
    ops.extend([Insn(equal, 0, 6, 9), Insn(load, 0, 0, 32),
                Insn(bit, 3, 0, 0x4), Insn(load, 0, 0, 40),
                Insn(bit, 0, 1, 0x20), allow, deny,
                Insn(equal, 0, 5, 157), Insn(load, 0, 0, 16),
                Insn(equal, 1, 0, 21), Insn(equal, 0, 1, 39), allow, deny])
    # munmap, brk, rt_sigreturn, mremap, exit, futex, exit_group.
    for call in (11, 12, 15, 25, 60, 202, 231):
        ops.extend([Insn(equal, 0, 1, call), allow])
    ops.append(deny)
    array = (Insn * len(ops))(*ops)
    program = Filter(len(ops), array)
    libc = c.CDLL(None, use_errno=True)
    prctl = libc.prctl
    if (prctl(38, 1, 0, 0, 0) != 0  # PR_SET_NO_NEW_PRIVS
            or prctl(22, 2, c.byref(program), 0, 0) != 0  # SECCOMP_MODE_FILTER
            or prctl(39, 0, 0, 0, 0) != 1
            or prctl(21, 0, 0, 0, 0) != 2):
        raise RuntimeError("isolation not installed")
    # Verify a harmless, forbidden syscall actually gets our default refusal.
    c.set_errno(0)
    if libc.syscall(110) != -1 or c.get_errno() != errno.EPERM:  # getppid
        raise RuntimeError("filter inactive")


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("invalid number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite number")
    return number


def _worker() -> int:
    try:
        _isolate()
    except Exception:
        return _NO_ISOLATION
    try:
        if os.write(1, _READY) != len(_READY):
            return _UNCERTAIN
        buf = bytearray()
        while True:
            data = os.read(0, 65536)
            if not data:
                break
            buf.extend(data)
            if len(buf) > MAX_BYTES + 5 * MAX_FILES:
                return _UNCERTAIN
        pos = count = 0
        while pos < len(buf):
            kind, size = struct.unpack_from(">BI", buf, pos)
            pos += 5
            count += 1
            if (count > MAX_FILES or pos + size > len(buf)
                    or pos + size - 5 * count > MAX_BYTES):
                return _UNCERTAIN
            try:
                source = buf[pos:pos + size].decode("utf-8")
                if "\x00" in source:
                    return _FAILED
                if kind == 1:
                    # Compile Unicode, not bytes: ignore coding-cookie lookups.
                    compile(source, "<submission>", "exec", dont_inherit=True)
                elif kind == 2:
                    json.loads(source, object_pairs_hook=_unique,
                               parse_constant=_reject_constant, parse_float=_finite_float)
                elif kind != 3:
                    return _UNCERTAIN
            except (SyntaxError, ValueError, UnicodeError):
                return _FAILED
            pos += size
        return _OK if count else _UNCERTAIN
    except Exception:
        return _UNCERTAIN


if __name__ == "__main__" and sys.argv[1:] == ["--isolated-profile"]:
    os._exit(_worker())

import argparse
from contextvars import ContextVar
import re
import select
import sqlite3
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

try:
    if __package__:
        from .controller import (ACTIVE_ROOTS, NOTIFY_CODES, PROJECT, Controller,
                                 Review, Submission, Task, _valid_scope, snapshot_digest, validate_plan)
        from .coordinator import (COORDINATOR_DDL, PROFILE, SQLiteCoordinator, approval_id)
    else:
        # -I drops the script's directory. Restore only our trusted installation.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from controller import (ACTIVE_ROOTS, NOTIFY_CODES, PROJECT, Controller,
                                Review, Submission, Task, _valid_scope, snapshot_digest, validate_plan)
        from coordinator import (COORDINATOR_DDL, PROFILE, SQLiteCoordinator, approval_id)
except ImportError:
    if __name__ != "__main__":
        raise
    print('{"status":"HOLD","code":"ACCESS_ERROR"}', flush=True)
    raise SystemExit(2)


def _require_policy() -> None:
    if (PROJECT != "integrate46r3" or ACTIVE_ROOTS != {"3", "4", "9"}
            or PROFILE != "syntax-utf8-v1"):
        raise ValueError("incompatible installation")


_HEX = re.compile(r"[a-f0-9]{64}")


def _hex(value) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


# Operator diagnostics only: never put a path, payload, exception string, or
# environment value in a journal. A diagnostic cannot authorize dispatch.
_CHECK_ISSUE = ContextVar("watcher_check_issue", default=None)


def checker_issue() -> str | None:
    """Last checker fault in the caller's context; not a readiness token."""
    return _CHECK_ISSUE.get()


def _checker_hold(code: str, reason: str) -> Review:
    _CHECK_ISSUE.set(reason)
    return Review("HOLD", code)


def _ready_readable(stream, deadline: float) -> bool:
    # CPython on Linux cannot use select(2) for fd >= FD_SETSIZE. A valid
    # high pipe descriptor is not an isolation failure. Poll the same pipe
    # once under the original deadline; only the child can supply _READY.
    fd = stream.fileno()
    if isinstance(fd, int) and fd >= 1024:
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        remaining = max(0.0, deadline - time.monotonic())
        events = poller.poll(math.ceil(remaining * 1000))
        if not events:
            return False
        if (len(events) != 1 or events[0][0] != fd or not events[0][1]
                or events[0][1] & ~(select.POLLIN | select.POLLHUP)):
            raise OSError(errno.EIO, "invalid readiness event")
        return True
    remaining = max(0.0, deadline - time.monotonic())
    return bool(select.select([stream], [], [], remaining)[0])


def _check(payload: bytes, seconds: float) -> Review:
    _CHECK_ISSUE.set(None)
    if (type(seconds) not in (int, float) or seconds <= 0
            or (type(seconds) is float and not math.isfinite(seconds))):
        return _checker_hold("TIMED_OUT", "BUDGET")
    if type(payload) is not bytes or len(payload) > MAX_BYTES + 5 * MAX_FILES:
        return _checker_hold("INVALID_SUBMISSION", "PAYLOAD")
    if os.name != "posix" or sys.platform != "linux":
        return _checker_hold("NO_ISOLATION", "UNSUPPORTED_PLATFORM")
    deadline = time.monotonic() + min(seconds, WALL_SECONDS)
    told_ready = False
    phase = "WORKER_PATH"
    try:
        script = Path(__file__).resolve(strict=True)
        if time.monotonic() >= deadline:
            return _checker_hold("TIMED_OUT", "BEFORE_SPAWN")
        phase = "SPAWN"
        worker = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", str(script), "--isolated-profile"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={}, cwd=script.parent, close_fds=True, shell=False, bufsize=0,
        )
        with worker:
            try:
                phase = "WAIT_READY"
                if not _ready_readable(worker.stdout, deadline):
                    return _checker_hold("TIMED_OUT", phase)
                phase = "READ_READY"
                first = os.read(worker.stdout.fileno(), 1)
                if first != _READY:
                    return _checker_hold("NO_ISOLATION", "BAD_READY" if first else "READY_EOF")
                if time.monotonic() >= deadline:
                    return _checker_hold("TIMED_OUT", phase)
                told_ready = True
                phase = "CHECK"
                # No bytes cross until the isolated child attests readiness.
                extra, _ = worker.communicate(payload, timeout=max(
                    0.0, deadline - time.monotonic()))
                if time.monotonic() >= deadline:
                    return _checker_hold("TIMED_OUT", phase)
                if extra:
                    return _checker_hold("UNCERTAIN", "EXTRA_OUTPUT")
                if worker.returncode == _OK:
                    return Review("PASS")
                if worker.returncode == _FAILED:
                    return Review("FAIL", "CHECK_FAILED")
                return _checker_hold("UNCERTAIN", "WORKER_EXIT")
            finally:
                if worker.poll() is None:
                    worker.kill()
    except subprocess.TimeoutExpired:
        return _checker_hold("TIMED_OUT", phase)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if isinstance(error, OSError):
            fault = errno.errorcode.get(error.errno, "OS_ERROR")
        else:
            fault = "VALUE_ERROR" if isinstance(error, ValueError) else "PROCESS_ERROR"
        return _checker_hold("UNCERTAIN" if told_ready else "NO_ISOLATION",
                             phase + "_" + fault)


def _payload(task: Task, submission: Submission) -> bytes:
    if type(submission) is not Submission or submission.task != task:
        raise ValueError("task mismatch")
    files = dict(submission.files)
    if (not 0 < len(files) <= MAX_FILES or set(files) != set(task.expected)
            or len(files) != len(task.expected)
            or not all(type(data) is bytes for data in files.values())
            or sum(map(len, files.values())) > MAX_BYTES
            or not _hex(submission.digest)
            or snapshot_digest(files) != submission.digest):
        raise ValueError("invalid snapshot")
    frames = []
    for name in sorted(task.expected):
        path = Path(name)
        kind = _KINDS.get(path.suffix)
        if (not kind or path.is_absolute() or ".." in path.parts
                or str(path) != name or "\\" in name or "\x00" in name):
            raise ValueError("unsupported file")
        data = files[name]
        frames.extend((struct.pack(">BI", kind, len(data)), data))
    return b"".join(frames)


_EXCLUDED = re.compile(r"(?:dot[-_]?)?lab[0-9]*", re.ASCII | re.IGNORECASE)


def _path(value: str) -> Path:
    if type(value) is not str or "\x00" in value:
        raise ValueError("invalid path")
    path = Path(value)
    if (path.anchor != "/" or path == path.parent or str(path) != value
            or ".." in path.parts or any(_EXCLUDED.fullmatch(p) for p in path.parts)):
        raise ValueError("noncanonical or excluded path")
    return path


def _physical(path: Path) -> None:
    """Reject symlinks without resolving their targets; permit unprovisioned bases."""
    current = Path("/")
    for name in path.parts[1:]:
        current /= name
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            break
        if stat.S_ISLNK(mode):
            raise ValueError("symlink in control path")


def _private(path: Path, *, directory: bool = False) -> os.stat_result:
    _physical(_path(str(path)))
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or (not directory and info.st_nlink != 1)):
        raise ValueError("unsafe control path")
    return info


Pause = bool | Callable[[], bool]


class Runner:
    """Controller callbacks. One verified snapshot grants at most one dispatch.

    The coordinator, not the runner, validates the receiver's request-bound
    Ack and stores its receipt. No job ID, command or route comes from files.
    """

    def __init__(self, tasks: Sequence[Task], coordinator: SQLiteCoordinator, *,
                 paused: Pause = False):
        _require_policy()
        self._tasks = {(task.root, task.slot): task for task in tasks}
        if len(self._tasks) != len(tasks):
            raise ValueError("duplicate task")
        self._coordinator = coordinator
        self._pause = paused
        self._lock = threading.Lock()
        self._reviewed = set()
        self._uncertain = set()
        self._passes: dict[tuple[str, int], tuple[str, float]] = {}
        self._signalled = set()

    def _paused(self) -> bool:
        try:
            flag = self._pause
            return (flag() if callable(flag) else flag) is not False
        except Exception:
            return True

    def _trusted(self, candidate):
        if (not _valid_scope(candidate) or type(candidate.root) is not str
                or type(candidate.slot) is not int):
            return None
        original = self._tasks.get((candidate.root, candidate.slot))
        return original if original is not None and candidate == original else None

    def review(self, submission: Submission) -> Review:
        started = time.monotonic()
        task = self._trusted(submission.task) if type(submission) is Submission else None
        if task is None:
            return Review("HOLD", "NO_ADMISSION")
        slot = (task.root, task.slot)
        with self._lock:
            if slot in self._reviewed or slot in self._signalled:
                self._uncertain.add(slot)
                self._passes.pop(slot, None)
                return Review("HOLD", "UNCERTAIN")
            self._reviewed.add(slot)
        try:
            # The controller supplies the remaining START budget, not a fresh
            # timeout for each phase. Include admission, framing and rechecks.
            remaining = submission.remaining
            if remaining is None:
                remaining = task.timeout
            if (type(remaining) not in (int, float) or not math.isfinite(remaining)
                    or remaining <= 0):
                return Review("HOLD", "TIMED_OUT")
            expires = started + min(task.timeout, remaining, task.deadline - time.time())
            if expires <= started:
                return Review("HOLD", "TIMED_OUT")
            if self._paused() or self._coordinator.admitted(task) is not True:
                return Review("HOLD", "NO_ADMISSION")
            try:
                payload = _payload(task, submission)
            except (TypeError, ValueError, KeyError):
                return Review("HOLD", "INVALID_SUBMISSION")
            if self._paused():
                return Review("HOLD", "UNCERTAIN")
            budget = min(expires - time.monotonic(), task.deadline - time.time(), WALL_SECONDS)
            if budget <= 0:
                return Review("HOLD", "TIMED_OUT")
            result = _check(payload, budget)
            if (type(result) is not Review or type(result.status) is not str
                    or type(result.code) is not str):
                return Review("HOLD", "UNCERTAIN")
            if result != Review("PASS"):
                return result
            if self._paused() or self._coordinator.admitted(task) is not True:
                return Review("HOLD", "NO_ADMISSION")
            if time.monotonic() >= expires or time.time() >= task.deadline:
                return Review("HOLD", "TIMED_OUT")
            with self._lock:
                if slot in self._signalled or slot in self._uncertain:
                    return Review("HOLD", "UNCERTAIN")
                if task.next_id is not None:
                    self._passes[slot] = (submission.digest, expires)
            return result
        except (OSError, sqlite3.Error, ValueError):
            return Review("HOLD", "NO_ADMISSION")
        except Exception:
            return Review("HOLD", "UNCERTAIN")

    def dispatch(self, candidate: Task, key: str) -> bool:
        task = self._trusted(candidate)
        if task is None:
            return False
        with self._lock:
            grant = self._passes.pop((task.root, task.slot), None)
        if grant is None or not _hex(key) or not task.next_id or self._paused():
            return False
        digest, expires = grant
        if time.monotonic() >= expires or time.time() >= task.deadline:
            return False
        try:
            # The bridge revalidates the approval under its reservation lock.
            # Only a verified receiver ACK produces True, never a queue insert.
            return self._coordinator.issue(task, key, digest) is True
        except Exception:
            return False  # Effect may have happened. Never retry this grant.

    def notify(self, candidate: Task, code: str, key: str) -> bool:
        task = self._trusted(candidate)
        if (task is None or type(code) is not str or code not in NOTIFY_CODES
                or not _hex(key)):
            return False
        slot = (task.root, task.slot)
        with self._lock:
            self._passes.pop(slot, None)
            if slot in self._signalled:
                return False
            self._signalled.add(slot)
        try:
            return not self._paused() and self._coordinator.signal(task, code, key) is True
        except Exception:
            return False


def _control_bytes(path: Path, limit: int) -> bytes:
    _private(path.parent, directory=True)
    before = _private(path)
    if before.st_size > limit:
        raise ValueError("control file too large")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("control file replaced")
        data = stream.read(limit + 1)
    after = _private(path)
    if (len(data) != before.st_size or not os.path.samestat(before, after)
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns):
        raise ValueError("control file changed")
    return data


def load_plan(path: Path):
    """Parse only the R3 control schema. The disabled root never becomes a path."""
    _require_policy()
    path = _path(str(path))
    plan = json.loads(_control_bytes(path, 256 * 1024).decode("utf-8"),
                      object_pairs_hook=_unique, parse_constant=_reject_constant,
                      parse_float=_finite_float)
    fields = {"run_id", "roots", "tasks", "journal", "coordinator"}
    if (type(plan) is not dict or set(plan) != fields or plan["run_id"] != PROJECT
            or type(plan["roots"]) is not dict
            or set(plan["roots"]) != ACTIVE_ROOTS | {"1"}
            or plan["roots"]["1"] is not None
            or type(plan["tasks"]) is not list or not 3 <= len(plan["tasks"]) <= 18):
        raise ValueError("inactive or invalid integrate46r3 plan")
    roots = {alias: _path(plan["roots"][alias]) for alias in sorted(ACTIVE_ROOTS)}
    journal = _path(plan["journal"])
    coordinator = _path(plan["coordinator"])
    bases = [*roots.values(), journal, coordinator]
    for index, base in enumerate(bases):
        for other in bases[:index]:
            if base.is_relative_to(other) or other.is_relative_to(base):
                raise ValueError("overlapping roots")
        if path.is_relative_to(base) or Path(__file__).absolute().is_relative_to(base):
            raise ValueError("controls inside working roots")

    tasks = []
    fields = {"root", "slot", "author", "expected", "deadline", "timeout",
              "next_id", "cards"}
    for record in plan["tasks"]:
        if (type(record) is not dict or set(record) != fields
                or type(record["root"]) is not str or record["root"] not in roots
                or type(record["expected"]) is not list or type(record["cards"]) is not list
                or any(type(name) is not str or not name.startswith("watcher/")
                       or Path(name).suffix not in _KINDS for name in record["expected"])):
            raise ValueError("invalid task or unsupported profile")
        tasks.append(Task(**{**record, "expected": tuple(record["expected"]),
                             "cards": tuple(record["cards"])}))
    if {t.root for t in tasks} != ACTIVE_ROOTS:
        raise ValueError("missing active root")
    # Use the same ID, manifest, slot, deadline and uniqueness checks as the
    # controller. No I/O on proposed bases until the complete plan is valid.
    try:
        validate_plan(journal, roots, tasks)
    except (TypeError, OverflowError) as error:
        raise ValueError("invalid task") from error
    for base in bases:
        _physical(base)
    return roots, tasks, journal, coordinator


def _hold() -> int:
    print('{"status":"HOLD","code":"ACCESS_ERROR"}', flush=True)
    return 2


def run(plan: Path, *, once: bool = False, receiver: Callable | None = None) -> int:
    """Run a bounded sweep or poll; the receiver is a trusted in-process adapter.

    No dynamic adapter lookup, CLI receiver selection or transport. When no
    receiver is attached, an ISSUE/SIGNAL reservation alone cannot succeed.
    """
    try:
        plan = Path(plan)
        roots, tasks, journal, directory = load_plan(plan)
        if receiver is not None and not callable(receiver):
            return _hold()
        gate = plan.with_name("RUN.state")

        def paused():
            try:
                return _control_bytes(gate, 16) != b"RUN\n"
            except (OSError, ValueError):
                return True

        bridge = SQLiteCoordinator(directory, receiver=receiver)
        runner = Runner(tasks, bridge, paused=paused)
        # Reserve thread capacity for the coordinator's bounded ACK worker.
        # With a receiver, scan slots on the caller; all per-slot fences remain.
        scheduling = {"max_workers": 1} if receiver is not None else {}
        controller = Controller(roots, tasks, journal, review=runner.review,
                                notify=runner.notify, dispatch=runner.dispatch,
                                **scheduling)
    except Exception:
        return _hold()

    last = {}
    while True:
        events = controller.tick(paused=paused)
        for event in events:
            slot = (event.root, event.slot)
            state = (event.status, event.code)
            if last.get(slot) != state:
                print(json.dumps({"root": event.root, "slot": event.slot,
                                  "status": event.status, "code": event.code,
                                  "key": event.key}),
                      flush=True)
                last[slot] = state
        terminal = {"DONE", "FAIL", "HOLD", "BLOCKED"}
        statuses = {event.status for event in events}
        if len(events) == len(tasks) and statuses == {"DONE"}:
            return 0
        if once or (len(events) == len(tasks) and statuses <= terminal):
            return 2 if statuses & {"HOLD", "FAIL", "BLOCKED"} else 3
        time.sleep(0.5)


def main() -> int:
    if sys.platform == "darwin":
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from darwin074.watcher import reason
        print(reason(), file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description="Offline watcher; trusted R3 plan only",
                                     allow_abbrev=False)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        return run(args.plan, once=args.once)
    except Exception:
        return _hold()


if __name__ == "__main__":
    raise SystemExit(main())
