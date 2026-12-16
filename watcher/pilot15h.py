"""Offline pilot15h preparation. Never starts the watcher or writes RUN.state.

From the trusted release root, using private absolute paths:
  python3 -E -S -B -m watcher.pilot15h --generate /.../operator.json
  python3 -E -S -B -m watcher.pilot15h --provision /.../live.json --approve-two-tasks
  python3 -E -S -B -m watcher.pilot15h --check /.../live.json

A partial creation is a HOLD: preserve it for inspection, never reset or reuse.
Operator-owned parents, private controls and inclusion of the full release
are prerequisites. No command reads a submission or touches a live chat.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path

from . import config_live as config
from . import controller, coordinator, receiver_host, runner

_BASE = ("root", "journal", "coordinator", "receiver_db", "lock_dir", "pin")
_BUDGETS = ("ready_timeout_ms", "send_timeout_ms", "confirm_timeout_ms")
_OPERATOR = {*_BASE, *_BUDGETS, "window", "chat_title", "author",
             "deadline", "timeout", "expires"}
_QUEUE = "coordinator.sqlite3"


def _require(ok):
    if not ok:
        raise ValueError("pilot15h precondition failed")


def _encode(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
            + "\n").encode("utf-8")


def _absent(path: Path) -> None:
    try:
        path.lstat()  # a dangling link also occupies the destination
    except FileNotFoundError:
        return
    raise ValueError("destination unavailable")


def _private_directory(path: Path) -> None:
    info = runner._private(path, directory=True)
    _require(stat.S_IMODE(info.st_mode) == 0o700)


def _new_state(cfg) -> None:
    _require(cfg.project == config.PILOT)
    _absent(cfg.gate)
    for path in (cfg.journal, cfg.coordinator, cfg.receiver_db):
        _private_directory(path.parent)
        _absent(path)
    for db in (cfg.receiver_db, cfg.lock_dir / "pilot15h.sqlite3"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            _absent(db.with_name(db.name + suffix))


def _build(path: Path, data: bytes):
    """Turn only the allowed operator fields into two fixed, hash-bound jobs."""
    op = json.loads(data.decode("utf-8"), object_pairs_hook=runner._unique,
                    parse_constant=runner._reject_constant, parse_float=runner._finite_float)
    _require(type(op) is dict and op.keys() == _OPERATOR)
    _require(all(type(op[k]) is int for k in ("deadline", "timeout", "expires"))
             and 0 <= time.time() < op["expires"] <= op["deadline"])
    challenges = tuple((secrets.token_hex(32) + "\n").encode("ascii") for _ in (1, 2))
    digests = tuple(hashlib.sha256(value).hexdigest() for value in challenges)
    records = [
        {"root": "3", "slot": slot, "author": op["author"],
         "expected": [config.RESULT], "cards": [], "deadline": op["deadline"],
         "timeout": op["timeout"], "next_id": config.NEXT if slot == 1 else None}
        for slot in (1, 2)
    ]
    first, _ = config.parse_tasks(records, project=config.PILOT, challenges=digests)
    plan = _encode({
        "version": 2, "project": config.PILOT, **{k: op[k] for k in _BASE},
        "receiver_config": str(path.with_name("receiver.json")),
        "challenges": digests, "tasks": records,
    })
    mapping = _encode({
        "version": 2, **{k: op[k] for k in _BUDGETS},
        "lanes": [{"dot": "3", "plugin": "Dot Sandbox 3", "window": op["window"],
                   "chat_title": op["chat_title"]}],
        "mapping": [{"task_hash": coordinator.approval_id(first), "author": first.author,
                     "next_id": first.next_id, "dot": "3",
                     "folder": f"AP100/{config.PILOT}/2", "title": config.TITLE,
                     "expires": op["expires"]}],
    })
    cfg = config._documents(path, plan, mapping=mapping, provisioning=True)
    return cfg, plan, mapping, challenges


def _generate(operator: Path) -> None:
    receiver_host._identity(operator, config=True)
    raw = runner._control_bytes(operator, 64 * 1024)
    path = operator.with_name("live.json")
    cfg, plan, mapping, challenges = _build(path, raw)
    _new_state(cfg)
    _absent(path)
    _absent(cfg.receiver_config)
    # Exclusive creation at the fixed project name is the cross-run fence.
    # Never enumerate, remove or reuse old results at any other project path.
    with controller._directory(cfg.roots["3"]) as base, \
            controller._child(base, "AP100") as ap:
        os.mkdir(config.PILOT, 0o700, dir_fd=ap)
        with controller._child(ap, config.PILOT) as project:
            for slot, data in enumerate(challenges, 1):
                os.mkdir(str(slot), 0o700, dir_fd=project)
                with controller._child(project, str(slot)) as item:
                    controller._create(item, "challenge", data)
                    controller._create(item, "TASK.md", config._instruction(slot))
                    os.fsync(item)
            os.fsync(project)
        os.fsync(ap)
    _absent(cfg.gate)
    with controller._directory(path.parent) as folder:
        controller._create(folder, cfg.receiver_config.name, mapping)
        controller._create(folder, path.name, plan)
        os.fsync(folder)
    _require(config._read(path, provisioning=True) == cfg)


def _expires(cfg) -> int:
    raw = runner._control_bytes(cfg.receiver_config, 64 * 1024)
    _require(hashlib.sha256(raw).digest() == cfg.policy[1])
    _, _, _, routes = receiver_host._parse(raw)
    expiry = routes[coordinator.approval_id(cfg.tasks[0])].expires
    _require(0 <= time.time() < expiry <= min(t.deadline for t in cfg.tasks))
    return expiry


def _database(path: Path, ddl: str) -> None:
    with controller._directory(path.parent) as folder:
        controller._create(folder, path.name, b"")
        os.fsync(folder)
        identity = receiver_host._identity(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                     timeout=0.25)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(ddl)
        _require(receiver_host._identity(path) == identity)
        os.fsync(folder)


def _grants(cfg, expires: int):
    routes, approvals = set(), set()
    for task in cfg.tasks:
        token = coordinator.approval_id(task)
        routes.add((token, task.author))
        approvals.add((token, coordinator.PROFILE, task.next_id, expires))
    _require(len(routes) == len(approvals) == 2)
    return routes, approvals


def _provision(path: Path) -> None:
    from . import live

    cfg = config._read(path, provisioning=True)
    _new_state(cfg)
    expires = _expires(cfg)
    routes, approvals = _grants(cfg, expires)
    with controller._directory(cfg.coordinator.parent) as parent:
        os.mkdir(cfg.coordinator.name, 0o700, dir_fd=parent)
        os.fsync(parent)
    _database(cfg.coordinator / _QUEUE, coordinator.COORDINATOR_DDL)
    _database(cfg.receiver_db, receiver_host.RECEIVER_DDL)
    controller.initialize_journal(cfg.journal, cfg.roots, cfg.tasks)
    _absent(cfg.gate)
    _require(config.load_config(path) == cfg)
    live.provision(cfg)
    # No grants until the real Autopilot and both R5 databases exist.
    bridge = coordinator.SQLiteCoordinator(cfg.coordinator)
    with bridge._db(write=True) as db:
        _absent(cfg.gate)
        _require(config._read(path, provisioning=True) == cfg and _expires(cfg) == expires)
        db.executemany("INSERT INTO routes VALUES(?,?)", sorted(routes))
        db.executemany("INSERT INTO approvals VALUES(?,?,?,?)", sorted(approvals))
        _absent(cfg.gate)
    _check(path)


def _verify_journal(cfg) -> None:
    """Verify the original root binding and chains; never tick or append."""
    root = cfg.roots["3"]
    with controller._directory(root) as base, controller._directory(cfg.journal) as folder:
        identity = controller._inode(os.fstat(base))
        controller._ready(folder, cfg.tasks[0])
        for task in cfg.tasks:
            seed = controller._seed(root, task, identity)
            name = controller._log(task)
            with os.fdopen(os.open(name, controller._READ, dir_fd=folder), "rb") as stream:
                fd = stream.fileno()
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                info = os.fstat(fd)
                controller._private(info)
                controller._Ledger(cfg.journal, task, fd, seed)
                _require(os.path.samestat(info, os.stat(name, dir_fd=folder,
                                                       follow_symlinks=False)))


def _check(path: Path) -> None:
    """Read-only preflight, not a RUN, admission decision, ACK or live acceptance."""
    from . import live

    cfg = config.load_config(path)
    _require(cfg.project == config.PILOT)
    routes, approvals = _grants(cfg, _expires(cfg))
    _verify_journal(cfg)
    for file, version, schema in (
            (cfg.receiver_db, 2, {receiver_host._TABLE}),
            (cfg.coordinator / _QUEUE, 3, set(coordinator._SCHEMA))):
        identity = receiver_host._identity(file)
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True,
                                     timeout=0.25)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            _require(db.execute("PRAGMA trusted_schema").fetchone() == (0,)
                     and db.execute("PRAGMA user_version").fetchone() == (version,)
                     and db.execute("PRAGMA journal_mode").fetchone()[0]
                     in {"delete", "wal", "truncate", "persist"})
            actual = db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
            _require({sql for sql, in actual} == schema)
            if version == 3:
                _require(set(db.execute("SELECT * FROM routes")) == routes
                         and set(db.execute("SELECT * FROM approvals")) == approvals)
        _require(receiver_host._identity(file) == identity)
    _require(live.check_provision(cfg) is True and config.load_config(path) == cfg)


def main(argv=None) -> int:
    """Strict CLI; no dynamic imports, untrusted argument echo or automatic retries."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        _require(len(args) in (2, 3))
        path = config._pilot_path(args[1])
        if len(args) == 2 and args[0] == "--generate":
            _generate(path)
            code = "GENERATED_NO_GRANTS"
        elif args[0] == "--provision" and args[2:] == ["--approve-two-tasks"]:
            _provision(path)
            code = "PROVISIONED_NO_RUN"
        elif len(args) == 2 and args[0] == "--check":
            _check(path)
            code = "PILOT15H_OFFLINE"
        else:
            raise ValueError("unsupported operation")
    except Exception:
        print('{"status":"HOLD","code":"PILOT15H_ERROR"}', flush=True)
        return 2
    print(json.dumps({"status": "OK", "code": code}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
