"""Whole pilot15h path down to Driver, with *no real* X11 or AT-SPI.

The driver conformance suite's in-memory modules are installed before any
driver construction and remain in place through the last observation. This
tests compatibility, not the availability of any host accessibility feature.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_deploy15h_acceptance import TEXT, private, rows
from watcher import driver, launch, pilot15h
from watcher.tests.test_driver15h import Desktop, LANE, PIN


class OfflineDriverJoin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="join-", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve(strict=True)
        self.ui = Desktop()
        # The only environment visible to the driver is the fixture. Even
        # a wrongly routed lookup cannot open a real display or a session.
        self.enterContext(patch.dict(sys.modules, self.ui.modules()))
        self.enterContext(patch.object(driver, "os", SimpleNamespace(environ=self.ui.env)))
        root, locks = home / "workspace", home / "locks"
        for directory in (root, root / "AP100", locks):
            directory.mkdir(mode=0o700)
        self.project = root / "AP100" / "pilot15h"
        self.auto = locks / "pilot15h.sqlite3"
        self.host = home / "receiver.sqlite3"
        self.queue = home / "queue" / "coordinator.sqlite3"
        self.plan = home / "live.json"
        operator = home / "operator.json"
        end = int(time.time()) + 600
        private(operator, json.dumps({
            "root": str(root), "journal": str(home / "journal"),
            "coordinator": str(self.queue.parent), "receiver_db": str(self.host),
            "lock_dir": str(locks), "pin": PIN, "window": LANE.window,
            "chat_title": LANE.chat_title, "author": "adapter-fixture",
            "deadline": end, "expires": end, "timeout": 180,
            "ready_timeout_ms": 15000, "send_timeout_ms": 15000,
            "confirm_timeout_ms": 15000,
        }).encode())
        self.call(pilot15h.main, ["--generate", str(operator)], 0)
        self.call(pilot15h.main, ["--provision", str(self.plan), "--approve-two-tasks"], 0)
        self.call(launch.main, ["--preflight", str(self.plan)], 0)
        self.assertEqual(self.ui.opens, 0)
        private(home / "RUN.state", b"RUN\n")
        self.answer(1)

    def call(self, entry, args, expected, **kwargs):
        output = io.StringIO()
        with redirect_stdout(output):
            code = entry(args, **kwargs)
        text = output.getvalue()
        self.assertNotIn(PIN, text)
        self.assertNotIn(TEXT, text)
        self.assertEqual(code, expected, text)
        return [json.loads(line) for line in text.splitlines()]

    def answer(self, slot):
        folder = self.project / str(slot)
        value = (folder / "challenge").read_bytes()
        out = folder / "out"
        out.mkdir(mode=0o700)
        private(out / "START.txt", value)
        result = out / "files" / "watcher" / "result.txt"
        result.parent.mkdir(parents=True)
        private(result, sha256(value).hexdigest().encode())
        private(out / "REPORT.md", b"only synthetic inputs\n")
        private(out / "DONE.txt", b"DONE")

    def sweep(self, expected):
        events = self.call(launch.main, ["--once", str(self.plan)], expected,
                           driver=driver.Driver(LANE, PIN))
        return [(e.get("slot"), e.get("status"), e.get("code")) for e in events]

    def assert_audit(self, host, booking):
        [(key, kind, next_id)] = rows(
            self.queue, "SELECT request_key,kind,next_id FROM outbox WHERE kind='ISSUE'")
        self.assertEqual((kind, next_id), ("ISSUE", "pilot15h-2"))
        self.assertEqual(rows(self.host, "SELECT request_key,state FROM intents"), [(key, host)])
        self.assertEqual(rows(self.queue, "SELECT request_key,status FROM receipts"),
                         [(key, "ACCEPTED")] if host == "CONFIRMED" else [])
        self.assertEqual(rows(self.auto, "SELECT action,status FROM requests"),
                         [("ISSUE", booking)])

    def test_driver_transport_and_autopilot_use_one_identical_row(self):
        self.assertEqual(self.sweep(2), [(1, "HOLD", "DISPATCH_PENDING")])
        self.assert_audit("PENDING", "INTENT")
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))
        self.assertEqual(self.ui.log.kids[-1].kids[0].value, TEXT)
        self.assertEqual(self.sweep(3), [(1, "DONE", ""), (2, "WAITING", "")])
        self.assert_audit("CONFIRMED", "ACKNOWLEDGED")
        before = self.ui.opens
        self.answer(2)
        for _ in range(2):
            self.assertEqual(self.sweep(0), [(1, "DONE", ""), (2, "DONE", "")])
            self.assertEqual(rows(self.auto, "SELECT state FROM tasks"), [("COMPLETED",)])
            self.assert_audit("CONFIRMED", "ACKNOWLEDGED")
            self.assertEqual((self.ui.pastes, self.ui.clicks, self.ui.opens), (1, 1, before))

    def test_focus_changes_while_resolving_the_action_no_click_or_restart(self):
        self.ui.send.before_action = lambda: setattr(self.ui, "focus", 777)
        self.assertEqual(self.sweep(2)[0][1], "HOLD")
        self.assertEqual(self.ui.editor.value, TEXT)
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 0))
        self.assert_audit("INTENT", "INTENT")
        self.ui.focus = self.ui.xid
        before = self.ui.opens
        self.assertEqual(self.sweep(2)[0][1], "HOLD")
        self.assertEqual((self.ui.pastes, self.ui.clicks, self.ui.opens), (1, 0, before))
        self.assert_audit("INTENT", "INTENT")

    def test_click_with_queued_instead_of_committed_evidence_is_terminal(self):
        self.ui.on_submit = lambda: setattr(self.ui.log.kids[-1].kids[1], "name", "Queued")
        self.assertEqual(self.sweep(2)[0][1], "HOLD")
        self.assertEqual((self.ui.pastes, self.ui.clicks), (1, 1))
        self.assert_audit("INTENT", "INTENT")
        self.ui.log.kids[-1].kids[1].name = "Delivered"
        before = self.ui.opens
        self.assertEqual(self.sweep(2)[0][1], "HOLD")
        self.assertEqual((self.ui.pastes, self.ui.clicks, self.ui.opens), (1, 1, before))
        self.assert_audit("INTENT", "INTENT")
