"""Local-only CLI; no installer, live worker connector, or arbitrary plugin loading."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import signal
import sqlite3
import sys
from threading import Event
import time

from . import __version__, tick
from .contract import MAX_JSON, read_json, snapshot_shape
from .journal import JournalError, JournalWriter
from .service import run_once
from .storage import Storage, StorageError

_FENCE_ERRORS = frozenset({"WRITER_BUSY", "WRITER_FENCE_UNAVAILABLE", "WRITER_FENCE_LOST"})


def _emit(value: object, *, stream=None) -> None:
    print(json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False),
          file=sys.stdout if stream is None else stream, flush=True)


def _database(value: str) -> str:
    if not Path(value).is_absolute():
        raise argparse.ArgumentTypeError("database must be an absolute path")
    return value


def _poll(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("poll seconds must be an integer") from None
    if not 1 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("poll seconds must be between 1 and 3600")
    return seconds


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ap_service", allow_abbrev=False)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tick", help="evaluate one v1 JSON snapshot on stdin (pure)",
                        allow_abbrev=False)
    for name in ("init-db", "check-db", "admit", "enqueue", "serve"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--database", type=_database, required=True)
        if name == "serve":
            cmd.add_argument("--poll-seconds", type=_poll, default=5)
            cmd.add_argument("--once", action="store_true", help="record one local observation cycle")
    return parser


def _stdin_snapshot() -> object:
    return read_json(sys.stdin.buffer.read(MAX_JSON + 1))


def _admissible(snapshot: object) -> bool:
    # JSON admission creates an initial task only. It is not a trusted observation
    # channel for provider receipts, checkpoint attestations, or existing progress.
    return (snapshot_shape(snapshot) and snapshot["revision"] == 0
            and snapshot["attempt"] == 0 and snapshot["status"] == "PENDING"
            and not snapshot["checkpoint"] and not snapshot["history"]
            and not snapshot["evidence"] and not snapshot["artifacts"]
            and "recovery_boot_id" not in snapshot["policy"])


def _serve(database: str, *, interval: int, once: bool) -> int:
    if once:
        with JournalWriter(database, initialize=False) as writer:
            _emit(asdict(run_once(writer, now_utc=int(time.time()))))
        return 0
    stopped = Event()

    def stop(_signal, _frame):
        stopped.set()

    previous = {}
    high_water = None
    try:
        for name in (signal.SIGTERM, signal.SIGINT):
            previous[name] = signal.signal(name, stop)
        with JournalWriter(database, initialize=False) as writer:
            while not stopped.is_set():
                current = int(time.time())
                high_water = current if high_water is None else max(high_water, current)
                report = run_once(writer, now_utc=current, clock_regressed=current < high_water)
                if report.appended or report.held_unwritten:
                    _emit(asdict(report))
                stopped.wait(interval)
    finally:
        for name, old_handler in previous.items():
            signal.signal(name, old_handler)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "tick":
            _emit(tick(_stdin_snapshot()))
        elif args.command == "check-db":
            _emit({"schema_version": Storage(args.database).check()})
        elif args.command == "init-db":
            with JournalWriter(args.database, initialize=True):
                pass
            _emit({"initialized": True})
        elif args.command == "enqueue":
            from .integration import enqueue
            snapshot = _stdin_snapshot()
            if (type(snapshot) is not dict or not snapshot_shape(snapshot) or snapshot['revision'] != 0
                    or snapshot['attempt'] != 1 or snapshot['status'] != 'ready'
                    or any(snapshot[k] for k in ('history','checkpoint','artifacts','evidence'))
                    or not snapshot['policy'].keys() <= {'scope','checkpoint','evidence','recovery','mode','schedule'}
                    or tick(snapshot)['action'] not in ('WAIT','CHECK')):
                raise ValueError('only initial local work')
            with JournalWriter(args.database, initialize=False) as writer:
                created = enqueue(writer, snapshot)
            _emit({'admitted':created})
        elif args.command == "admit":
            snapshot = _stdin_snapshot()
            if not _admissible(snapshot):
                raise ValueError("unapproved initial snapshot")
            with JournalWriter(args.database, initialize=False) as writer:
                created = writer.admit(snapshot)
            _emit({"admitted": created})
        elif args.command == "serve":
            return _serve(args.database, interval=args.poll_seconds, once=args.once)
        return 0
    except JournalError as error:
        _emit({"error": error.code}, stream=sys.stderr)
        return 3 if error.code in _FENCE_ERRORS else 2
    except StorageError as error:
        _emit({"error": error.code}, stream=sys.stderr)
        return 2
    except (ValueError, OSError, sqlite3.Error):
        _emit({"error": "invalid_input_or_state"}, stream=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
