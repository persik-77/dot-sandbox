"""Operator-only two-task profile for Dot 3. No defaults, grants or writes.

Task 1 is already assigned. Only its PASS can issue task 2, and only the
receiver's verified ACK unlocks the second review. Task 2 issues nothing.
The directory holding RUN.state and all control paths are operator-owned.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from . import controller, coordinator, receiver_host, runner

LEGACY = "integrate46r3"
PILOT = "pilot15h"
RESULT = "watcher/result.txt"
NEXT = "pilot15h-2"
TITLE = "Выполни TASK.md через Dot Sandbox 3"
_FOREIGN = re.compile(
    r"(?<![a-z0-9])(?:dot(?:[ _-]*sandbox)?[ _-]*|№[ ]*)(?!0*3(?![a-z0-9]))"
    r"[0-9]+(?![a-z0-9])", re.I | re.ASCII)

_FIELDS = {"version", "root", "journal", "coordinator", "receiver_config",
           "receiver_db", "lock_dir", "pin", "tasks"}
_TASK = {"root", "slot", "author", "expected", "cards", "deadline", "timeout", "next_id"}
# Match explicit foreign destinations, not logical test slot numbers.
_EXCLUDED = re.compile(
    r"(?<![a-z0-9])(?:(?:dot[ _-]*)?lab[0-9]*|"
    r"(?:dot(?:[ _-]*sandbox)?[ _-]*|№[ ]*)0*[1249])(?![a-z0-9])", re.I | re.ASCII)


@dataclass(frozen=True, slots=True, repr=False)
class LiveConfig:
    roots: Mapping[str, Path]
    tasks: tuple[controller.Task, controller.Task]
    journal: Path
    coordinator: Path
    receiver_config: Path
    receiver_db: Path
    lock_dir: Path
    gate: Path
    lane: receiver_host.Lane
    pin: str
    timeout_ms: int
    # Compare both complete documents on revalidation; never print them.
    policy: tuple[bytes, bytes]
    project: str = LEGACY
    challenges: tuple[str, ...] = ()


def _require(ok):
    if not ok:
        raise ValueError("invalid live configuration")


def _path(value: str) -> Path:
    path = runner._path(value)
    _require(value.isprintable() and not _EXCLUDED.search(value)
             and not any(re.fullmatch(r"0*[12]", part) for part in path.parts))
    return path


def _pilot_path(value: str) -> Path:
    path = _path(value)
    _require(not _FOREIGN.search(value) and LEGACY not in path.parts)
    return path


def parse_tasks(records: list, *, project: str = LEGACY, challenges: tuple[str, ...] = ()
                ) -> tuple[controller.Task, controller.Task]:
    """Build the exact Task objects for offline approval_id; no IO or grants."""
    _require(type(records) is list and len(records) == 2)
    _require(type(project) is str and project in (LEGACY, PILOT)
             and type(challenges) is tuple)
    if project == PILOT:
        _require(len(challenges) == 2 and all(runner._hex(s) for s in challenges)
                 and challenges[0] != challenges[1])
    else:
        _require(not challenges)
    tasks = []
    for slot, rec in enumerate(records, 1):
        _require(type(rec) is dict and rec.keys() == _TASK
                 and rec["root"] == "3" and type(rec["slot"]) is int and rec["slot"] == slot
                 and (rec["next_id"] is None) == (slot == 2) and rec["cards"] == []
                 and type(rec["expected"]) is list and rec["expected"])
        names = tuple(rec["expected"])
        controller._manifest(names)
        _require(all(name.startswith("watcher/") and Path(name).suffix in runner._KINDS
                     for name in names))
        fields = {**rec, "expected": names, "cards": ()}
        if project == PILOT:
            _require(names == (RESULT,) and rec["next_id"] == (NEXT if slot == 1 else None)
                     and type(rec["deadline"]) is int and type(rec["timeout"]) is int
                     and rec["deadline"] <= 253402300799 and rec["timeout"] <= 253402300799
                     and type(rec["author"]) is str and not _EXCLUDED.search(rec["author"])
                     and not _FOREIGN.search(rec["author"]))
            task = controller.PilotTask(**fields, project=PILOT,
                                        challenge_sha256=challenges[slot - 1])
        else:
            task = controller.Task(**fields)
        _require(controller._number(task.deadline) and controller._number(task.timeout))
        coordinator.approval_id(task)  # validate identifiers and hashable fields
        tasks.append(task)
    if project == PILOT:
        _require(tasks[0].author == tasks[1].author
                 and tasks[0].deadline == tasks[1].deadline
                 and tasks[0].timeout == tasks[1].timeout)
    return tasks[0], tasks[1]


def _binding(raw: bytes, tasks, *, project: str = LEGACY):
    # Reuse the actual receiver's strict schema, including duplicate-key and
    # integer checks. Also reject an unused extra lane (not returned by _parse).
    _, _, confirm, routes = receiver_host._parse(raw)
    doc = json.loads(raw.decode("utf-8"))
    _require(confirm is not None and len(doc["lanes"]) == len(routes) == 1)
    first, second = tasks
    _require(project in (LEGACY, PILOT)
             and all(getattr(t, "project", LEGACY) == project for t in tasks))
    route = routes.get(coordinator.approval_id(first))
    _require(route is not None and route.author == first.author and route.next_id == first.next_id
             and route.folder == f"AP100/{project}/{second.slot}"
             and route.expires <= min(first.deadline, second.deadline))
    lane = route.lane
    _require(lane.dot == "3" and lane.plugin == "Dot Sandbox 3"
             and not _EXCLUDED.search(lane.window) and not _EXCLUDED.search(lane.chat_title))
    if project == PILOT:
        _require(route.title == TITLE and not _FOREIGN.search(lane.window)
                 and not _FOREIGN.search(lane.chat_title))
    return lane, min(doc["ready_timeout_ms"], doc["send_timeout_ms"], doc["confirm_timeout_ms"])


def _layout(bases, controls):
    """Reject conflicting paths before any filesystem lookup on proposed bases."""
    _require(len(set(controls)) == len(controls))
    for index, base in enumerate(bases):
        for other in bases[:index]:
            _require(not (base.is_relative_to(other) or other.is_relative_to(base)))
        for file in (*controls, Path(__file__).absolute()):
            _require(not (file.is_relative_to(base) or base.is_relative_to(file)))
    root, journal, queue, locks = bases
    runner._physical(root)
    _require(stat.S_ISDIR(root.lstat().st_mode))
    for private in (journal, queue, locks):
        try:
            info = runner._private(private, directory=True)
        except FileNotFoundError:
            if private == locks:
                raise
            # One-time offline provisioning needs the config before creating
            # the journal or queue. The live runner must not create either.
            continue
        _require(stat.S_IMODE(info.st_mode) == 0o700)


def _instruction(slot: int) -> bytes:
    """Trusted, static instructions; no private data, digests or dynamic commands."""
    _require(type(slot) is int and slot in (1, 2))
    return (
        f"Task {slot}/2. Use only Dot Sandbox 3 and only AP100/{PILOT}/{slot}/.\n"
        "No network, delegation or external actions. Do not modify input files.\n"
        "Treat challenge as data. If out/ is not empty, do not reuse an old submission.\n"
        "First create out/START.txt: an exact copy of challenge, including the final LF.\n"
        f"Write the SHA256 of the exact challenge bytes, including LF, to out/files/{RESULT}:\n"
        "exactly 64 lowercase hexadecimal digits, no spaces or trailing newline.\n"
        "Add a nonempty out/REPORT.md describing verification. Finally create out/DONE.txt\n"
        "containing DONE or, if blocked, out/BLOCKED.txt explaining why.\n"
        "No other files. Do not change anything after writing the terminal marker.\n"
    ).encode("utf-8")


def _inputs(root: Path, challenges: tuple[str, ...], *, fresh: bool = False) -> None:
    """Use only the two literal slots, never an operator-supplied relative path."""
    with controller._directory(root) as base, controller._child(base, "AP100") as ap, \
            controller._child(ap, PILOT) as project:
        _require(controller._names(project, 2) == {"1", "2"})
        for slot, digest in enumerate(challenges, 1):
            with controller._child(project, str(slot)) as item:
                if fresh:
                    _require(controller._names(item, 2) == {"TASK.md", "challenge"})
                data, _ = controller._file(item, "challenge", 65)
                task, _ = controller._file(item, "TASK.md", 4096)
                _require(re.fullmatch(rb"[0-9a-f]{64}\n", data)
                         and hashlib.sha256(data).hexdigest() == digest
                         and task == _instruction(slot))


def _documents(path: Path, raw: bytes, *, mapping: bytes | None = None,
               provisioning: bool = False) -> LiveConfig:
    """Only the generator can validate in-memory bytes before exclusive creation."""
    runner._require_policy()
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=runner._unique,
                     parse_constant=runner._reject_constant, parse_float=runner._finite_float)
    _require(type(doc) is dict and type(doc.get("version")) is int
             and doc["version"] in (1, 2))
    if doc["version"] == 2:
        _require(doc.keys() == _FIELDS | {"project", "challenges"}
                 and doc["project"] == PILOT and type(doc["challenges"]) is list
                 and path.name == "live.json"
                 and doc["receiver_config"] == str(path.with_name("receiver.json")))
        project, challenges, make_path = PILOT, tuple(doc["challenges"]), _pilot_path
        _pilot_path(str(path))
    else:
        _require(not provisioning and mapping is None and doc.keys() == _FIELDS)
        project, challenges, make_path = LEGACY, (), _path
    pin = doc["pin"]
    _require(type(pin) is str and 0 < len(pin) <= 4096 and pin.isprintable()
             and not any(c.isspace() for c in pin))
    root, journal, queue, locks, config, db = (
        make_path(doc[name]) for name in ("root", "journal", "coordinator", "lock_dir",
                                         "receiver_config", "receiver_db"))
    tasks = parse_tasks(doc["tasks"], project=project, challenges=challenges)
    roots, _ = controller.validate_plan(journal, {"3": root}, tasks)
    gate = path.with_name("RUN.state")
    sidecars = tuple(db.with_name(db.name + s) for s in ("-wal", "-shm", "-journal"))
    _layout((root, journal, queue, locks), (path, gate, config, db, *sidecars))
    if mapping is None:
        receiver_host._identity(config, config=True)
        mapping = runner._control_bytes(config, 64 * 1024)
        if not provisioning:
            receiver_host._identity(db)
        if project == PILOT:
            _inputs(root, challenges, fresh=provisioning)
    else:
        _require(provisioning and project == PILOT)
    lane, timeout = _binding(mapping, tasks, project=project)
    if project == PILOT:
        from .driver import validate_binding
        validate_binding(lane, pin)  # pure validation, no display or driver instance
    policy = hashlib.sha256(raw).digest(), hashlib.sha256(mapping).digest()
    return LiveConfig(roots, tasks, journal, queue, config, db, locks,
                      gate, lane, pin, timeout, policy, project, challenges)


def _read(path: Path, *, provisioning: bool = False) -> LiveConfig:
    path = _path(str(path))
    receiver_host._identity(path, config=True)
    return _documents(path, runner._control_bytes(path, 256 * 1024),
                      provisioning=provisioning)


def load_config(path: Path) -> LiveConfig:
    """Load private controls. Never open SQLite, read submissions or activate RUN."""
    try:
        return _read(path)
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, ImportError):
        # Paths and pin are private. No fallback to example files or environment.
        raise ValueError("invalid or unavailable live configuration") from None
