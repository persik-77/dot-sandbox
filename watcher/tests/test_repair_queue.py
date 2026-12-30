"""Synthetic R5 first-offer failure, using the unchanged pilot fixture."""
import unittest
from unittest.mock import patch

from watcher import coordinator
from watcher.tests import test_desktop_reconcile as pilot


class WatchdogRefusal(unittest.TestCase):
    def test_refused_first_watchdog_fences_issue_across_reopen(self):
        fixture = pilot.PilotRecovery()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        with patch.object(coordinator.threading.Thread, "start",
                          side_effect=RuntimeError("synthetic worker refusal")) as start:
            event = fixture.step()
            self.assertEqual(start.call_count, 1)
        self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_UNCERTAIN"))
        self.assertEqual(fixture.state(), ([], []))
        # Restore normal worker creation and reopen all stores. Never re-send,
        # re-check, infer PENDING or confuse the durable reservation with ACK.
        self.assertEqual(fixture.step(), event)
        self.assertEqual(fixture.calls, [])
        self.assertEqual(len(fixture.frames), 1)
        self.assertEqual(fixture.state(), ([], []))
        self.assertEqual(pilot.rows(fixture.source,
                                    "SELECT kind, task_hash, next_id FROM outbox"),
                         [("ISSUE", fixture.token, fixture.task.next_id)])
        self.assertEqual(pilot.rows(fixture.source, "SELECT COUNT(*) FROM issue_windows"),
                         [(1,)])
