"""Offline driver conformance. Even Xlib and GI imports use in-memory doubles."""
import sys
import time
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import watcher

# Also supports discovery of just this overlay with the unmodified base as cwd.
with patch.object(watcher, "__path__", [str(Path(__file__).resolve().parents[1]), *watcher.__path__]):
    from watcher import driver as d
    from watcher.coordinator import Request
    from watcher.receiver_host import Confirmation, Delivery, Pending
    from watcher.transport import Transport


LANE = d.Lane("3", "X11:7:423:876:Test Window", "Pilot", "Dot Sandbox 3")
PIN = "https://chatgpt.com/c/offline-test"
TEXT = "Тест 2\nПапка: AP100/pilot15h/2"
OLD = "message-12345678-1000-4000-8000-000000000001"
NEW = "message-12345678-1000-4000-8000-000000000002"
OTHER = "message-12345678-1000-4000-8000-000000000003"
REQ = Request("a"*64, "ISSUE", "b"*64, "review", None, "two", "c"*64)


class Node:
    def __init__(self, role, name="", *kids, states=(), identity="", pid=0, value=""):
        self.role, self.name, self.kids = role, name, list(kids)
        self.states = {"VISIBLE", "SHOWING", *states}
        self.identity, self.pid, self.value, self.attrs = identity, pid, value, {}
        self.description, self.selections = "", 0
        self.before_action = lambda: None

    def get_role(self):
        return NS(value_nick=self.role)

    def get_state_set(self):
        return NS(contains=self.states.__contains__)

    def get_name(self):
        return self.name

    def get_description(self):
        return self.description

    def get_accessible_id(self):
        return self.identity

    def get_child_count(self):
        return len(self.kids)

    def get_child_at_index(self, index):
        return self.kids[index]

    def get_process_id(self):
        return self.pid

    def clear_cache(self):
        pass

    def get_document_iface(self):
        return self

    def get_document_attribute_value(self, key):
        return self.attrs[key]

    def get_attributes(self):
        return dict(self.attrs)

    def get_text_iface(self):
        return self

    def get_n_selections(self):
        return self.selections

    def get_text(self, start, end):
        return self.value if (start, end) == (0, -1) else None

    def get_character_count(self):
        return len(self.value)

    def get_editable_text_iface(self):
        return self

    def get_action_iface(self):
        return self

    def get_n_actions(self):
        return 1

    def get_action_name(self, index):
        self.before_action()
        return "click" if index == 0 else None


class Desktop:
    """One explicitly selected fake window; no use of a real session."""
    def __init__(self):
        self.xid, self.focus, self.pid, self.title = 423, 423, 876, b"Test Window"
        self.truncated = 0
        self.opens = self.pastes = self.clicks = 0
        self.editor = Node("entry", identity="prompt-textarea",
                           states=("FOCUSED", "EDITABLE", "SENSITIVE", "ENABLED"))
        self.chip = Node("push-button", "Remove Dot Sandbox 3")
        self.option = Node("check-menu-item", "Dot Sandbox 3", states=("CHECKED",))
        self.option.description = "Isolated code-only workspace for Dot 3"
        self.send = Node("push-button", "Send message", states=("SENSITIVE",))
        self.form = Node("form", "", self.editor, self.chip, self.option, self.send)
        self.heading = Node("heading", "Pilot")
        self.log = Node("log", "Messages", self.row(OLD, "first"))
        self.doc = Node("document-web", "", self.heading, self.log, self.form)
        self.doc.attrs["DocURL"] = PIN
        self.frame = Node("frame", "Test Window", self.doc, states=("ACTIVE",), pid=876)
        self.app = Node("application", "", self.frame, pid=876)
        self.foreign = NS(get_process_id=lambda: 111)
        self.desktop = Node("desktop", "", self.foreign, self.app)
        self.editor.insert_text = self.insert
        self.send.do_action = self.submit
        self.on_submit = lambda: None
        self.on_insert = lambda: None
        self.env = {"DISPLAY": ":7", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/dummy"}

    @staticmethod
    def row(identifier, body):
        row = Node("article", "You said:", Node("paragraph", value=body),
                   Node("status-bar", "Delivered"), identity=identifier)
        row.attrs = {"posinset": "1", "setsize": "1"}
        return row

    def renumber(self):
        for i, row in enumerate(self.log.kids, 1):
            row.attrs = {"posinset": str(i), "setsize": str(len(self.log.kids))}

    def insert(self, position, text, length):
        self.pastes += 1
        if position != 0 or length != len(text.encode("utf-8")) or self.editor.value:
            return False
        self.editor.value = text
        self.send.states.add("ENABLED")
        self.on_insert()
        return True

    def submit(self, index):
        self.clicks += 1
        if index != 0:
            return False
        if len(self.log.kids) == 1 and self.log.kids[0].role == "status-bar":
            self.log.kids.clear()
        self.log.kids.append(self.row(NEW, self.editor.value))
        self.renumber()
        self.editor.value = ""
        self.send.name = "Stop generating"
        self.on_submit()
        return True

    def display(self, local):
        self.opens += 1
        if local != ":7":
            raise ValueError("unexpected display")
        return self

    def intern_atom(self, name, *, only_if_exists):
        return name if only_if_exists else None

    def screen(self):
        return NS(root=self)

    def get_input_focus(self):
        return NS(focus=NS(id=self.focus))

    def create_resource_object(self, kind, xid):
        if (kind, xid) != ("window", 423):
            raise ValueError("unexpected XID")
        return self

    def get_attributes(self):
        return NS(map_state=2)

    def get_property(self, key, kind, start, limit, delete):
        values = {"_NET_ACTIVE_WINDOW": ("WINDOW", 32, (self.xid,)),
                  "_NET_WM_PID": ("CARDINAL", 32, (self.pid,)),
                  "_NET_WM_NAME": ("UTF8_STRING", 8, self.title)}
        typ, fmt, value = values[key]
        return NS(property_type=typ, format=fmt, bytes_after=self.truncated, value=value)

    def close(self):
        pass

    def modules(self):
        flags = "ACTIVE VISIBLE SHOWING DEFUNCT FOCUSED SENSITIVE EDITABLE ENABLED BUSY CHECKED SELECTED"
        api = NS(StateType=NS(**{f: f for f in flags.upper().split()}),
                 set_timeout=lambda *args: None, init=lambda: 0,
                 get_desktop=lambda index: self.desktop if index == 0 else None)
        xlib = NS(X=NS(IsViewable=2), Xatom=NS(WINDOW="WINDOW", CARDINAL="CARDINAL"),
                  display=NS(Display=self.display))
        return {"Xlib": xlib, "gi": NS(require_version=lambda *args: None),
                "gi.repository": NS(Atspi=api)}


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.start()

    def start(self):
        self.stack.close()
        self.ui = Desktop()
        self.now = time.monotonic()
        self.end = self.now + 15
        self.stack.enter_context(patch.dict(sys.modules, self.ui.modules()))
        self.stack.enter_context(patch.object(d, "os", NS(environ=self.ui.env)))
        self.stack.enter_context(patch.object(d, "time", NS(monotonic=lambda: self.now)))
        self.driver = d.Driver(LANE, PIN)
        self.port = Transport(self.driver, LANE, PIN)

    def prepare(self):
        empty = self.driver.observe(self.end)
        self.assertIs(self.driver.paste(empty, TEXT, self.end, lambda: True), True)
        own = self.driver.observe(self.end)
        self.assertEqual(own, replace(empty, has_draft=True, draft=TEXT))
        return own

    def send(self):
        self.assertTrue(self.port.readiness(LANE).input_empty)
        return self.port.send(LANE, TEXT)

    def denied(self):
        with self.assertRaisesRegex(ValueError, "^unverified operator context$"):
            self.driver.observe(self.end)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (0, 0))

    def test_exact_issue_one_action_and_confirm_during_reply(self):
        sent = self.send()
        self.assertIsInstance(sent, Pending)
        self.assertNotIn(PIN, sent.message_id)
        self.assertNotIn(NEW, sent.message_id)
        self.assertTrue(self.driver.observe(self.end).busy)
        self.assertEqual(self.port.confirm(REQ, LANE, TEXT, sent.message_id),
                         Confirmation(REQ, sent.message_id))
        self.assertIsNone(self.port.confirm(REQ, LANE, TEXT, sent.message_id))
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_recovery_is_a_new_read_only_observation(self):
        sent = self.send()
        restored = Transport(d.Driver(LANE, PIN), LANE, PIN)
        self.assertIsInstance(restored.confirm(REQ, LANE, TEXT, sent.message_id), Confirmation)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))
        self.ui.log.kids[-1].identity = OTHER
        changed = Transport(d.Driver(LANE, PIN), LANE, PIN)
        self.assertIsNone(changed.confirm(REQ, LANE, TEXT, sent.message_id))

    def test_binding_pure_and_strict(self):
        for change in (dict(dot="4", plugin="Dot Sandbox 4"), dict(plugin="Dot Sandbox 30"),
                       dict(window="Test Window"), dict(window="X11:7:0423:876:Test Window"),
                       dict(window="X11:7:4294967296:876:Test Window")):
            with self.assertRaises(ValueError):
                d.Driver(replace(LANE, **change), PIN)
        for pin in ("", "http://chatgpt.com/c/x", PIN+"#x", PIN+"?x", PIN+"/../test",
                    "https://chatgpt.com.example/c/x"):
            with self.assertRaises(ValueError):
                d.Driver(LANE, pin)
        self.assertEqual(self.ui.opens, 0)

    def test_exact_x11_binding_and_local_bus(self):
        for key, bad in (("xid", 1), ("focus", 1), ("pid", 4), ("truncated", 2),
                         ("title", b"Test Window clone")):
            with self.subTest(key=key):
                self.start()
                setattr(self.ui, key, bad)
                self.denied()
        for key, bad in (("DISPLAY", ":8"), ("DBUS_SESSION_BUS_ADDRESS", "tcp:invalid"),
                         ("AT_SPI_BUS_ADDRESS", "unix:path=/dummy;tcp:invalid")):
            self.start()
            self.ui.env[key] = bad
            self.denied()

    def test_ax_window_document_and_exact_title(self):
        for bad in (lambda u: setattr(u.app, "pid", 2),
                    lambda u: setattr(u.frame, "name", "Clone"),
                    lambda u: setattr(u.frame, "pid", 4),
                    lambda u: u.frame.attrs.update(xid="424"),
                    lambda u: u.app.kids.append(Node("frame", "Test Window")),
                    lambda u: u.app.kids.append(u.frame),
                    lambda u: u.frame.kids.append(u.doc),
                    lambda u: u.doc.kids.append(Node("dialog")),
                    lambda u: u.doc.attrs.update(DocURL=PIN+"x"),
                    lambda u: setattr(u.heading, "name", "Pilot clone")):
            self.start()
            bad(self.ui)
            self.denied()

    def test_native_id_must_disambiguate_multiple_frames(self):
        self.ui.frame.attrs["window-id"] = "423"
        self.ui.app.kids.append(Node("frame", "Test Window"))
        self.assertEqual(self.driver.observe(self.end).lane, LANE)
        self.ui.frame.attrs["xid"] = "54"
        self.denied()

    def test_chip_and_selected_full_row_are_independent(self):
        for bad in (lambda u: u.form.kids.remove(u.chip),
                    lambda u: setattr(u.chip, "name", "Dot Sandbox 30"),
                    lambda u: setattr(u.option, "description", u.option.description+" demo"),
                    lambda u: u.option.states.remove("CHECKED"),
                    lambda u: u.form.kids.append(u.option),
                    lambda u: u.form.kids.append(Node("button", "Remove attachment"))):
            self.start()
            bad(self.ui)
            self.denied()

    def test_unavailable_focus_text_state_or_action(self):
        for bad in (lambda u: u.editor.states.remove("FOCUSED"),
                    lambda u: setattr(u.editor, "identity", "another"),
                    lambda u: setattr(u.editor, "selections", 1),
                    lambda u: setattr(u.editor, "value", "\ufffc"),
                    lambda u: setattr(u.editor, "get_character_count", lambda: -1),
                    lambda u: setattr(u.send, "name", "Send all"),
                    lambda u: u.form.kids.append(u.editor)):
            self.start()
            bad(self.ui)
            self.denied()

    def test_unproved_history_never_means_empty(self):
        for bad in (lambda u: u.log.kids.clear(),
                    lambda u: setattr(u.log.kids[0], "identity", "click-1"),
                    lambda u: u.log.kids[0].attrs.update(setsize="2"),
                    lambda u: u.log.kids[0].attrs.update(posinset="2"),
                    lambda u: setattr(u.log.kids[0], "name", "unverified"),
                    lambda u: setattr(u.log.kids[0].kids[1], "name", "Sending"),
                    lambda u: u.log.kids[0].kids.append(Node("paragraph", value=TEXT))):
            self.start()
            bad(self.ui)
            self.denied()

    def test_explicit_empty_history(self):
        self.ui.log.kids = [Node("status-bar", "No messages yet")]
        self.assertIsNone(self.driver.observe(self.end).row)
        self.assertIsInstance(self.send(), Pending)

    def test_ambiguous_stale_empty_marker(self):
        self.ui.log.kids.append(Node("status-bar", "No messages yet"))
        self.denied()

    def test_draft_including_whitespace_or_busy_blocks_input(self):
        for draft in (" ", TEXT):
            self.start()
            self.ui.editor.value = draft
            self.ui.send.states.add("ENABLED")
            self.assertTrue(self.port.readiness(LANE).has_draft)
            self.assertIsInstance(self.port.send(LANE, TEXT), Delivery)
            self.assertEqual((self.ui.editor.value, self.ui.pastes), (draft, 0))
        self.start()
        self.ui.log.states.add("BUSY")
        self.assertTrue(self.port.readiness(LANE).busy)
        self.assertIsInstance(self.port.send(LANE, TEXT), Delivery)
        self.assertEqual(self.ui.pastes, 0)

    def test_change_after_readiness_prevents_paste(self):
        self.assertTrue(self.port.readiness(LANE).input_empty)
        self.ui.log.kids[0].kids[0].value = "changed"
        self.assertIsInstance(self.port.send(LANE, TEXT), Delivery)
        self.assertEqual(self.ui.pastes, 0)

    def test_enter_requires_own_inserted_text(self):
        empty = self.driver.observe(self.end)
        with self.assertRaises(ValueError):
            self.driver.press_return(replace(empty, draft=TEXT, has_draft=True), self.end, lambda: True)
        own = self.prepare()
        self.ui.editor.value = "foreign"
        with self.assertRaises(ValueError):
            self.driver.press_return(replace(own, draft="foreign"), self.end, lambda: True)
        self.assertEqual(self.ui.clicks, 0)

    def test_last_grant_strictly_true_and_before_deadline(self):
        for verdict in (False, 1, None, "expired"):
            self.start()
            empty = self.driver.observe(self.end)
            grants = iter((True, verdict))

            def allowed():
                result = next(grants)
                if result == "expired":
                    self.now = self.end
                    return True
                return result

            with self.assertRaises(ValueError):
                self.driver.paste(empty, TEXT, self.end, allowed)
            self.assertEqual(self.ui.pastes, 0)

    def test_revoke_after_paste_does_not_clear_or_submit(self):
        own = self.prepare()
        grants = iter((True, False))
        with self.assertRaises(ValueError):
            self.driver.press_return(own, self.end, lambda: next(grants))
        with self.assertRaises(ValueError):
            self.driver.press_return(own, self.end, lambda: True)
        self.assertEqual((self.ui.editor.value, self.ui.clicks), (TEXT, 0))

    def test_change_while_resolving_action_is_seen(self):
        for bad in (lambda u: setattr(u.editor, "value", "foreign"),
                    lambda u: setattr(u, "focus", 777),
                    lambda u: setattr(u.option, "name", "Dot Sandbox 30"),
                    lambda u: u.doc.attrs.update(DocURL=PIN+"x"),
                    lambda u: u.log.states.add("BUSY"),
                    lambda u: setattr(u.log.kids[0].kids[0], "value", "mutated")):
            self.start()
            self.ui.send.before_action = lambda: bad(self.ui)
            self.assertIsInstance(self.send(), Delivery)
            self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 0))

    def test_truncated_insert_or_missing_exact_action_blocks_submit(self):
        self.ui.on_insert = lambda: setattr(self.ui.editor, "value", TEXT[:-1])
        self.assertIsInstance(self.send(), Delivery)
        self.assertEqual((self.ui.editor.value, self.ui.clicks), (TEXT[:-1], 0))
        self.start()
        self.ui.send.get_action_name = lambda _index: "activate"
        self.assertIsInstance(self.send(), Delivery)
        self.assertEqual(self.ui.clicks, 0)

    def test_ambiguous_result_never_acknowledges_or_retries(self):
        for bad in (lambda u: setattr(u.log.kids[-1], "identity", OLD),
                    lambda u: setattr(u.log.kids[-1], "identity", OLD.replace("message-", "turn-")),
                    lambda u: setattr(u.log.kids[-1], "name", "Assistant"),
                    lambda u: setattr(u.log.kids[-1].kids[1], "name", "Queued"),
                    lambda u: setattr(u.log.kids[-1].kids[0], "value", TEXT+" "),
                    lambda u: setattr(u.log.kids[0], "identity", OTHER),
                    lambda u: setattr(u.editor, "value", " "),
                    lambda u: u.log.kids.clear(),
                    lambda u: u.doc.attrs.update(DocURL=PIN+"x")):
            self.start()
            self.ui.on_submit = lambda: bad(self.ui)
            self.assertEqual(self.send(), Delivery(False, None, "HOLD"))
            self.assertFalse(self.port.readiness(LANE).input_empty)
            self.assertEqual(self.port.send(LANE, TEXT), Delivery(False, None, "HOLD"))
            self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_two_new_user_rows_cannot_prove_which_one(self):
        def extra():
            self.ui.log.kids.append(self.ui.row(OTHER, TEXT))
            self.ui.renumber()

        self.ui.on_submit = extra
        self.assertEqual(self.send(), Delivery(False, None, "HOLD"))
        self.assertEqual(self.ui.clicks, 1)

    def test_deadline_and_redaction(self):
        for expired in (float("nan"), float("inf"), True, self.now):
            with self.assertRaises(ValueError):
                self.driver.observe(expired)
        self.assertEqual(self.ui.opens, 0)

        def fail():
            raise RuntimeError(PIN + TEXT)

        self.ui.on_submit = fail
        own = self.prepare()
        with self.assertRaisesRegex(ValueError, "^unverified operator context$"):
            self.driver.press_return(own, self.end, lambda: True)
        with self.assertRaises(ValueError):
            self.driver.press_return(own, self.end, lambda: True)
        self.assertEqual(self.ui.clicks, 1)

    def test_lost_deadline_after_click_has_no_retry(self):
        own = self.prepare()
        self.ui.on_submit = lambda: setattr(self, "now", self.end)
        with self.assertRaises(ValueError):
            self.driver.press_return(own, self.end, lambda: True)
        with self.assertRaises(ValueError):
            self.driver.press_return(own, self.end + 30, lambda: True)
        self.assertEqual(self.ui.clicks, 1)


if __name__ == "__main__":
    unittest.main()
