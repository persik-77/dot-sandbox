"""One operator-pinned Dot 3 window, Linux X11 and AT-SPI2.

No discovery of a destination, navigation, focus changes, clipboard, keyboard
injection, logging or retries. Run ONLY inside live's exclusive lane lease, in
a dedicated local desktop where the operator has verified the accessibility
contract below and synchronous bounded effects. AT-SPI is not a transaction
manager: it cannot exclude another human, another desktop client or a
delayed effect at the application. Do not arm such a session.

The strict profile is deliberate. In particular a visible bubble without an
author, a persistent ID, absolute position and positive commit evidence is
not an acknowledgement. Unsupported clients must HOLD, not guess.
"""
from __future__ import annotations

import math
import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace

from .receiver_host import Lane, _label
from .transport import Row, Snapshot, _lane, _row_id, _snapshot, _text

_WINDOW = re.compile(r"X11:(0|[1-9][0-9]{0,4}):([1-9][0-9]{0,9}):([1-9][0-9]{0,9}):(.+)")
_PIN = re.compile(r"https://chatgpt\.com(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+/?")
_PLUGIN = "Dot Sandbox 3"
_DESCRIPTION = "Isolated code-only workspace for Dot 3"
_MESSAGE_ID = re.compile(
    r"(?:message-|turn-)?[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.ASCII | re.I)
_LOCK = threading.Lock()  # includes the process-global AT-SPI timeout
_HOLD = "unverified operator context"
_CALL_MS = 500
_BUS = re.compile(r"unix:(path|abstract)=([A-Za-z0-9_./-]{1,107})(?:,guid=[0-9a-fA-F]{32})?")


def _need(condition):
    if not condition:
        raise ValueError(_HOLD)


def validate_binding(lane: Lane, pin: str) -> None:
    """Pure check; neither imports GUI libraries nor opens a display."""
    _need(_lane(lane) and lane.dot == "3" and lane.plugin == _PLUGIN)
    match = _WINDOW.fullmatch(lane.window)
    _need(match and int(match[2]) <= 0xffffffff and int(match[3]) <= 0x7fffffff
          and _label(match[4]))
    _need(type(pin) is str and len(pin) <= 4096 and _PIN.fullmatch(pin))


def _time_left(deadline, reserve=0.0):
    _need(type(deadline) in (float, int) and math.isfinite(deadline)
          and time.monotonic() + reserve < deadline)


@contextmanager
def _exclusive(deadline):
    if not _LOCK.acquire(blocking=False):
        raise ValueError(_HOLD)
    try:
        _time_left(deadline)
        yield
        _time_left(deadline)
    except Exception:
        # Never pass UI contents, private URL, driver exceptions or paths up.
        raise ValueError(_HOLD) from None
    finally:
        _LOCK.release()


def _xwindow(target, deadline):
    """EWMH owner, active window AND keyboard focus. Read that XID only."""
    from Xlib import X, Xatom, display

    _time_left(deadline)
    _session_bus()
    local = ":" + target[1]
    _need(os.environ.get("DISPLAY") == local)
    connection = display.Display(local)
    try:
        def prop(window, key, kind, fmt, limit):
            _time_left(deadline)
            atom = connection.intern_atom(key, only_if_exists=True)
            _need(atom and kind)
            item = window.get_property(atom, kind, 0, limit, delete=False)
            _need(item is not None and item.property_type == kind
                  and item.format == fmt and item.bytes_after == 0)
            return item.value

        root = connection.screen().root
        active, = prop(root, "_NET_ACTIVE_WINDOW", Xatom.WINDOW, 32, 1)
        _need(active == int(target[2]) == connection.get_input_focus().focus.id)
        window = connection.create_resource_object("window", active)
        _need(window.get_attributes().map_state == X.IsViewable)
        pid, = prop(window, "_NET_WM_PID", Xatom.CARDINAL, 32, 1)
        _need(pid == int(target[3]))
        utf8 = connection.intern_atom("UTF8_STRING", only_if_exists=True)
        title = bytes(prop(window, "_NET_WM_NAME", utf8, 8, 128)).decode("utf-8")
        _need(title == target[4])
        return f"X11:{local[1:]}:{active}:{pid}:{title}"
    finally:
        connection.close()


def _local_bus(address):
    # Recheck the dotthird syntax at use, not only in the dependency probe.
    # This is not proof of session ownership or isolation.
    match = _BUS.fullmatch(address) if type(address) is str else None
    _need(match)
    kind, name = match.groups()
    _need(kind != "path" or name.startswith("/"))
    _need(all(part not in ("", ".", "..") for part in name.removeprefix("/").split("/")))
    _need(name not in ("/run/dbus/system_bus_socket", "/var/run/dbus/system_bus_socket"))
    if name.startswith(("/run/user/", "/var/run/user/")):
        runtime = name.removeprefix("/var")
        prefix = f"/run/user/{os.geteuid()}/"
        _need(runtime.startswith(prefix) and runtime != prefix + "bus")


def _session_bus():
    _local_bus(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
    if "AT_SPI_BUS_ADDRESS" in os.environ:
        _local_bus(os.environ["AT_SPI_BUS_ADDRESS"])


def _access(deadline):
    """Use only the operator's existing local desktop accessibility service."""
    _session_bus()
    _time_left(deadline)
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    _time_left(deadline)
    Atspi.set_timeout(_CALL_MS, _CALL_MS)
    result = Atspi.init()
    _need(type(result) is int and result in (0, 1))
    _time_left(deadline)
    return Atspi


def _one(items):
    iterator = iter(items)
    obj = next(iterator, None)
    _need(obj is not None and next(iterator, None) is None)
    return obj


def _role(node):
    return node.get_role().value_nick


def _pid(node):
    value = node.get_process_id()
    _need(type(value) is int and 0 < value <= 0x7fffffff)
    return value


def _count_is(value, expected):
    return type(value) is int and value == expected


def _plain_text(node):
    """Never infer an empty field from missing text, a placeholder or a chip."""
    text = node.get_text_iface()
    count = text.get_character_count()
    _need(type(count) is int and 0 <= count <= 65536)
    value = text.get_text(0, -1)
    _need(type(value) is str and len(value) == count and "\ufffc" not in value)
    return value


@dataclass(frozen=True, slots=True, repr=False)
class _Reading:
    view: Snapshot
    history: tuple
    editor: object
    send: object | None


_BUTTONS = {"push-button", "button", "toggle-button"}
_OPTIONS = {"check-menu-item", "radio-menu-item", "menu-item", "list-item", "option"}
_SEND = {"Send message", "Send prompt"}
_STOP = {"Stop generating", "Stop streaming"}
_VOICE = {"Start voice mode", "Voice mode"}
_TOOLS = {"Add files", "Add files and more", "Dictate", "Tools"}
_OBSTRUCTIONS = {"password-text", "dialog", "alert", "file-chooser", "document-frame"}
_DOCUMENTS = {"document-web"}


class _Tree:
    """Bounded traversal. Do not read names or text in other applications."""

    def __init__(self, api, deadline):
        self.api = api
        self.deadline = deadline
        self.remaining = 1024

    def children(self, node):
        _time_left(self.deadline)
        count = node.get_child_count()
        _need(type(count) is int and 0 <= count <= self.remaining)
        self.remaining -= count
        for index in range(count):
            _time_left(self.deadline)
            child = node.get_child_at_index(index)
            _need(child is not None)
            yield child

    def state(self, node, key):
        states = node.get_state_set()
        _need(states.contains(self.api.StateType.DEFUNCT) is False)
        result = states.contains(getattr(self.api.StateType, key))
        _need(type(result) is bool)
        return result

    def shown(self, node):
        return self.state(node, "SHOWING") and self.state(node, "VISIBLE")

    def walk(self, node, stop, depth=0):
        _need(depth < 24)
        for child in self.children(node):
            role = _role(child)
            if role in _OBSTRUCTIONS and self.shown(child):
                raise ValueError(_HOLD)
            yield child
            if role not in stop:
                yield from self.walk(child, stop, depth + 1)

    def document(self, pid, xid, title, pin):
        desktop = self.api.get_desktop(0)
        app = _one(a for a in self.children(desktop) if _pid(a) == pid)
        app.clear_cache()
        # PID is checked before looking at the app; only the active frame
        # contributes a name. Never search titles on the rest of the desktop.
        frames = list(self.children(app))
        frame = _one(c for c in frames if self.state(c, "ACTIVE"))
        _need(_role(frame) == "frame" and _pid(frame) == pid and self.shown(frame))
        attrs = frame.get_attributes()
        ids = [attrs[k] for k in ("window-id", "xid") if k in attrs]
        # With no exposed native ID there must be exactly one top-level
        # window for this PID. Active + matching name alone cannot disambiguate.
        _need((ids or len(frames) == 1) and all(v == str(xid) for v in ids)
              and frame.get_name() == title)
        doc = _one(c for c in self.walk(frame, _DOCUMENTS)
                   if _role(c) in _DOCUMENTS and self.shown(c))
        observed = doc.get_document_iface().get_document_attribute_value("DocURL")
        _need(type(observed) is str and observed == pin)
        return doc, observed

    def history(self, log):
        """Require complete AX positions; never use a child index as seq."""
        rows = list(self.children(log))
        if (len(rows) == 1 and _role(rows[0]) == "status-bar"
                and self.shown(rows[0]) and rows[0].get_name() == "No messages yet"):
            return (), None
        _need(rows)
        history, ids = [], set()
        last = None
        for position, row in enumerate(rows, 1):
            _time_left(self.deadline)
            _need(_role(row) in {"article", "list-item"} and self.state(row, "VISIBLE"))
            attrs = row.get_attributes()
            _need(attrs.get("posinset") == str(position)
                  and attrs.get("setsize") == str(len(rows)))
            message_id = row.get_accessible_id()
            _need(_row_id(message_id) and _MESSAGE_ID.fullmatch(message_id))
            uuid = message_id[-36:].lower()
            _need(uuid not in ids and uuid != "00000000-0000-0000-0000-000000000000")
            ids.add(uuid)
            author = row.get_name()
            if author in {"You", "You said:", "User"}:
                role = "user"
                last = row, int(attrs["posinset"]), message_id
            else:
                _need(author in {"Dot", "Dot said:", "Assistant", "ChatGPT", "ChatGPT said:"})
                role = "assistant"
            history.append((message_id, role))
        _need(last is not None)
        row, seq, message_id = last
        _need(self.shown(row) and not self.state(row, "BUSY"))
        parts = list(self.children(row))
        _need(all(_role(p) in {"status-bar", "paragraph", "text", "heading"} | _BUTTONS
                  for p in parts))
        status = _one(p for p in parts if _role(p) == "status-bar")
        body = _one(p for p in parts if _role(p) in {"paragraph", "text"})
        _need(self.shown(status) and status.get_name() in {"Sent", "Delivered"}
              and self.shown(body))
        value = _plain_text(body)
        _need(value)
        return tuple(history), Row(seq, message_id, "user", value)

    def composer(self, form):
        nodes = list(self.walk(form, _BUTTONS | _OPTIONS | {"entry", "text"}))
        # The complete set of controls is part of the approved profile. In
        # particular another chip, queued draft, file, edit or reply is not
        # equivalent to an empty editor.
        _need(all(_role(n) in _BUTTONS | _OPTIONS |
                  {"entry", "text", "panel", "section", "grouping", "menu", "list-box",
                   "filler", "toolbar", "generic"} for n in nodes))
        editor = _one(n for n in nodes if _role(n) in {"entry", "text"})
        _need(editor.get_accessible_id() == "prompt-textarea" and self.shown(editor)
              and all(self.state(editor, s) for s in ("FOCUSED", "EDITABLE", "ENABLED", "SENSITIVE"))
              and _count_is(editor.get_text_iface().get_n_selections(), 0))
        draft = _plain_text(editor)
        buttons = [n for n in nodes if _role(n) in _BUTTONS]
        _need(all(self.shown(n) for n in buttons))
        names = {_PLUGIN, "Remove " + _PLUGIN}
        _need(all(n.get_name() in names | _SEND | _STOP | _VOICE | _TOOLS for n in buttons))
        chip = _one(n for n in buttons if n.get_name() in names)
        plugin = chip.get_name().removeprefix("Remove ")
        # Independent selection evidence, not the editor text or a prefix.
        selected = _one(n for n in nodes if _role(n) in _OPTIONS
                        and (self.state(n, "SELECTED") or self.state(n, "CHECKED")))
        name, description = selected.get_name(), selected.get_description()
        _need(self.shown(selected) and plugin == _PLUGIN
              and ((name == plugin and description == _DESCRIPTION)
                   or (name == plugin + " " + _DESCRIPTION and description in ("", _DESCRIPTION))))
        action = _one(n for n in buttons if n.get_name() in _SEND | _STOP | _VOICE)
        name = action.get_name()
        busy = name in _STOP or self.state(form, "BUSY") or self.state(editor, "BUSY")
        if not busy and draft:
            _need(name in _SEND and self.state(action, "ENABLED") and self.state(action, "SENSITIVE"))
        if not busy and not draft:
            _need((name in _SEND and not self.state(action, "ENABLED"))
                  or (name in _VOICE and self.state(action, "ENABLED")))
        return editor, action if name in _SEND else None, plugin, draft, busy

    def read(self, target, lane, pin, window):
        doc, actual_pin = self.document(int(target[3]), int(target[2]), target[4], pin)
        outer = list(self.walk(doc, _DOCUMENTS | {"log", "list", "form", "heading"}))
        _need(not any(_role(n) in _DOCUMENTS for n in outer))
        heading = _one(n for n in outer if _role(n) == "heading" and self.shown(n))
        title = heading.get_name()
        _need(title == lane.chat_title)
        log = _one(n for n in outer if _role(n) == "log"
                   or (_role(n) == "list" and n.get_name() in {"Messages", "Chat history"}))
        form = _one(n for n in outer if _role(n) == "form")
        _need(self.shown(log) and self.shown(form))
        history, row = self.history(log)
        editor, send, plugin, draft, busy = self.composer(form)
        actual = Lane(plugin.rsplit(" ", 1)[1], window, title, plugin)
        busy = busy or self.state(doc, "BUSY") or self.state(log, "BUSY")
        view = Snapshot(actual, actual_pin, busy, draft, bool(draft), row, history)
        _need(_snapshot(view) and actual == lane)
        return _Reading(view, history, editor, send)


class Driver:
    """One bounded issue. Caller supplies operator-approved lane and full pin.

    press_return invokes the exact Send control via AT-SPI Action, never a
    desktop-wide Return key. Unsupported or stale evidence raises a redacted
    exception; Transport converts it to its fail-closed result.
    """

    def __init__(self, lane: Lane, pin: str):
        validate_binding(lane, pin)
        self._lane, self._pin = replace(lane), pin
        self._target = _WINDOW.fullmatch(lane.window)
        self._phase = "empty"
        self._own = None
        self._history = None

    def _read(self, deadline):
        _time_left(deadline)
        window = _xwindow(self._target, deadline)
        _need(window == self._lane.window)
        tree = _Tree(_access(deadline), deadline)
        current = tree.read(self._target, self._lane, self._pin, window)
        _need(_xwindow(self._target, deadline) == window)
        _time_left(deadline)
        return current

    def observe(self, deadline: float) -> Snapshot:
        with _exclusive(deadline):
            return self._read(deadline).view

    def _compare(self, expected, deadline, allowed):
        _need(_snapshot(expected) and not expected.busy
              and expected.lane == self._lane and expected.pin == self._pin
              and allowed() is True)
        _time_left(deadline)
        current = self._read(deadline)
        _need(current.view == expected)
        return current

    def _effect(self, current, method, args, deadline, allowed):
        # Resolving an AT-SPI interface can itself block. Recheck all evidence
        # and both target handles after that, under the same exclusive lease.
        final = self._read(deadline)
        _need(final.view == current.view and final.history == current.history
              and final.editor == current.editor and final.send == current.send)
        # No blocking lookup, target selection or scheduling after the final
        # grant. Reserve at least the per-call budget before starting an effect.
        _time_left(deadline)
        _need(allowed() is True)
        _time_left(deadline, _CALL_MS / 1000)
        _need(method(*args) is True)
        _time_left(deadline)

    def paste(self, expected: Snapshot, text: str, deadline: float, allowed) -> bool:
        with _exclusive(deadline):
            _need(self._phase == "empty")
            self._phase = "spent"  # uncertainty cannot be retried
            _need(_text(text) and len(text) <= 65536 and _snapshot(expected)
                  and expected.draft == "" and not expected.has_draft)
            current = self._compare(expected, deadline, allowed)
            insert = current.editor.get_editable_text_iface().insert_text
            self._effect(current, insert, (0, text, len(text.encode("utf-8"))), deadline, allowed)
            self._own = replace(expected, draft=text, has_draft=True)
            self._history = current.history
            self._phase = "inserted"
            return True

    def press_return(self, expected: Snapshot, deadline: float, allowed) -> str:
        with _exclusive(deadline):
            _need(self._phase == "inserted")
            self._phase = "spent"
            _need(_snapshot(expected) and expected == self._own and expected.has_draft
                  and _text(expected.draft))
            current = self._compare(expected, deadline, allowed)
            _need(current.history == self._history and current.send is not None)
            action = current.send.get_action_iface()
            _need(_count_is(action.get_n_actions(), 1) and action.get_action_name(0) == "click")
            self._effect(current, action.do_action, (0,), deadline, allowed)

            # One fresh read, never an action retry, poll or a synthetic ID.
            after = self._read(deadline)
            view, before = after.view, len(current.history)
            row = view.row
            _need(view.draft == "" and not view.has_draft and row is not None
                  and row.role == "user" and row.text == expected.draft
                  and (expected.row is None or (row.seq > expected.row.seq
                       and row.message_id != expected.row.message_id))
                  and row.seq == before + 1 and after.history[:before] == current.history
                  and after.history[before] == (row.message_id, "user"))
            return row.message_id
