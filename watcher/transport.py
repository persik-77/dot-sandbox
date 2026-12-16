"""One pinned, operator-authorized X11 lane for ReceiverHost v2 (Python 3.10+).

No UI discovery, REF imports, shell, polling, clipboard cleanup or retries.
An operator supplies a *trusted* Driver. Normal use is through ReceiverHost,
whose durable INTENT/CHECKING fences and watchdog also cover process restarts.
Direct calls are for trusted offline fixtures, not a second dispatch path.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Protocol

from .coordinator import Ack, Request, _matches, _OFFER
from .receiver_host import (
    Confirmation, Delivery, Lane, Pending, Readiness, _label,
)


@dataclass(frozen=True, slots=True)
class Row:
    """Last committed user row. seq is persistent, increasing and chat-local."""
    seq: int
    message_id: str
    role: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One coherent observation, not a projection of requested settings."""
    lane: Lane
    pin: str = field(repr=False)
    busy: bool
    draft: str = field(repr=False)
    has_draft: bool
    row: Row | None  # None only for a positively known empty user history
    # Native snapshots include every ordered (ID, role), never message bodies.
    # None preserves the smaller contract of the injected offline drivers.
    history: tuple[tuple[str, str], ...] | None = field(default=None, repr=False)

    def __eq__(self, other: object) -> bool:
        # Equality describes what was observed, not whether it is an
        # authorized lane. In particular two observations of the same
        # *foreign* plugin can be compared without granting it admission.
        return (_comparable(self) and _comparable(other)
                and self.lane == other.lane and self.pin == other.pin
                and self.busy is other.busy and self.has_draft is other.has_draft
                and self.draft == other.draft and self.row == other.row
                and self.history == other.history)


class Driver(Protocol):
    """Bounded, synchronous, exclusive access to an operator-approved context.

    observe is read-only. Report actual window, chat title, full pin, exact
    plugin identity (including independent verification of the full menu
    row/selection), activity, composer content WITHOUT the plugin chip, and
    last committed user row. An ambiguous OCR match, unavailable history,
    lost focus, a pause, or a stale clipboard sentinel is NOT evidence;
    raise on unknown state. Never navigate, clear or overwrite a draft.

    For BOTH actions atomically compare the complete current state with
    expected and require allowed() is True at the point of action. The
    driver owns that critical section and must also honor operator inhibits.
    It must not schedule, retry or act after the absolute monotonic deadline,
    including if blocked. If these guarantees are unavailable, do not connect.
    paste inserts the exact text (no submission); press_return submits ONCE
    and returns its genuine stable row ID, never a guess or local click ID.
    No driver method may rely on assertions for safety or log private fields.
    """
    def observe(self, deadline: float) -> Snapshot: ...

    def paste(self, expected: Snapshot, text: str, deadline: float,
              allowed: Callable[[], bool]) -> bool: ...

    def press_return(self, expected: Snapshot, deadline: float,
                     allowed: Callable[[], bool]) -> str: ...


_ROW_ID = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,47}")
_TOKEN = re.compile(r"x11v2\.(0|[1-9][0-9]{0,18})\.[0-9a-f]{64}")
_LAB = re.compile(r"(?<![a-z0-9])(?:dot[-_ ]?)?lab[0-9]*(?![a-z0-9])", re.I | re.ASCII)
_NOT_READY = Readiness("", "", "", "", False, True, True)
_HOLD = Delivery(False, None, "HOLD")


def _lane(value: Lane) -> bool:
    return (type(value) is Lane and type(value.dot) is str
            and value.dot in {"3", "4", "9"}
            and type(value.plugin) is str and value.plugin == f"Dot Sandbox {value.dot}"
            and all(_label(s) and not _LAB.search(s)
                    for s in (value.window, value.chat_title)))


def _row_id(value) -> bool:
    return type(value) is str and _ROW_ID.fullmatch(value) is not None


def _row(value) -> bool:
    return (type(value) is Row and type(value.seq) is int and 1 <= value.seq < 2**63
            and _row_id(value.message_id) and type(value.role) is str
            and value.role == "user" and type(value.text) is str and bool(value.text))


def _history_matches(view: Snapshot) -> bool:
    history = view.history
    if history is None:
        return True
    if type(history) is not tuple or len(history) > 1024:
        return False
    ids, last = set(), None
    for pos, entry in enumerate(history, 1):
        if type(entry) is not tuple or len(entry) != 2:
            return False
        key, role = entry
        if (not _row_id(key) or key in ids or type(role) is not str
                or role not in {"assistant", "user"}):
            return False
        ids.add(key)
        if role == "user":
            last = (pos, key)
    if view.row is None:
        return not history
    return last == (view.row.seq, view.row.message_id)


def _comparable(view) -> bool:
    # Never let 0/1 stand in for False/True or invoke foreign equality hooks.
    return (type(view) is Snapshot and type(view.lane) is Lane
            and all(type(value) is str for value in (
                view.lane.dot, view.lane.window, view.lane.chat_title, view.lane.plugin,
                view.pin, view.draft))
            and type(view.busy) is bool and type(view.has_draft) is bool
            and (view.row is None or _row(view.row)) and _history_matches(view))


def _snapshot(view) -> bool:
    return _comparable(view) and _lane(view.lane)


def _text(value) -> bool:
    return (type(value) is str and bool(value.strip())
            and all(c == "\n" or c.isprintable() for c in value))


def _copy(view: Snapshot) -> Snapshot:
    return replace(view, lane=replace(view.lane),
                   row=None if view.row is None else replace(view.row))


class _Budget:
    """Shorten, never extend, the existing v2 phase and revocable grant."""

    def __init__(self, seconds: float):
        self.offer = _OFFER.get()
        self.deadline = time.monotonic() + seconds
        if self.offer is not None:
            self.deadline = min(self.deadline, self.offer.phase.cutoff)

    def valid(self) -> bool:
        return (time.monotonic() < self.deadline
                and self.offer is _OFFER.get()
                and (self.offer is None or self.offer.allowed() is True)
                and time.monotonic() < self.deadline)

    def check(self) -> None:
        if not self.valid():
            raise TimeoutError

    def action(self, method, view, *args):
        # A retained callback cannot authorize a later action. Even a driver
        # returning nominal success without consulting it is not trusted.
        active, checked, denied = True, False, False

        def allowed() -> bool:
            nonlocal checked, denied
            if not active or denied:
                return False
            denied = True
            if not self.valid():
                return False
            checked, denied = True, False
            return True

        self.check()
        try:
            result = method(_copy(view), *args, self.deadline, allowed)
        finally:
            active = False
        self.check()
        if not checked or denied:
            raise ValueError
        return result


class Transport:
    """One driver per pinned lane. HOLD on any uncertainty, never re-send."""

    def __init__(self, driver: Driver, lane: Lane, pin: str, *, timeout_ms: int = 15000):
        if not (_lane(lane) and type(pin) is str and 0 < len(pin) <= 4096
                and pin.isprintable() and not any(c.isspace() for c in pin)
                and type(timeout_ms) is int and 1 <= timeout_ms <= 30000
                and all(callable(getattr(driver, method, None))
                        for method in ("observe", "paste", "press_return"))):
            raise ValueError("invalid pinned transport")
        self._driver, self._lane, self._pin = driver, replace(lane), pin
        self._seconds = timeout_ms / 1000
        self._lock = threading.Lock()
        self._ticket: tuple[Snapshot, _Budget] | None = None
        self._pending: str | None = None
        self._blocked = False
        self._sent: set[bytes] = set()
        self._checked: set[str] = set()
        self._ids: set[str] = set()

    def _observe(self, budget: _Budget) -> Snapshot:
        budget.check()
        view = self._driver.observe(budget.deadline)
        budget.check()
        if not _snapshot(view) or view.lane != self._lane or view.pin != self._pin:
            raise ValueError
        return _copy(view)

    def _token(self, budget: _Budget, before: int, row_id: str, text: str,
               history: tuple[tuple[str, str], ...] | None) -> str:
        # Compact opaque v2 ID. The durable baseline survives a fresh process.
        # Hash the actual driver ID, don't store pins or message bodies in SQLite.
        offer = budget.offer
        binding = None
        if offer is not None:
            r = offer.request
            binding = [offer.source, r.key, r.kind, r.task_hash, r.author,
                       r.code, r.next_id, r.digest]
        lane = self._lane
        fields = ["x11v2", binding, lane.dot, lane.window, lane.chat_title,
                  lane.plugin, self._pin, before, row_id, text]
        if history is not None:
            # Commit to every prior identity and role, including assistant
            # rows after the last user. This also pins the exact new position.
            fields.extend(("history-prefix-v1", history))
        data = json.dumps(fields, separators=(",", ":"), ensure_ascii=True)
        return f"x11v2.{before}." + hashlib.sha256(data.encode("ascii")).hexdigest()

    def readiness(self, lane: Lane) -> Readiness:
        if not self._lock.acquire(blocking=False):
            return _NOT_READY
        try:
            self._ticket = None
            if self._blocked or self._pending is not None or not _lane(lane) or lane != self._lane:
                return _NOT_READY
            budget = _Budget(self._seconds)
            view = self._observe(budget)
            actual = view.lane
            result = Readiness(actual.dot, actual.window, actual.chat_title, actual.plugin,
                               view.draft == "", view.has_draft, view.busy)
            budget.check()
            if result.input_empty and not result.has_draft and not result.busy:
                self._ticket = view, budget
            return result
        except Exception:
            return _NOT_READY
        finally:
            self._lock.release()

    def send(self, lane: Lane, text: str) -> Pending | Delivery:
        if not self._lock.acquire(blocking=False):
            return _HOLD
        try:
            ticket, self._ticket = self._ticket, None
            if self._blocked or self._pending is not None or ticket is None:
                return _HOLD
            self._blocked = True
            initial, ready = ticket
            budget = _Budget(self._seconds)
            if (not _lane(lane) or lane != self._lane or not _text(text)
                    or ready.offer is not budget.offer
                    or (ready.offer is None and not ready.valid())):
                return _HOLD
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            if digest in self._sent:
                return _HOLD
            self._sent.add(digest)

            # Re-observe before typing. No focus switch or draft removal.
            empty = self._observe(budget)
            if empty != initial:
                return _HOLD
            if budget.action(self._driver.paste, empty, text) is not True:
                return _HOLD
            own = self._observe(budget)
            if own != replace(empty, draft=text, has_draft=True):
                return _HOLD
            raw_id = budget.action(self._driver.press_return, own)
            if (not _row_id(raw_id) or raw_id in self._ids
                    or (own.row is not None and raw_id == own.row.message_id)
                    # No valid append can reuse a prior user or assistant ID.
                    or (own.history is not None and any(key == raw_id for key, _ in own.history))):
                return _HOLD
            self._ids.add(raw_id)
            before = 0 if own.row is None else own.row.seq
            token = self._token(budget, before, raw_id, text, own.history)
            budget.check()
            self._pending, self._blocked = token, False
            return Pending(token)
        except Exception:
            return _HOLD
        finally:
            self._lock.release()

    def confirm(self, request: Request, lane: Lane, text: str,
                message_id: str) -> Confirmation | None:
        """One read, including on v2 recovery. A busy reply can follow delivery."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            self._ticket = None
            if self._blocked or (type(message_id) is str and message_id in self._checked):
                return None
            self._blocked = True
            if type(message_id) is not str:
                return None
            self._checked.add(message_id)
            budget = _Budget(self._seconds)
            match = _TOKEN.fullmatch(message_id)
            if (not match or (self._pending is not None and self._pending != message_id)
                    or not _lane(lane) or lane != self._lane or not _text(text)
                    or type(request) is not Request or type(request.kind) is not str
                    or request.kind != "ISSUE" or request.code is not None):
                return None
            if budget.offer is not None and not _matches(
                    Ack(request, "ACCEPTED"), budget.offer.request):
                return None
            before = int(match[1])
            view = self._observe(budget)
            row = view.row
            if (view.draft != "" or view.has_draft or row is None or row.seq <= before
                    or row.text != text):
                return None
            # Replies after the committed row are allowed. A displaced row or
            # substituted prefix cannot acknowledge the original reservation.
            prefix = None if view.history is None else view.history[:row.seq - 1]
            if self._token(budget, before, row.message_id, text, prefix) != message_id:
                return None
            budget.check()
            self._pending, self._blocked = None, False
            return Confirmation(replace(request), message_id)
        except Exception:
            return None
        finally:
            self._lock.release()
