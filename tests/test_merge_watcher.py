"""Path policy and transport regressions. No desktop, network or live data."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_transport_driver as fixture
from watcher import config_live, live, receiver_host, runner, transport


class ControlPaths(unittest.TestCase):
    def test_reserved_ancestors_refused_before_control_io_or_transport(self):
        for part in ("1", "2", "01", "002", "Dot Sandbox 4", "Lab12"):
            with self.subTest(component=part):
                plan = Path("/fixture/AP100/project") / part / "out/copy/tmp/control/live.json"
                with (patch.object(receiver_host, "_identity", side_effect=AssertionError) as identity,
                      patch.object(runner, "_control_bytes", side_effect=AssertionError) as read,
                      patch.object(runner, "_check", side_effect=AssertionError) as checker,
                      patch.object(live, "Transport", side_effect=AssertionError) as port,
                      redirect_stdout(StringIO()) as output):
                    with self.assertRaises(ValueError):
                        config_live._path(str(plan))
                    self.assertIs(live.preflight(plan), False)
                    self.assertEqual(live.run(plan, driver=fixture.Driver(), once=True), 2)
                self.assertEqual(json.loads(output.getvalue()),
                                 {"status": "HOLD", "code": "ACCESS_ERROR"})
                for operation in (identity, read, checker, port):
                    operation.assert_not_called()

    def test_digits_in_names_are_not_reserved_components(self):
        # Lexical check only: never load this path or create operator controls.
        path = "/fixture/AP100/project15/slot2/dot3/control/live.json"
        self.assertEqual(config_live._pilot_path(path), Path(path))


class CommittedHistory(unittest.TestCase):
    prefix = (("old-user", "user"), ("old-reply", "assistant"),
              ("last-user", "user"), ("last-reply", "assistant"))

    def prepare(self, returned):
        driver = fixture.Driver()
        previous = transport.Row(3, "last-user", "user", "previous")
        driver.state = replace(fixture.EMPTY, row=previous, history=self.prefix)
        driver.return_id = returned
        port = transport.Transport(driver, fixture.LANE, fixture.PIN)
        self.assertTrue(receiver_host._ready(port.readiness(fixture.LANE), fixture.LANE))
        return driver, port

    def test_existing_id_is_not_pending_and_cannot_rearm(self):
        for returned, role in self.prefix:
            with self.subTest(returned=returned, role=role), fixture.offered():
                driver, port = self.prepare(returned)
                self.assertEqual(port.send(fixture.LANE, fixture.TEXT), fixture.HOLD)
                self.assertEqual(driver.calls.count("return"), 1)
                before = driver.calls.copy()
                self.assertFalse(receiver_host._ready(port.readiness(fixture.LANE), fixture.LANE))
                self.assertEqual(port.send(fixture.LANE, fixture.TEXT), fixture.HOLD)
                self.assertEqual(driver.calls, before)

    def test_fresh_id_needs_the_intact_prefix_after_reopen(self):
        new = fixture.NEW.message_id
        with fixture.offered():
            driver, port = self.prepare(new)
            sent = port.send(fixture.LANE, fixture.TEXT)
        self.assertIs(type(sent), receiver_host.Pending)
        row = replace(fixture.NEW, seq=len(self.prefix) + 1)
        driver.state = replace(fixture.EMPTY, row=row, history=self.prefix + ((new, "user"),))
        with fixture.offered():
            reopened = transport.Transport(driver, fixture.LANE, fixture.PIN)
            proof = reopened.confirm(fixture.REQUEST, fixture.LANE, fixture.TEXT, sent.message_id)
        self.assertEqual(proof, receiver_host.Confirmation(fixture.REQUEST, sent.message_id))
        self.assertEqual(driver.calls.count("return"), 1)
