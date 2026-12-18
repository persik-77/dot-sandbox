"""One-writer observation loop. Proposals are not authorizations or deliveries."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from .adapters import PackageAdapters
from .contract import MAX_UINT, canonical_json, hold, snapshot_shape, uint
from .engine import evaluate_tick, tick
from .journal import JournalError, Receipt

_TASK_SCOPED = frozenset({"STALE_REVISION", "SNAPSHOT_CONFLICT", "TASK_NOT_ADMITTED",
                          "CLOCK_REGRESSION", "INVALID_TASK_KEY", "REVISION_EXHAUSTED"})


class ObservationWriter(Protocol):
    def list_task_keys(self) -> list[tuple[str, str]]: ...
    def load(self, project_id: str, task_id: str) -> dict | None: ...
    def latest_event(self, project_id: str, task_id: str) -> dict | None: ...
    def record(self, snapshot: dict, decision: dict, *, event_id: str) -> Receipt: ...


@dataclass(frozen=True)
class CycleReport:
    considered: int
    appended: int
    unchanged: int
    held_unwritten: int


def _projection(value: dict, ignored: frozenset[str]) -> str:
    return canonical_json({key: item for key, item in value.items() if key not in ignored})


def _same_observation(latest: dict | None, snapshot: dict, verdict: dict) -> bool:
    if latest is None:
        return False
    if latest["revision"] != snapshot["revision"]:
        raise JournalError("JOURNAL_CORRUPT")
    return (_projection(latest["snapshot"], frozenset({"revision", "now_utc"}))
            == _projection(snapshot, frozenset({"revision", "now_utc"}))
            and _projection(latest["decision"], frozenset({"revision"}))
            == _projection(verdict, frozenset({"revision"})))


def _event_id(snapshot: dict, verdict: dict) -> str:
    # NUL cannot occur literally within canonical JSON. The identity includes the
    # CAS input and decision, not an external invocation or a provider run ID.
    material = (b"ap-service-tick/v1\0" + canonical_json(snapshot).encode("ascii")
                + b"\0" + canonical_json(verdict).encode("ascii"))
    return sha256(material).hexdigest()


def run_once(writer: ObservationWriter, *, now_utc: int,
             packages: PackageAdapters | None = None,
             clock_regressed: bool = False, fleet=None) -> CycleReport:
    """Observe admitted tasks in canonical order, with no side-effect adapter.

    An uncertain write is global for this writer and must escape the loop.
    A scoped CAS conflict leaves that task untouched and does not block others.
    """
    if not uint(now_utc) or type(clock_regressed) is not bool:
        raise ValueError("invalid observing clock")
    considered = appended = unchanged = held_unwritten = 0
    for project_id, task_id in sorted(writer.list_task_keys()):
        considered += 1
        try:
            row = writer.load(project_id, task_id)
            if (row is None or not snapshot_shape(row)
                    or (row["project_id"], row["task_id"]) != (project_id, task_id)
                    or row["revision"] == MAX_UINT):
                held_unwritten += 1
                continue
            canonical_json(row)
            latest = writer.latest_event(project_id, task_id)
        except JournalError as error:
            if error.code not in _TASK_SCOPED | {"JOURNAL_CORRUPT"}:
                raise
            held_unwritten += 1
            continue
        except ValueError:
            held_unwritten += 1
            continue

        snapshot: dict = dict(row)
        if clock_regressed or now_utc < row["now_utc"]:
            # Never fake an advancing wall clock to clear a deadline/time gate.
            verdict = hold(snapshot, "clock_regressed")
        else:
            snapshot["now_utc"] = now_utc
            if snapshot['status'] == 'AP060_QUEUE':
                from .integration import observe
                verdict = observe(snapshot, fleet=fleet)
            else:
                verdict = tick(snapshot) if packages is None else evaluate_tick(snapshot, packages=packages)
        try:
            if _same_observation(latest, snapshot, verdict):
                unchanged += 1
                continue
        except (JournalError, KeyError, AttributeError, TypeError, ValueError):
            # A local observation cannot be reconciled with this task's head.
            held_unwritten += 1
            continue
        try:
            receipt = writer.record(snapshot, verdict, event_id=_event_id(snapshot, verdict))
            if receipt.replayed:
                unchanged += 1
            else:
                appended += 1
        except JournalError as error:
            if error.code not in _TASK_SCOPED:
                raise
            held_unwritten += 1
    return CycleReport(considered, appended, unchanged, held_unwritten)
