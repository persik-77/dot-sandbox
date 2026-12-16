"""A single, read-only Dot 3 accessibility observation, never admission.

The trusted caller owns the exclusive lane and supplies validated v2 controls
and the two read ports with the signatures of driver._xwindow and _access.
There is no default display, bus, command-line mode or UI action here.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Callable

from . import driver


@dataclass(frozen=True, slots=True)
class Probe:
    """Only fixed labels may leave the observation. No pin, UI data or errors."""
    status: str
    stage: str
    code: str

    def __bool__(self):
        # Even a HOLD dataclass would otherwise be truthy at a boolean gate.
        raise TypeError("diagnostic only; inspect status")


class _Trace:
    stage = "BINDING"
    code = "UNVERIFIED"

    def stop(self, code):
        self.code = code
        raise ValueError(driver._HOLD)


# No action or editable interface. clear_cache only invalidates the client's
# local accessibility cache, as required by the driver's PID-bound document().
_READS = frozenset({
    "clear_cache", "get_accessible_id", "get_attributes", "get_character_count",
    "get_child_at_index", "get_child_count", "get_description",
    "get_document_attribute_value", "get_document_iface", "get_n_selections",
    "get_name", "get_process_id", "get_role", "get_state_set", "get_text",
    "get_text_iface",
})
_NUMERIC = {
    "get_child_count": "CHILD_COUNT", "get_character_count": "CHARACTER_COUNT",
    "get_n_selections": "SELECTION_COUNT", "get_process_id": "PID",
}
_CHILD_STAGE = {"DESKTOP": "APPLICATION", "APPLICATION": "FRAME",
                "HISTORY": "USER_ROW"}


class _Read:
    """Instrument the original reads in place: never ask for a second count."""

    def __init__(self, value, tree, stage):
        self.value, self.tree, self.stage = value, tree, stage

    def __getattr__(self, name):
        if name not in _READS:
            raise AttributeError(name)
        return partial(self._call, name)

    def _call(self, name, *args):
        trace = self.tree.trace
        trace.stage = self.stage
        driver._time_left(self.tree.deadline)
        try:
            result = getattr(self.value, name)(*args)
        except Exception:
            trace.stop("READ_ERROR")
        if name in _NUMERIC:
            label = _NUMERIC[name]
            if type(result) is not int:
                trace.stop(label + "_INVALID")
            if result == -1:
                trace.stop(label + "_MINUS_ONE")
            if result < 0:
                trace.stop(label + "_INVALID")
            if name == "get_child_count" and result > self.tree.remaining:
                trace.stop("TREE_BUDGET")
        driver._time_left(self.tree.deadline)
        if name == "get_child_at_index":
            if result is None:
                trace.stop("MISSING_CHILD")
            return _Read(result, self.tree, _CHILD_STAGE.get(self.stage, self.stage))
        if name in {"get_document_iface", "get_text_iface"}:
            if result is None:
                trace.stop("MISSING_INTERFACE")
            stage = self.stage
            if name == "get_text_iface":
                stage = "EDITOR" if stage == "COMPOSER" else "USER_TEXT"
            return _Read(result, self.tree, stage)
        return result


class _Tree(driver._Tree):
    """Reuse the shipped binding, traversal, history and composer checks."""

    def __init__(self, api, deadline, trace):
        self.trace = trace

        def desktop(index):
            trace.stage = "DESKTOP"
            driver._time_left(deadline)
            return _Read(api.get_desktop(index), self, "DESKTOP")

        super().__init__(SimpleNamespace(StateType=api.StateType, get_desktop=desktop), deadline)

    def document(self, *args):
        doc, pin = super().document(*args)
        doc.stage = "DOCUMENT"
        return doc, pin

    def history(self, log):
        log.stage = "HISTORY"
        return super().history(log)

    def composer(self, form):
        form.stage = "COMPOSER"
        return super().composer(form)


def preflight(lane: driver.Lane, pin: str, *, timeout_ms: int,
              xwindow: Callable, access: Callable) -> Probe:
    """Observe exactly once, with one shared time budget and no effect path.

    CHECKED means only that the full observation was idle and had no draft.
    It cannot be used as a readiness ticket, a grant, or proof of delivery.
    """
    trace = _Trace()
    deadline = None
    try:
        driver.validate_binding(lane, pin)
        driver._need(type(timeout_ms) is int and 1 <= timeout_ms <= 30000
                     and callable(xwindow) and callable(access))
        target = driver._WINDOW.fullmatch(lane.window)
        deadline = time.monotonic() + timeout_ms / 1000
        trace.stage = "EXCLUSIVE"
        with driver._exclusive(deadline):
            trace.stage = "WINDOW_BEFORE"
            window = xwindow(target, deadline)
            driver._need(type(window) is str and window == lane.window)
            driver._time_left(deadline)
            trace.stage = "ACCESS"
            tree = _Tree(access(deadline), deadline, trace)
            view = tree.read(target, lane, pin, window).view
            trace.stage = "WINDOW_AFTER"
            driver._time_left(deadline)
            after = xwindow(target, deadline)
            driver._need(type(after) is str and after == window)
            driver._time_left(deadline)
            trace.stage = "SNAPSHOT"
            if view.busy:
                trace.stop("BUSY")
            if view.has_draft or view.draft != "":
                trace.stop("DRAFT")
    except Exception:
        if trace.code == "UNVERIFIED" and deadline is not None and time.monotonic() >= deadline:
            trace.code = "DEADLINE"
        return Probe("HOLD", trace.stage, trace.code)
    return Probe("CHECKED", "SNAPSHOT", "OBSERVATION_ONLY")
