"""Offline deadlines, lost isolation and permanent fences. No external ports."""
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
import errno
import time
import unittest
from unittest.mock import patch

from watcher import controller as c, coordinator as q, runner
from watcher import test_acceptance_failures as r3
from watcher.tests import test_coordinator_queue as queue, test_desktop_reconcile as pilot


class ClosingBudget(r3.Fixture):
    def sweep(self, *, terminal=False, review_delay=0, ack_delay=0, changed=False):
        if terminal:
            self.task = replace(self.task, next_id=None)
        self.provision()
        self.start()
        self.finish(b"sample = 1\n")
        clock = SimpleNamespace(now=100.0)
        clock.monotonic = lambda: clock.now
        effects = []

        def review(snapshot):
            effects.append("review")
            clock.now += review_delay
            expected = {self.task.expected[0]: b"sample = 1\n"}
            if snapshot.files != expected or snapshot.digest != c.snapshot_digest(expected):
                return c.Review("FAIL")
            return c.Review("PASS")

        def dispatch(task, key):
            effects.append("dispatch")
            clock.now += ack_delay
            if changed:
                (self.out / "REPORT.md").write_bytes(b"new snapshot\n")
            return True  # synthetic callback contract, not evidence of delivery

        def tick():
            controller = c.Controller(self.roots, (self.task,), self.journal, review=review,
                                      dispatch=dispatch, clock=lambda: self.now)
            return controller.tick()[0]

        with patch.object(c, "time", clock):
            event = tick()
            self.assertEqual(tick(), event)
        self.assertEqual(effects, ["review"] if terminal else ["review", "dispatch"])
        return event.status, event.code

    def test_terminal_review_at_monotonic_cutoff_is_not_done(self):
        self.assertEqual(self.sweep(terminal=True, review_delay=self.task.timeout),
                         ("HOLD", "TIMED_OUT"))

    def test_dispatch_at_monotonic_cutoff_is_not_done_or_replayed(self):
        self.assertEqual(self.sweep(ack_delay=self.task.timeout),
                         ("HOLD", "DISPATCH_UNCERTAIN"))

    def test_changed_package_before_dispatch_returns_is_not_done(self):
        self.assertEqual(self.sweep(changed=True), ("HOLD", "DISPATCH_UNCERTAIN"))

    def test_timely_unchanged_control_still_closes(self):
        self.assertEqual(self.sweep(ack_delay=self.task.timeout - 1), ("DONE", ""))


class CombinedRefusal(unittest.TestCase):
    def test_no_isolation_and_no_signal_worker_never_become_issue_or_done(self):
        case = r3.FailureTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.ready()
        with patch.object(runner.subprocess, "Popen",
                          side_effect=BlockingIOError(errno.EAGAIN, "synthetic")) as spawn, \
                patch.object(q.threading.Thread, "start",
                             side_effect=RuntimeError("synthetic refusal")) as start:
            event = case.tick()
            self.assertEqual(runner.checker_issue(), "SPAWN_EAGAIN")
            self.assertEqual((event.status, event.code), ("HOLD", "NO_ISOLATION"))
            self.assertEqual(case.tick(), event)
            self.assertEqual((spawn.call_count, start.call_count), (1, 1))
        self.assertEqual(case.tick(), event)
        self.assertEqual(len(case.reviews), 1)
        self.assertEqual(case.intents(), [("SIGNAL", case.task.author, "NO_ISOLATION", None)])
        self.assertEqual((case.requests, case.receipts()), ([], []))
        self.assertEqual(case.sql("SELECT * FROM issue_windows"), [])


@contextmanager
def closing_clock():
    """Advance only after a real SQLite receipt commit. Leave the watchdog intact."""
    clock = SimpleNamespace(now=time.monotonic(), time=time.time, receipts=0)
    clock.monotonic = lambda: clock.now
    original = q.SQLiteCoordinator._db

    @contextmanager
    def transaction(self, *, write=False):
        with original(self, write=write) as db:
            yield db
            receipt = write and db.execute("SELECT 1 FROM receipts").fetchone()
        if receipt:
            clock.receipts += 1
            clock.now += 90

    with patch.object(q, "time", clock), patch.object(q.SQLiteCoordinator, "_db", transaction):
        yield clock


class ReceiptCommit(unittest.TestCase):
    def test_direct_queue_does_not_report_success_after_slow_commit(self):
        case = queue.QueueTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.authorize()
        with closing_clock() as clock:
            result = case.queue.issue(case.task, queue.KEY, queue.DIGEST)
        self.assertEqual(clock.receipts, 1, "did not reach the receipt commit")
        self.assertEqual(len(case.seen), 1)
        self.assertEqual(case.sql("SELECT request_key FROM receipts"), [(queue.KEY,)])
        self.assertFalse(case.queue.admitted(case.task))
        self.assertIs(result, False)

    def test_recovery_commit_expiry_fences_the_slot_without_resend(self):
        case = pilot.PilotRecovery()
        self.addCleanup(case.doCleanups)
        case.setUp()
        with closing_clock() as clock:
            key = case.pending()
            event = case.step()
        self.assertEqual(clock.receipts, 1, "did not reach the receipt commit")
        # A committed ACK remains evidence. It is not timely permission to advance.
        self.assertEqual(case.state(), ([("CONFIRMED", pilot.MESSAGE)], [(key, "ACCEPTED")]))
        self.assertEqual(case.step(), event)
        self.assertEqual([x[0] for x in case.calls], ["ready", "send", "confirm"])
        self.assertEqual(len(case.frames), 1)
        self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_UNCERTAIN"))


class UncertainRecovery(unittest.TestCase):
    def test_interrupted_dispatch_without_pending_cannot_send_or_restart_review(self):
        case = r3.FailureTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.ready()
        attempts = []

        def interrupt(task, key):
            attempts.append(key)
            raise r3.PowerLoss

        controller = c.Controller(case.roots, (case.task,), case.journal,
                                  review=lambda _: c.Review("PASS"), dispatch=interrupt)
        with self.assertRaises(r3.PowerLoss):
            controller.tick()

        def reopen():
            bridge = q.SQLiteCoordinator(case.queue, receiver=case.receive)
            callbacks = runner.Runner((case.task,), bridge)
            control = c.Controller(case.roots, (case.task,), case.journal,
                                   review=callbacks.review, dispatch=callbacks.dispatch)
            return control.tick()[0]

        with patch.object(runner.subprocess, "Popen", side_effect=AssertionError) as spawn, \
                patch.object(q.threading.Thread, "start", side_effect=AssertionError) as worker:
            event = reopen()
            self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_UNCERTAIN"))
            self.assertEqual(reopen(), event)
            spawn.assert_not_called()
            worker.assert_not_called()
        self.assertEqual(len(attempts), 1)
        self.assertEqual((case.requests, case.intents(), case.receipts()), ([], [], []))
