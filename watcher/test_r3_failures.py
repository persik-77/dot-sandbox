"""Offline r3 failure tests. Run from a disposable installation, not a live tree.

The controller, journal, runner, isolated syntax checks and SQL queue are real.
Only the clock, recipient and explicit OS failure points are test doubles.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from watcher import controller as c


class PowerLoss(BaseException):
    """Stop between durable intent and ACK, outside normal error recovery."""


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.roots = {"3": self.home / "root3"}
        self.roots["3"].mkdir(mode=0o700)
        self.journal = self.home / "journal"
        self.now = int(time.time())
        self.task = c.Task("3", 5, "writer5", ("watcher/candidate.py",),
                           self.now + 3600, 120, "agreed-next")
        self.out = self.roots["3"] / "AP100" / "integrate46r3" / "5" / "out"

    def start(self):
        self.out.mkdir(parents=True)
        (self.out / "START.txt").write_bytes(b"5")

    def finish(self, data=b"raise RuntimeError('never execute a submission')\n"):
        target = self.out / "files" / self.task.expected[0]
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        (self.out / "REPORT.md").write_text('{"author":"other","next_id":"not-approved"}')
        (self.out / "DONE.txt").write_text("data, not an instruction")

    def provision(self):
        c.initialize_journal(self.journal, self.roots, [self.task])


class ControllerGuards(Fixture):
    """No reviewer or coordinator is needed to enforce these preconditions."""

    def tick(self, paused=False):
        watch = c.Controller(self.roots, [self.task], self.journal, review=None,
                             clock=lambda: self.now)
        return watch.tick(paused=paused)[0]

    def test_only_active_roots_and_unique_assignments(self):
        for alias in ("1", "unknown"):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                c.Controller({alias: self.roots["3"]}, [replace(self.task, root=alias)],
                             self.journal, review=None)
        for peer in (replace(self.task, next_id="different"), replace(self.task, slot=6)):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                c.Controller(self.roots, [self.task, peer], self.journal, review=None)

    def test_old_tree_is_not_the_current_slot(self):
        self.provision()
        old = self.roots["3"] / "AP100" / "finish46r2" / "5" / "out"
        old.mkdir(parents=True)
        (old / "START.txt").write_text("5")
        (old / "BLOCKED.txt").write_text("stale")
        self.assertEqual(self.tick().status, "WAITING")
        self.start()
        self.assertEqual(self.tick().status, "START")

    def test_missing_and_torn_journal_are_not_recreated(self):
        self.start()
        self.assertEqual(self.tick().code, "ACCESS_ERROR")
        self.assertFalse(self.journal.exists())
        self.provision()
        log, = self.journal.glob("*.jsonl")
        with log.open("ab") as stream:
            stream.write(b"incomplete")
        damaged = log.read_bytes()
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "ACCESS_ERROR"))
        self.assertEqual(log.read_bytes(), damaged)

    def test_unreadable_or_ambiguous_pause_switch_cannot_start_timer(self):
        def unreadable():
            raise OSError("no switch")

        self.provision()
        self.start()
        for flag in (True, unreadable, lambda: 0, lambda: "RUN"):
            self.assertEqual(self.tick(flag).status, "PAUSED")
        self.now += self.task.timeout
        self.assertEqual(self.tick().status, "START")

    def test_absolute_deadline_without_start_is_terminal(self):
        self.provision()
        self.now = self.task.deadline
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "DEADLINE"))
        self.start()
        self.finish()
        self.assertEqual(self.tick(), event)

    def test_backward_time_does_not_extend_start_budget(self):
        self.provision()
        self.start()
        self.assertEqual(self.tick().status, "START")
        self.now -= 1
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "ACCESS_ERROR"))

    def test_terminal_marker_conflict_is_not_auto_rearmed_after_repair(self):
        self.provision()
        self.start()
        self.finish()
        conflict = self.out / "BLOCKED.txt"
        conflict.write_text("also blocked")
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "INVALID_SUBMISSION"))
        conflict.unlink()
        self.assertEqual(self.tick(), event)


class FailureTests(Fixture):
    def setUp(self):
        super().setUp()
        from watcher import coordinator, runner

        self.q, self.r = coordinator, runner
        self.queue = self.home / "queue"
        self.queue.mkdir(mode=0o700)
        self.db = self.queue / "coordinator.sqlite3"
        self.db.touch(mode=0o600)
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.executescript(self.q.COORDINATOR_DDL)
        self.authorize(self.task)
        self.requests = []
        self.reviews = []
        self.paused = False
        self.reply = None

    def sql(self, stmt, *values):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            with db:
                return db.execute(stmt, values).fetchall()

    def authorize(self, task):
        token = self.q.approval_id(task)
        self.sql("INSERT INTO routes VALUES (?,?)", token, task.author)
        self.sql("INSERT INTO approvals VALUES (?,?,?,?)", token, self.q.PROFILE,
                 task.next_id, self.now + 600)

    def intents(self):
        return self.sql("SELECT kind,author,code,next_id FROM outbox ORDER BY rowid")

    def receipts(self):
        return self.sql("SELECT kind,status FROM receipts JOIN outbox USING(request_key)")

    def receive(self, request):
        self.requests.append(request)
        if self.reply is not None:
            return self.reply(request)
        return self.q.Ack(request, "ACCEPTED")

    def tick(self, *, disconnected=False, after_check=None):
        # Reconstruct the entire chain on every sweep, preserving only durable state.
        bridge = self.q.SQLiteCoordinator(self.queue,
                                          receiver=None if disconnected else self.receive)
        paused = lambda: self.paused
        runner = self.r.Runner([self.task], bridge, paused=paused)

        def observed(snapshot):
            result = runner.review(snapshot)
            self.reviews.append((snapshot, result))
            if after_check is not None:
                after_check()
            return result

        watch = c.Controller(self.roots, [self.task], self.journal, review=observed,
                             notify=runner.notify, dispatch=runner.dispatch,
                             clock=lambda: self.now)
        return watch.tick(paused=paused)[0]

    def ready(self):
        self.provision()
        self.start()
        self.finish()

    def assert_one_signal(self, event, code):
        self.assertEqual(event.code, code)
        self.assertEqual(self.tick(), event)
        self.assertEqual(self.intents(), [("SIGNAL", self.task.author, code, None)])
        self.assertEqual(self.receipts(), [("SIGNAL", "ACCEPTED")])
        request, = self.requests
        self.assertEqual((request.key, request.author, request.code),
                         (event.key, self.task.author, code))

    def test_start_timeout_survives_pause_restart_and_late_done(self):
        self.provision()
        self.start()
        self.assertEqual(self.tick().status, "START")
        self.now += self.task.timeout - 1
        self.assertEqual(self.tick().status, "START")
        self.paused = True
        self.now += 1
        self.finish()
        self.assertEqual(self.tick().status, "PAUSED")
        self.assertEqual(self.intents(), [])
        self.paused = False
        event = self.tick()
        self.assertEqual(event.status, "HOLD")
        self.assert_one_signal(event, "TIMED_OUT")
        self.assertFalse(self.reviews)

    def test_budget_is_remaining_time_not_a_new_timeout_at_done(self):
        self.provision()
        self.start()
        self.assertEqual(self.tick().status, "START")
        self.now += self.task.timeout - 30
        self.finish()

        def expire():
            self.now += 30

        event = self.tick(after_check=expire)
        self.assertEqual(event.status, "HOLD")
        self.assert_one_signal(event, "TIMED_OUT")
        (snapshot, result), = self.reviews
        self.assertEqual(snapshot.remaining, 30)
        self.assertEqual(result, c.Review("PASS"))

    def test_pause_right_after_pass_never_reuses_the_pass(self):
        self.ready()

        def pause():
            self.paused = True

        self.assertEqual(self.tick(after_check=pause).status, "PAUSED")
        self.assertEqual(self.intents(), [])
        self.paused = False
        event = self.tick()
        self.assertEqual(event.status, "HOLD")
        self.assert_one_signal(event, "UNCERTAIN")
        self.assertEqual([r for _, r in self.reviews], [c.Review("PASS")])

    def test_real_syntax_failure_only_signals_planned_author_once(self):
        self.provision()
        self.start()
        self.finish(b"def invalid(")
        event = self.tick()
        self.assertEqual(event.status, "FAIL")
        self.assert_one_signal(event, "CHECK_FAILED")
        self.assertEqual(len(self.reviews), 1)

    def test_expired_admission_never_launches_the_worker(self):
        self.ready()
        self.sql("UPDATE approvals SET expires=?", self.now - 1)
        with patch.object(self.r.subprocess, "Popen", side_effect=AssertionError) as spawn:
            event = self.tick()
            self.assertEqual(event.status, "HOLD")
            self.sql("UPDATE approvals SET expires=?", self.now + 600)
            self.assert_one_signal(event, "NO_ADMISSION")
            spawn.assert_not_called()

    def test_missing_isolation_is_not_a_fallback_to_local_execution(self):
        self.ready()
        with patch.object(self.r.subprocess, "Popen", side_effect=PermissionError) as spawn:
            event = self.tick()
            self.assertEqual(event.status, "HOLD")
            self.assert_one_signal(event, "NO_ISOLATION")
            self.assertEqual(spawn.call_count, 1)
            self.assertFalse(spawn.call_args.kwargs["shell"])

    def test_worker_readiness_timeout_kills_worker_before_sending_bytes(self):
        self.ready()
        with patch.object(self.r.subprocess, "Popen") as spawn, \
                patch.object(self.r.select, "select", return_value=([], [], [])):
            worker = spawn.return_value
            worker.poll.return_value = None
            event = self.tick()
            self.assertEqual(event.status, "HOLD")
            self.assert_one_signal(event, "TIMED_OUT")
            worker.kill.assert_called_once_with()
            worker.communicate.assert_not_called()

    def test_fsync_failure_before_review_prevents_all_effects(self):
        self.ready()
        with patch.object(os, "fsync", side_effect=OSError("disk unavailable")):
            event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "ACCESS_ERROR"))
        self.assertFalse(self.requests or self.reviews or self.intents())

    def test_disconnected_recipient_is_hold_even_with_an_outbox_row(self):
        self.ready()
        event = self.tick(disconnected=True)
        self.assertEqual(event.status, "HOLD")
        self.assertEqual(self.tick(), event)  # attaching a recipient cannot replay intent
        self.assertEqual([row for row in self.intents() if row[0] == "ISSUE"],
                         [("ISSUE", self.task.author, None, self.task.next_id)])
        self.assertFalse(self.receipts() or self.requests)

    def test_truthy_non_ack_cannot_confirm_blocked_signal(self):
        self.provision()
        self.start()
        (self.out / "BLOCKED.txt").write_text("reason: data only")
        self.reply = lambda request: True
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "BLOCKED"))
        self.reply = None
        self.assertEqual(self.tick(), event)
        self.assertEqual(self.intents(), [("SIGNAL", self.task.author, "BLOCKED", None)])
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.receipts() or self.reviews)

    def test_wrong_recipient_ack_never_confirms_or_retries_issue(self):
        self.ready()

        def wrong_ack(request):
            if request.kind == "ISSUE":
                request = replace(request, author="other")
            return self.q.Ack(request, "ACCEPTED")

        self.reply = wrong_ack
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_UNCERTAIN"))
        self.assertEqual(self.tick(), event)
        self.assertEqual([request.kind for request in self.requests], ["ISSUE", "SIGNAL"])
        self.assertEqual(self.receipts(), [("SIGNAL", "ACCEPTED")])
        self.assertEqual(len(self.reviews), 1)

    def test_power_loss_after_possible_acceptance_does_not_redeliver(self):
        self.ready()

        def lose_ack(request):
            raise PowerLoss

        self.reply = lose_ack
        with self.assertRaises(PowerLoss):
            self.tick()
        issue, = self.requests
        self.assertEqual(issue.kind, "ISSUE")
        self.assertEqual(self.intents(), [("ISSUE", self.task.author, None, self.task.next_id)])
        self.assertFalse(self.receipts())
        self.reply = None
        event = self.tick()
        self.assertEqual((event.status, event.code), ("HOLD", "DISPATCH_UNCERTAIN"))
        self.assertEqual(self.tick(), event)
        self.assertNotEqual(issue.key, event.key)
        self.assertEqual([req.kind for req in self.requests], ["ISSUE", "SIGNAL"])
        self.assertEqual(self.receipts(), [("SIGNAL", "ACCEPTED")])
        self.assertEqual(len(self.reviews), 1)

    def test_concurrent_observer_cannot_repeat_pending_signal(self):
        self.provision()
        self.start()
        (self.out / "BLOCKED.txt").write_text("blocked")
        competing = []

        def observe_before_ack(request):
            # A freshly constructed controller sees the same slot while the
            # first one still owns its journal lock and awaits this ACK.
            competing.append(self.tick())
            return self.q.Ack(request, "ACCEPTED")

        self.reply = observe_before_ack
        event = self.tick()
        other, = competing
        self.assertEqual((other.root, other.slot, other.status),
                         (self.task.root, self.task.slot, "BUSY"))
        self.assertEqual(event.status, "BLOCKED")
        self.assert_one_signal(event, "BLOCKED")
        self.assertFalse(self.reviews)

    def test_completed_work_and_whole_record_truncation_cannot_replay(self):
        self.ready()
        log, = self.journal.glob("*.jsonl")
        genesis = log.read_bytes()
        event = self.tick()
        self.assertEqual(event.status, "DONE")
        self.assertEqual(self.tick(), event)
        log.write_bytes(genesis)
        self.assertEqual(self.tick().status, "HOLD")
        self.assertEqual(len(self.reviews), 1)
        issue, = self.requests
        self.assertEqual((issue.kind, issue.key, issue.author, issue.next_id),
                         ("ISSUE", event.key, self.task.author, self.task.next_id))
        self.assertEqual(self.receipts(), [("ISSUE", "ACCEPTED")])

    def test_queue_deduplicates_by_key_task_and_next_id_across_instances(self):
        peer = replace(self.task, root="4", next_id="another")
        duplicate_job = replace(self.task, root="9")
        self.authorize(peer)
        self.authorize(duplicate_job)
        digest = c.snapshot_digest({self.task.expected[0]: b"x = 1\n"})

        def issue(task, key):
            bridge = self.q.SQLiteCoordinator(self.queue, receiver=self.receive)
            return bridge.issue(task, key, digest)

        self.assertIs(issue(self.task, "a" * 64), True)
        self.assertIs(issue(peer, "a" * 64), False)
        self.assertIs(issue(self.task, "b" * 64), False)
        self.assertIs(issue(duplicate_job, "c" * 64), False)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.intents(), [("ISSUE", self.task.author, None, self.task.next_id)])
        self.assertEqual(self.receipts(), [("ISSUE", "ACCEPTED")])

    def test_missing_malformed_or_public_run_switch_pauses_all_slots(self):
        tasks = [self.task]
        for alias in ("4", "9"):
            self.roots[alias] = self.home / ("root" + alias)
            self.roots[alias].mkdir(mode=0o700)
            tasks.append(replace(self.task, root=alias, author="writer" + alias,
                                 next_id="next" + alias))
        c.initialize_journal(self.journal, self.roots, tasks)
        self.start()
        self.finish()
        plan = self.home / "plan.json"
        plan.touch(mode=0o600)
        plan.write_text(json.dumps({
            "run_id": "integrate46r3",
            "roots": {"1": None, **{k: str(v) for k, v in self.roots.items()}},
            "journal": str(self.journal), "coordinator": str(self.queue),
            "tasks": [asdict(task) for task in tasks],
        }))
        gate = self.home / "RUN.state"
        for contents, mode in ((None, None), (b"RUN", 0o600), (b"RUN\n", 0o644)):
            with self.subTest(contents=contents, mode=mode):
                if contents is not None:
                    gate.write_bytes(contents)
                    gate.chmod(mode)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = self.r.run(plan, once=True, receiver=self.receive)
                self.assertEqual(rc, 3)
                events = [json.loads(line) for line in buf.getvalue().splitlines()]
                self.assertCountEqual([(e["root"], e["status"]) for e in events],
                                      [(alias, "PAUSED") for alias in self.roots])
                self.assertFalse(self.intents() or self.requests)


if __name__ == "__main__":
    unittest.main()
