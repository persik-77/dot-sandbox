"""Independent, offline diagnostic regressions. Only synthetic read ports."""
from __future__ import annotations

import unittest
from contextlib import ExitStack
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import watcher

# Also run the new file as an overlay from the unmodified base directory.
with patch.object(watcher, "__path__", [
        str(Path(__file__).resolve().parents[1] / "watcher"), *watcher.__path__]):
    from watcher import atspi_preflight as ap
    from watcher import driver
    from watcher.tests.test_driver15h import Desktop, LANE, Node, PIN


class TestReadOnlyProbe(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.now = 12.0
        clock = SimpleNamespace(monotonic=lambda: self.now)
        for module in (driver, ap):
            self.stack.enter_context(patch.object(module, "time", clock))
        self.start()

    def start(self):
        self.ui = ui = Desktop()
        self.xwindow = Mock(return_value=LANE.window)
        self.access = Mock(return_value=ui.modules()["gi.repository"].Atspi)
        self.effect = Mock(side_effect=AssertionError("not a read"))
        ui.editor.get_editable_text_iface = ui.editor.insert_text = self.effect
        ui.send.get_action_iface = ui.send.do_action = self.effect
        ui.foreign.get_name = self.effect
        self.addCleanup(self.effect.assert_not_called)

    def check(self, lane=LANE, pin=PIN, timeout_ms=1500):
        result = ap.preflight(lane, pin, timeout_ms=timeout_ms,
                              xwindow=self.xwindow, access=self.access)
        self.assertEqual((self.ui.pastes, self.ui.clicks, self.ui.opens), (0, 0, 0))
        self.effect.assert_not_called()
        return result

    def rows(self, n):
        # A long, complete ordered history. The final row is the known user.
        self.ui.log.kids = [
            Node("article", "Assistant", identity=f"turn-aaaaaaaa-1000-4000-8000-{i:012x}")
            for i in range(1, n)
        ] + [self.ui.log.kids[-1]]
        self.ui.renumber()

    def test_driver_hides_two_distinct_failures_but_probe_separates_them(self):
        for count, code in ((-1, "CHILD_COUNT_MINUS_ONE"), (1024, "TREE_BUDGET")):
            with self.subTest(count=count):
                self.start()
                self.ui.log.get_child_count = Mock(return_value=count)
                with patch.object(driver, "_xwindow", self.xwindow), \
                        patch.object(driver, "_access", self.access):
                    with self.assertRaisesRegex(ValueError, "^unverified operator context$"):
                        driver.Driver(LANE, PIN).observe(self.now + 1.5)
                self.assertEqual(self.check(), ap.Probe("HOLD", "HISTORY", code))

    def test_full_read_has_one_budget_and_no_action_capabilities(self):
        self.rows(950)
        self.ui.editor.get_text = Mock(return_value="")
        result = self.check()
        self.assertEqual(asdict(result), {
            "status": "CHECKED", "stage": "SNAPSHOT", "code": "OBSERVATION_ONLY"})
        with self.assertRaises(TypeError):
            bool(result)
        self.assertEqual(self.xwindow.call_count, 2)
        for call in self.xwindow.call_args_list:
            target, deadline = call.args
            self.assertEqual((target.group(0), deadline), (LANE.window, 13.5))
        self.access.assert_called_once_with(13.5)
        # -1 here is an input end offset, not a returned length.
        self.ui.editor.get_text.assert_called_once_with(0, -1)

    def test_long_chat_minus_one_is_not_zero_and_never_retried(self):
        self.rows(950)
        log = self.ui.log
        log.get_child_count = Mock(side_effect=[-1, 950])
        log.get_child_at_index = self.effect
        self.ui.editor.get_text_iface = self.effect
        result = self.check()
        self.assertEqual(result, ap.Probe("HOLD", "HISTORY", "CHILD_COUNT_MINUS_ONE"))
        with self.assertRaises(TypeError):
            bool(result)
        log.get_child_count.assert_called_once_with()
        self.assertEqual((self.xwindow.call_count, self.access.call_count), (1, 1))

    def test_minus_one_localizes_without_exposing_a_node(self):
        for attr, stage in (("desktop", "DESKTOP"), ("app", "APPLICATION"),
                            ("frame", "FRAME"), ("doc", "DOCUMENT"),
                            ("log", "HISTORY"), ("form", "COMPOSER")):
            with self.subTest(stage=stage):
                self.start()
                getattr(self.ui, attr).get_child_count = lambda: -1
                self.assertEqual(self.check(), ap.Probe("HOLD", stage, "CHILD_COUNT_MINUS_ONE"))
        self.start()
        self.ui.log.kids[0].get_child_count = lambda: -1
        self.assertEqual(self.check(), ap.Probe("HOLD", "USER_ROW", "CHILD_COUNT_MINUS_ONE"))

    def test_minus_one_text_selection_or_pid(self):
        for attr, method, stage, kind in (
                ("editor", "get_character_count", "EDITOR", "CHARACTER_COUNT"),
                ("editor", "get_n_selections", "EDITOR", "SELECTION_COUNT"),
                ("frame", "get_process_id", "FRAME", "PID")):
            self.start()
            obj = getattr(self.ui, attr)
            setattr(obj, method, lambda: -1)
            obj.get_text = self.effect
            self.assertEqual(self.check(), ap.Probe("HOLD", stage, kind + "_MINUS_ONE"))
        self.start()
        body = self.ui.log.kids[0].kids[0]
        body.get_character_count = lambda: -1
        body.get_text = self.effect
        self.assertEqual(self.check(), ap.Probe("HOLD", "USER_TEXT", "CHARACTER_COUNT_MINUS_ONE"))

    def test_bad_types_and_other_negatives_are_not_minus_one(self):
        for count in (False, None, "-1", -1.0, -2):
            self.start()
            self.ui.log.get_child_count = Mock(return_value=count)
            self.assertEqual(self.check(), ap.Probe("HOLD", "HISTORY", "CHILD_COUNT_INVALID"))
        self.start()
        self.ui.editor.get_n_selections = lambda: False
        self.assertEqual(self.check(), ap.Probe("HOLD", "EDITOR", "SELECTION_COUNT_INVALID"))

    def test_budget_is_cumulative_not_a_per_node_allowance(self):
        # 2 desktop children + 1 frame + 1 document + 3 outer + 2 body + 4 form.
        self.rows(1024 - 13)
        self.assertEqual(self.check().status, "CHECKED")
        self.start()
        self.rows(1024 - 12)
        self.assertEqual(self.check(), ap.Probe("HOLD", "COMPOSER", "TREE_BUDGET"))

    def test_empty_needs_positive_proof_and_partial_history_is_not_enough(self):
        self.ui.log.kids = [Node("status-bar", "No messages yet")]
        self.assertEqual(self.check().status, "CHECKED")
        for change in (lambda rows: rows.clear(),
                       lambda rows: rows[-1].attrs.update(setsize="2000"),
                       lambda rows: rows[-1].attrs.update(posinset="1"),
                       lambda rows: setattr(rows[-1], "identity", rows[0].identity),
                       lambda rows: setattr(rows[-1].kids[1], "name", "Sending")):
            self.start()
            self.rows(20)
            change(self.ui.log.kids)
            self.assertEqual(self.check().status, "HOLD")
        self.start()
        self.ui.log.get_child_at_index = lambda index: None
        self.assertEqual(self.check(), ap.Probe("HOLD", "HISTORY", "MISSING_CHILD"))

    def test_no_context_relaxation(self):
        for change in (lambda u: setattr(u.app, "pid", 33),
                       lambda u: setattr(u.frame, "name", "another"),
                       lambda u: u.frame.attrs.update(xid="424"),
                       lambda u: u.app.kids.append(Node("frame")),
                       lambda u: u.frame.kids.append(u.doc),
                       lambda u: u.doc.attrs.update(DocURL=PIN + "x"),
                       lambda u: setattr(u.heading, "name", "Pilot copy"),
                       lambda u: setattr(u.chip, "name", "Dot Sandbox 30"),
                       lambda u: u.option.states.clear(),
                       lambda u: setattr(u.option, "description", "other"),
                       lambda u: u.editor.states.remove("FOCUSED"),
                       lambda u: setattr(u.editor, "identity", "other"),
                       lambda u: u.form.kids.append(Node("dialog"))):
            self.start()
            change(self.ui)
            self.assertEqual(self.check().status, "HOLD")

    def test_binding_budget_and_exclusive_gate_precede_ports(self):
        for lane, pin in ((replace(LANE, dot="4", plugin="Dot Sandbox 4"), PIN),
                          (replace(LANE, window="Test Window"), PIN), (LANE, PIN + "#fragment")):
            self.assertEqual(self.check(lane, pin), ap.Probe("HOLD", "BINDING", "UNVERIFIED"))
        for bad in (False, True, 0, -1, 30001, "1500", 1.5):
            self.assertEqual(self.check(timeout_ms=bad).status, "HOLD")
        with driver._LOCK:
            self.assertEqual(self.check(), ap.Probe("HOLD", "EXCLUSIVE", "UNVERIFIED"))
        self.xwindow.assert_not_called()
        self.access.assert_not_called()

    def test_window_rechecked_and_no_fallback(self):
        self.xwindow.return_value = LANE.window + "x"
        self.assertEqual(self.check(), ap.Probe("HOLD", "WINDOW_BEFORE", "UNVERIFIED"))
        self.access.assert_not_called()
        self.start()
        self.xwindow.side_effect = [LANE.window, LANE.window + "x"]
        self.assertEqual(self.check(), ap.Probe("HOLD", "WINDOW_AFTER", "UNVERIFIED"))
        self.assertEqual(self.xwindow.call_count, 2)

    def test_busy_and_whitespace_draft_are_hold_without_cleanup(self):
        self.ui.log.states.add("BUSY")
        self.assertEqual(self.check(), ap.Probe("HOLD", "SNAPSHOT", "BUSY"))
        self.start()
        self.ui.editor.value = " "
        self.ui.send.states.add("ENABLED")
        self.assertEqual(self.check(), ap.Probe("HOLD", "SNAPSHOT", "DRAFT"))
        self.assertEqual(self.ui.editor.value, " ")

    def test_no_sensitive_error_or_message_data_in_report(self):
        self.ui.log.get_child_count = Mock(side_effect=RuntimeError(PIN + " private-message"))
        self.assertEqual(self.check(), ap.Probe("HOLD", "HISTORY", "READ_ERROR"))
        self.start()
        self.access.side_effect = RuntimeError(PIN + LANE.window)
        self.assertEqual(self.check(), ap.Probe("HOLD", "ACCESS", "UNVERIFIED"))

    def test_no_retry_or_port_after_deadline(self):
        def slow_count():
            self.now += 1.5
            return 1

        self.ui.log.get_child_count = slow_count
        self.ui.log.get_child_at_index = self.effect
        self.assertEqual(self.check(), ap.Probe("HOLD", "HISTORY", "DEADLINE"))
        self.assertEqual((self.xwindow.call_count, self.access.call_count), (1, 1))
