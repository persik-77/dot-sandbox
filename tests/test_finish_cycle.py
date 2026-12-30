"""Synthetic pilot regressions. Real SQLite, isolated checker, inert screen only."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from autopilot import db_schema, task_journal, stage_attempts, action_reservations
from autopilot.contracts import ConflictError, digest
from watcher import controller, coordinator, launch, live

if __package__:
    from . import test_desktop_recovery as fixture
else:
    import test_desktop_recovery as fixture


class Interrupted(BaseException):
    """Stop the disposable caller at a commit boundary, not a handled refusal."""


class Requests(unittest.TestCase):
    def setUp(self):
        db = self.db = self.enterContext(closing(db_schema.connect(":memory:")))
        with task_journal.transaction(db):
            db_schema.create_schema(db)
        task_journal.create_task(db, "test", "synthetic", {}, 1)
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES('test','stage','{}')")
            self.attempt = stage_attempts.begin_attempt(db, "test", "stage", {}, 5)
        self.data, self.result = digest("input"), digest("receipt")

    def book(self):
        with task_journal.transaction(self.db):
            key, fresh = action_reservations.reserve(self.db, self.attempt, "ISSUE", self.data, 10)
            self.assertIs(fresh, True)
        return key

    def test_changed_intent_clock_is_not_a_valid_replay_or_first_ack(self):
        key = self.book()
        self.db.execute("UPDATE requests SET updated_ms=11")
        before = action_reservations.lookup(self.db, key)
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, key, self.data, self.result, 20)
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.reserve(self.db, self.attempt, "ISSUE", self.data, 21)
        self.assertEqual(action_reservations.lookup(self.db, key), before)

    def test_intent_cannot_precede_its_attempt_on_recovery(self):
        key = self.book()
        self.db.execute("UPDATE attempts SET started_ms=11")
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, key, self.data, self.result, 20)
        self.assertEqual(action_reservations.lookup(self.db, key)["status"], "INTENT")

    def test_changed_insert_cannot_publish_a_fresh_grant(self):
        self.db.execute("CREATE TEMP TRIGGER alter_insert AFTER INSERT ON requests "
                        "BEGIN UPDATE requests SET action='different'; END")
        with self.assertRaises(ConflictError):
            self.book()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)

    def test_changed_ack_and_its_journal_are_rolled_back(self):
        key = self.book()
        self.db.execute("CREATE TEMP TRIGGER alter_receipt AFTER UPDATE OF status ON requests "
                        "BEGIN UPDATE requests SET result_digest=OLD.input_digest; END")
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            action_reservations.acknowledge(self.db, key, self.data, self.result, 20)
            task_journal.append_event(self.db, "test", "ISSUE_CONFIRMED", {"request_id": key}, 20)
        self.assertEqual(action_reservations.lookup(self.db, key)["status"], "INTENT")
        self.assertEqual([e.kind for e in task_journal.history(self.db, "test")], ["CREATED"])

    def test_preserve_exact_closed_attempt_replay_without_any_new_grant(self):
        key = self.book()
        with task_journal.transaction(self.db):
            stage_attempts.finish_attempt(self.db, self.attempt, "UNKNOWN", 12)
            action_reservations.acknowledge(self.db, key, self.data, self.result, 13)
        before = self.db.total_changes
        with task_journal.transaction(self.db):
            self.assertEqual(action_reservations.reserve(self.db, self.attempt, "ISSUE", self.data, 2),
                             (key, False))
            action_reservations.acknowledge(self.db, key, self.data, self.result, 1)
        self.assertEqual(self.db.total_changes, before)


class PilotCycle(unittest.TestCase):
    def setUp(self):
        # Reuse the independent launcher fixture, without inheriting/discovering
        # its existing tests. The native driver raises if it is ever constructed.
        self.p = fixture.Acceptance()
        self.addCleanup(self.close_fixture)
        self.p.setUp()
        self.p.cold()
        self.booked = self.p.issue()

    def close_fixture(self):
        # doCleanups() reports a failed native-driver guard via its return.
        self.assertTrue(self.p.doCleanups())

    def revoke_second(self):
        with closing(sqlite3.connect(self.p.queue)) as db, db:
            changed = db.execute("DELETE FROM approvals WHERE next_id IS NULL")
            self.assertEqual(changed.rowcount, 1)

    def assert_single(self, *, received=False, ack=False):
        self.assertEqual(fixture.rows(self.p.queue,
                         "SELECT request_key FROM outbox WHERE kind='ISSUE'"), [(self.booked[1],)])
        self.assertEqual(fixture.rows(self.p.queue, "SELECT request_key,status FROM receipts"),
                         [(self.booked[1], "ACCEPTED")] if received else [])
        self.assertEqual(fixture.rows(self.p.auto, "SELECT request_id,status FROM requests"),
                         [(self.booked[3], "ACKNOWLEDGED" if ack else "INTENT")])
        self.assertEqual(fixture.rows(self.p.auto,
                         "SELECT COUNT(*) FROM events WHERE kind='ISSUE_CONFIRMED'"),
                         [(int(ack),)])

    def held(self, screen):
        rows = self.p.invoke(launch.main, ["--once", str(self.p.plan)], 2, driver=screen)
        self.assertTrue(rows)
        self.assertEqual(rows[0]["status"], "HOLD")
        self.assertNotIn(2, [row.get("slot") for row in rows])

    def test_second_grant_revoked_between_ticks_cannot_confirm(self):
        self.revoke_second()
        for _ in range(2):
            screen = fixture.Screen(fixture.AFTER)
            self.held(screen)
            self.assertEqual(screen.calls, [])
            self.assert_single()
        self.assertEqual(fixture.rows(self.p.host, "SELECT state FROM intents"), [("PENDING",)])

    def test_second_grant_revoked_during_only_observation_burns_check(self):
        screen = fixture.Screen(fixture.AFTER)
        observe = screen.observe

        def revoked(deadline):
            view = observe(deadline)
            self.revoke_second()
            return view

        screen.observe = revoked
        self.held(screen)
        self.assertEqual(screen.calls, ["observe"])
        self.assertEqual(fixture.rows(self.p.host, "SELECT state FROM intents"), [("CHECKING",)])
        self.held(screen)
        self.assertEqual(screen.calls, ["observe"])
        self.assert_single()

    def test_revocation_after_host_proof_prevents_queue_receipt(self):
        run = coordinator._Call.run

        def after_host(call, callback):
            result = run(call, callback)
            if call.request.kind == "ISSUE" and result is not None:
                self.revoke_second()
            return result

        screen = fixture.Screen(fixture.AFTER)
        with patch.object(coordinator._Call, "run", after_host):
            self.held(screen)
        self.assertEqual(screen.calls, ["observe"])
        self.assertEqual(fixture.rows(self.p.host, "SELECT state FROM intents"), [("CONFIRMED",)])
        self.assert_single()

    def test_revocation_after_queue_receipt_cannot_create_autopilot_ack(self):
        save = controller._Ledger.save

        def after_done(log, **changes):
            result = save(log, **changes)
            if log.task.slot == 1 and changes.get("phase") == "DONE":
                self.revoke_second()
            return result

        screen = fixture.Screen(fixture.AFTER)
        with patch.object(controller._Ledger, "save", after_done):
            self.held(screen)
        self.assertEqual(screen.calls, ["observe"])
        self.assert_single(received=True)

    def test_wrong_attempt_opening_stops_even_read_only_recovery(self):
        with closing(sqlite3.connect(self.p.auto)) as db, db:
            db.execute("UPDATE events SET payload_json=(SELECT payload_json FROM events "
                       "WHERE kind='ATTEMPT_OPENED' ORDER BY seq LIMIT 1) "
                       "WHERE seq=(SELECT max(seq) FROM events WHERE kind='ATTEMPT_OPENED')")
        screen = fixture.Screen(fixture.AFTER)
        self.held(screen)
        self.assertEqual(screen.calls, [])
        self.assert_single()

    def test_check_after_reservation_is_not_a_valid_history(self):
        with closing(sqlite3.connect(self.p.auto)) as db, db:
            first, second = db.execute("SELECT seq,kind,payload_json FROM events WHERE "
                                       "kind IN ('CHECKED','ISSUE_RESERVED') ORDER BY seq")
            db.executemany("UPDATE events SET kind=?,payload_json=? WHERE seq=?",
                           [(second[1], second[2], first[0]), (first[1], first[2], second[0])])
        screen = fixture.Screen(fixture.AFTER)
        self.held(screen)
        self.assertEqual(screen.calls, [])
        self.assert_single()

    def test_invalid_intent_clock_stops_before_observation(self):
        with closing(sqlite3.connect(self.p.auto)) as db, db:
            db.execute("UPDATE requests SET updated_ms=created_ms+1")
        screen = fixture.Screen(fixture.AFTER)
        self.held(screen)
        self.assertEqual(screen.calls, [])
        self.assert_single()

    def test_corrupted_ack_time_never_unlocks_final_check(self):
        self.p.acknowledge(self.booked)
        self.p.answer(2)
        with closing(sqlite3.connect(self.p.auto)) as db, db:
            db.execute("UPDATE requests SET updated_ms=created_ms-1")
        screen = fixture.Screen(fixture.AFTER)
        self.held(screen)
        self.assertEqual(screen.calls, [])
        self.assert_single(received=True, ack=True)
        self.assertEqual(fixture.rows(self.p.auto, "SELECT COUNT(*) FROM artifacts"), [(1,)])

    def test_out_of_window_receipt_never_unlocks_final_check(self):
        self.p.acknowledge(self.booked)
        self.p.answer(2)
        with closing(sqlite3.connect(self.p.queue)) as db, db:
            db.execute("UPDATE receipts SET created=(SELECT grant_expires FROM issue_windows)")
        screen = fixture.Screen(fixture.AFTER)
        self.held(screen)
        self.assertEqual(screen.calls, [])
        self.assert_single(received=True, ack=True)
        self.assertEqual(fixture.rows(self.p.auto, "SELECT COUNT(*) FROM artifacts"), [(1,)])

    def test_recover_after_receipt_before_ack_commit_without_new_observation(self):
        post = task_journal.append_event

        def interrupted(db, task, kind, payload, now_ms):
            event = post(db, task, kind, payload, now_ms)
            if kind == "ISSUE_CONFIRMED":
                raise Interrupted
            return event

        screen = fixture.Screen(fixture.AFTER)
        with patch.object(task_journal, "append_event", interrupted), self.assertRaises(Interrupted):
            self.p.tick(screen, 3)
        self.assertEqual(screen.calls, ["observe"])
        self.assert_single(received=True)
        self.recover()

    def test_recover_after_ack_commit_without_duplicate_event(self):
        accept = live._Pilot.accepted

        def interrupted(pilot, key, receipt):
            accept(pilot, key, receipt)
            raise Interrupted

        screen = fixture.Screen(fixture.AFTER)
        with patch.object(live._Pilot, "accepted", interrupted), self.assertRaises(Interrupted):
            self.p.tick(screen, 3)
        self.assertEqual(screen.calls, ["observe"])
        self.assert_single(received=True, ack=True)
        self.recover()

    def recover(self):
        screen = fixture.Screen(fixture.AFTER)
        events = self.p.tick(screen, 3)
        self.assertEqual([e[1] for e in events], ["DONE", "WAITING"])
        self.assertEqual(screen.calls, [])
        self.assert_single(received=True, ack=True)
        self.p.finish(self.booked)
        self.assert_single(received=True, ack=True)
