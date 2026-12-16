"""Only disposable v2 controls and the in-memory Desktop. No display, bus or network."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from watcher import atspi_preflight, driver, launch, live, pilot15h, transport
from watcher.tests.test_driver15h import Desktop, LANE, OTHER, PIN, REQ, TEXT, Node


def private(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


def rows(path, query):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.ui = Desktop()
        self.enterContext(patch.dict(sys.modules, self.ui.modules()))
        self.enterContext(patch.object(driver, "os", SimpleNamespace(environ=self.ui.env)))

    def port(self):
        return transport.Transport(driver.Driver(LANE, PIN), LANE, PIN)

    def assistant(self, position):
        self.ui.log.kids.insert(position, Node("article", "Assistant", identity=OTHER))
        self.ui.renumber()


class PinnedTransport(Synthetic):
    def pending(self):
        port = self.port()
        self.assertTrue(port.readiness(LANE).input_empty)
        sent = port.send(LANE, TEXT)
        self.assertIsInstance(sent, transport.Pending)
        return sent.message_id

    def denied(self):
        self.assertFalse(self.port().readiness(LANE).input_empty)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (0, 0))

    def test_change_in_non_user_prefix_invalidates_readiness(self):
        port = self.port()
        self.assertTrue(port.readiness(LANE).input_empty)
        self.assistant(1)  # user seq, text, ID, focused editor and title are identical
        self.assertIsInstance(port.send(LANE, TEXT), transport.Delivery)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (0, 0))

    def test_row_moved_after_pending_does_not_confirm(self):
        pending = self.pending()
        self.assistant(1)
        self.assertIsNone(self.port().confirm(REQ, LANE, TEXT, pending))
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_changed_prior_id_without_renumbering_does_not_confirm(self):
        pending = self.pending()
        self.ui.log.kids[0].identity = OTHER
        self.assertIsNone(self.port().confirm(REQ, LANE, TEXT, pending))
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_new_assistant_reply_after_same_row_is_allowed(self):
        pending = self.pending()
        self.assistant(2)
        proof = self.port().confirm(REQ, LANE, TEXT, pending)
        self.assertEqual(proof, transport.Confirmation(REQ, pending))
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_native_pending_cannot_downgrade_to_last_row_only(self):
        pending = self.pending()
        row = self.ui.log.kids[-1]
        observed = transport.Row(2, row.identity, "user", TEXT)
        limited = transport.Snapshot(LANE, PIN, True, "", False, observed)
        port = self.port()
        with patch.object(port._driver, "observe", return_value=limited) as lookup:
            self.assertIsNone(port.confirm(REQ, LANE, TEXT, pending))
        lookup.assert_called_once()
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))

    def test_unmodified_trailing_assistant_before_send_preserves_position(self):
        self.assistant(1)
        pending = self.pending()
        self.assertEqual(self.port().confirm(REQ, LANE, TEXT, pending),
                         transport.Confirmation(REQ, pending))

    def test_selection_count_false_is_not_zero(self):
        self.ui.editor.selections = False
        self.denied()

    def test_unknown_application_pid_not_ignored_as_unrelated(self):
        self.ui.foreign.get_process_id = lambda: -1
        self.denied()

    def test_non_numeric_action_count_is_not_one(self):
        self.ui.send.get_n_actions = lambda: True
        port = self.port()
        self.assertTrue(port.readiness(LANE).input_empty)
        self.assertIsInstance(port.send(LANE, TEXT), transport.Delivery)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 0))

    def test_bus_control_strings_never_reach_accessibility(self):
        for key in ("DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"):
            for value in ("", "unix:path=relative", "unix:path=/tmp/../other",
                          "unix:abstract=abc%3bother", "unix:path=/tmp/invalid,guid=short",
                          "unix:path=/run/dbus/system_bus_socket"):
                with self.subTest(key=key, value=value), patch.dict(self.ui.env, {key: value}):
                    self.denied()
                    self.assertEqual(self.ui.opens, 0)


class WatcherEntry(Synthetic):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name)
        root = home / "workspace"
        self.locks = home / "locks"
        for folder in (root, root / "AP100", self.locks):
            folder.mkdir(mode=0o700)
        self.project = root / "AP100" / "pilot15h"
        self.plan = home / "live.json"
        self.gate = home / "RUN.state"
        self.latch = self.locks / "pilot15h.once"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.registry = home / "receiver.sqlite3"
        self.auto = self.locks / "pilot15h.sqlite3"
        end = int(time.time()) + 600
        spec = dict(root=str(root), lock_dir=str(self.locks), journal=str(home / "journal"),
                    coordinator=str(self.queue.parent), receiver_db=str(self.registry),
                    pin=PIN, window=LANE.window, chat_title=LANE.chat_title,
                    author="fixture-operator", deadline=end, expires=end, timeout=180,
                    ready_timeout_ms=15000, send_timeout_ms=15000, confirm_timeout_ms=15000)
        operator = home / "operator.json"
        private(operator, json.dumps(spec).encode())
        self.invoke(pilot15h.main, ["--generate", str(operator)], 0)
        self.invoke(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)

    def invoke(self, entry, args, expected, **kwargs):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = entry(args, **kwargs)
        raw = output.getvalue()
        self.assertEqual(error.getvalue(), "")
        self.assertNotIn(PIN, raw)
        self.assertNotIn(str(self.home), raw)
        self.assertNotIn(LANE.window, raw)
        self.assertNotIn("fixture-operator", raw)
        self.assertEqual(code, expected, raw)
        return [json.loads(line) for line in raw.splitlines()]

    def observe(self, expected, **kwargs):
        with patch.object(live, "run") as run, patch.object(driver, "Driver") as native:
            result, = self.invoke(launch.main, ["--observe", str(self.plan)], expected, **kwargs)
            native.assert_not_called()
            run.assert_not_called()
        self.assertEqual((self.ui.pastes, self.ui.clicks), (0, 0))
        for path, table in ((self.auto, "requests"), (self.queue, "outbox"),
                            (self.queue, "receipts"), (self.registry, "intents")):
            self.assertEqual(rows(path, "SELECT COUNT(*) FROM " + table), [(0,)])
        return result

    def test_observe_takes_real_lane_lock_without_arming_or_sending(self):
        calls = []
        original = self.ui.log.get_child_count

        def check_lease():
            with self.assertRaises(live._Busy), live._lane_lock(self.locks):
                pass
            calls.append(True)
            return original()

        self.ui.log.get_child_count = check_lease
        self.assertEqual(self.observe(0), {"status": "CHECKED", "stage": "SNAPSHOT",
                                          "code": "OBSERVATION_ONLY"})
        self.assertEqual((calls, self.ui.opens), ([True], 2))
        self.assertFalse(self.gate.exists() or self.latch.exists())

    def test_minus_one_remains_unknown_no_retry(self):
        counts = iter([-1, 1])
        self.ui.log.get_child_count = lambda: next(counts)
        self.assertEqual(self.observe(2), {"status": "HOLD", "stage": "HISTORY",
                                          "code": "CHILD_COUNT_MINUS_ONE"})
        self.assertEqual(next(counts), 1)
        self.assertEqual(self.ui.opens, 1)

    def test_run_or_busy_or_injection_blocks_observation(self):
        with live._lane_lock(self.locks):
            self.assertEqual(self.observe(2)["status"], "HOLD")
        self.assertEqual(self.observe(2, driver=object())["status"], "HOLD")
        private(self.gate, b"RUN\n")
        self.assertEqual(self.observe(2)["status"], "HOLD")
        self.assertEqual(self.ui.opens, 0)

    def test_existing_once_latch_blocks_observation(self):
        private(self.latch, b"used\n")
        self.assertEqual(self.observe(2)["status"], "HOLD")
        self.assertEqual(self.ui.opens, 0)

    def test_revoked_second_grant_stops_before_ui(self):
        with closing(sqlite3.connect(self.queue)) as db, db:
            changed = db.execute("DELETE FROM approvals WHERE next_id IS NULL")
            self.assertEqual(changed.rowcount, 1)
        self.assertEqual(self.observe(2)["status"], "HOLD")
        self.assertEqual(self.ui.opens, 0)

    def test_probe_module_cannot_come_from_another_tree(self):
        with patch.object(atspi_preflight, "__file__", "foreign/probe.py"):
            self.invoke(launch.main, ["--check"], 2)
        self.assertEqual(self.ui.opens, 0)

    def test_gate_changed_during_observation_discards_snapshot(self):
        def changed():
            private(self.gate, b"PAUSE\n")
            return 1

        self.ui.log.get_child_count = changed
        self.assertEqual(self.observe(2)["status"], "HOLD")
        self.assertEqual(self.ui.opens, 2)

    def test_pending_prefix_change_fences_receipt_and_second_stage(self):
        private(self.gate, b"RUN\n")
        first = self.project / "1"
        challenge = (first / "challenge").read_bytes()
        out = first / "out"
        out.mkdir(mode=0o700)
        private(out / "START.txt", challenge)
        folder = out / "files" / "watcher"
        folder.mkdir(parents=True)
        private(folder / "result.txt", hashlib.sha256(challenge).hexdigest().encode())
        private(out / "REPORT.md", b"fixture only\n")
        private(out / "DONE.txt", b"DONE")

        def once():
            event, = self.invoke(launch.main, ["--once", str(self.plan)], 2,
                                 driver=driver.Driver(LANE, PIN))
            self.assertEqual((event["slot"], event["status"]), (1, "HOLD"))
            return event

        self.assertEqual(once()["code"], "DISPATCH_PENDING")
        self.assistant(1)
        self.assertNotEqual(once()["code"], "DISPATCH_PENDING")
        self.assertEqual(rows(self.registry, "SELECT state FROM intents"), [("CHECKING",)])
        self.assertEqual(rows(self.queue, "SELECT status FROM receipts"), [])
        self.assertEqual(rows(self.auto, "SELECT status FROM requests"), [("INTENT",)])
        self.assertEqual(rows(self.queue, "SELECT COUNT(*) FROM outbox WHERE kind='ISSUE'"), [(1,)])
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))
