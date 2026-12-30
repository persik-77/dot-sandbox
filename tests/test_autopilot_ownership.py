"""Ownership checks against W2, using real A014 events and file-backed SQLite."""

import sqlite3
import tempfile
import traceback
import unittest
from contextlib import closing
from pathlib import Path

from autopilot.contracts import ConflictError, ContractError, Fence, State, new_id
from autopilot.db_schema import connect, create_schema
from autopilot.task_journal import append_event, create_task, history, transaction, transition
from autopilot import task_ownership as ownership
from autopilot.task_ownership import assert_fence, claim, release, release_reconciled, renew


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite3"
        self.db = self.connection()
        self.t, self.u, self.a, self.b = (new_id() for _ in range(4))
        with transaction(self.db):
            create_schema(self.db)
        for key in (self.t, self.u):
            create_task(self.db, key, "demo", {}, 0)
        self.other = self.connection()

    def connection(self):
        db = connect(self.path)
        self.addCleanup(db.close)
        return db

    def row(self, task, db=None):
        db = self.db if db is None else db
        row = db.execute(
            "SELECT owner_id, generation, chat_key, workspace_key, expires_ms "
            "FROM owners WHERE task_id=?", (task,)
        ).fetchone()
        return None if row is None else tuple(row)

    def acquire(self):
        with transaction(self.db):
            return claim(self.db, self.t, self.a, "chat", "work", 10, 5)

    def payload(self, fence, deadline):
        return {
            "owner_id": fence.owner_id, "generation": fence.generation,
            "expires_ms": deadline, "writers_stopped": True, "reconciled": True,
        }

    def confirm_for_test(self, fence, deadline):
        # Tests exercise protocol, not actual external process termination.
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.row(fence.task_id)[:2], (fence.owner_id, fence.generation))
        self.assertEqual(self.row(fence.task_id)[-1], deadline)
        return True

    def recover(self, fence, now=17, deadline=15, verify=None, journal=append_event):
        release_reconciled(
            self.db, fence, now, observed_expiry_ms=deadline,
            verify_stopped=self.confirm_for_test if verify is None else verify,
            append_event=journal,
        )

    def test_reconciled_release_is_a_public_additive_export(self):
        self.assertEqual(
            ownership.__all__,
            ["claim", "assert_fence", "renew", "release", "release_reconciled"],
        )
        self.assertIs(ownership.release_reconciled, release_reconciled)

    def test_mutations_require_transaction(self):
        with self.assertRaises(ContractError):
            claim(self.db, self.t, self.a, "chat", "work", 10, 5)
        self.assertIsNone(self.row(self.t))
        fence = self.acquire()
        with self.assertRaises(ContractError):
            renew(self.db, fence, 11, 40)
        with self.assertRaises(ContractError):
            release(self.db, fence, 11)
        with self.assertRaises(ContractError):
            self.recover(fence)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))

    def test_two_connections_serialize_and_cannot_see_uncommitted_claim(self):
        self.other.execute("PRAGMA busy_timeout=0")
        with transaction(self.db):
            fence = claim(self.db, self.t, self.a, "chat", "work", 10, 5)
            self.other.execute("BEGIN")
            try:
                with self.assertRaises(ConflictError):
                    assert_fence(self.other, fence, 11)
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    claim(self.other, self.t, self.b, "new", "other", 11, 5)
                self.assertEqual(busy.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
            finally:
                self.other.rollback()
        with transaction(self.other):
            with self.assertRaises(ConflictError):
                claim(self.other, self.t, self.b, "new", "other", 11, 5)
            assert_fence(self.other, fence, 11)

    def test_resource_conflicts_atomic_and_keys_exact(self):
        first = self.acquire()
        with transaction(self.other):
            for chat, work in [("chat", "other"), ("other", "work")]:
                with self.subTest(chat=chat, work=work), self.assertRaises(ConflictError):
                    claim(self.other, self.u, self.b, chat, work, 11, 5)
            second = claim(self.other, self.u, self.b, "Chat", " work'界 ", 11, 5)
        self.assertEqual(self.row(self.u), (self.b, 1, "Chat", " work'界 ", 16))
        assert_fence(self.db, first, 11)
        assert_fence(self.db, second, 11)
        with transaction(self.db):
            release(self.db, second, 12)
            with self.assertRaises(ConflictError):
                claim(self.db, self.u, self.b, "chat", "unused", 12, 5)
            self.assertEqual(self.row(self.u), (self.b, 1, None, None, 0))
            assert_fence(self.db, first, 12)

    def test_same_owner_reacquires_with_new_generation_and_old_fence_fails(self):
        first = self.acquire()
        with transaction(self.db):
            with self.assertRaises(ConflictError):
                claim(self.db, self.t, self.a, "chat", "work", 11, 5)
            release(self.db, first, 11)
            self.assertEqual(self.row(self.t), (self.a, 1, None, None, 0))
            with self.assertRaises(ConflictError):
                release(self.db, first, 11)
            next_owner = claim(self.db, self.u, self.b, "chat", "work", 11, 5)
        reopened = self.connection()
        with transaction(reopened):
            second = claim(reopened, self.t, self.a, "new", "new", 12, 5)
            self.assertEqual(second.generation, first.generation + 1)
            for bad in (first, Fence(self.t, self.b, 2), Fence(self.u, self.a, 1)):
                with self.subTest(fence=bad):
                    with self.assertRaises(ConflictError):
                        assert_fence(reopened, bad, 12)
                    with self.assertRaises(ConflictError):
                        renew(reopened, bad, 12, 30)
                    with self.assertRaises(ConflictError):
                        release(reopened, bad, 12)
        assert_fence(self.db, second, 12)
        assert_fence(self.db, next_owner, 12)
        self.assertEqual(self.row(self.t), (self.a, 2, "new", "new", 17))

    def test_renew_is_rollback_safe_and_deadline_exclusive(self):
        fence = self.acquire()
        self.db.execute("BEGIN IMMEDIATE")
        renew(self.db, fence, 14, 6)
        assert_fence(self.db, fence, 19)
        with self.assertRaises(ConflictError):
            assert_fence(self.db, fence, 20)
        release(self.db, fence, 19)
        self.db.rollback()
        self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
        with transaction(self.other):
            renew(self.other, fence, 14, 6)
        assert_fence(self.db, fence, 19)
        with self.assertRaises(ConflictError):
            assert_fence(self.db, fence, 20)

    def test_expiry_never_steals_or_proves_stopped_writers(self):
        fence = self.acquire()
        db = self.connection()
        with transaction(db):
            with self.assertRaises(ConflictError):
                assert_fence(db, fence, 15)
            with self.assertRaises(ConflictError):
                renew(db, fence, 15, 5)
            with self.assertRaises(ConflictError):
                release(db, fence, 15)
            for task, owner, chat, work in [
                (self.t, self.a, "chat", "work"), (self.t, self.b, "other", "new"),
                (self.u, self.b, "chat", "new"), (self.u, self.b, "other", "work"),
            ]:
                with self.subTest(task=task, chat=chat), self.assertRaises(ConflictError):
                    claim(db, task, owner, chat, work, 99, 5)
        self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
        self.assertIsNone(self.row(self.u))

    def test_precommitted_reconciliation_is_not_a_release_ticket(self):
        fence = self.acquire()
        with transaction(self.db):
            old = append_event(
                self.db, self.t, "OWNER_RECONCILED", self.payload(fence, 15), 17
            )
            # Manually appending an event is insufficient even before commit.
            with self.assertRaises(ConflictError):
                release(self.db, fence, 17)
        reopened = self.connection()
        with transaction(reopened):
            with self.assertRaises(ConflictError):
                release(reopened, fence, 17)
            with self.assertRaises(ConflictError):
                renew(reopened, fence, 17, 100)
        with transaction(self.db):
            for evidence in (None, False, 1):
                with self.subTest(evidence=evidence), self.assertRaises(ConflictError):
                    self.recover(fence, verify=lambda *_: evidence)
            with self.assertRaises(ConflictError):
                self.recover(fence, journal=lambda *_: old)
        self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
        self.assertEqual(history(reopened, self.t)[-1], old)

    def test_verifier_exception_preserves_lease_and_does_not_write_event(self):
        fence = self.acquire()
        calls = []

        def unavailable(checked, expiry):
            calls.append((checked, expiry))
            self.assertTrue(self.db.in_transaction)
            raise RuntimeError("independent verifier unavailable")

        def unexpected_append(*_):
            self.fail("an event was attempted without confirmed stop")

        with transaction(self.db):
            with self.assertRaisesRegex(RuntimeError, "independent verifier unavailable"):
                self.recover(fence, verify=unavailable, journal=unexpected_append)
            self.assertEqual(len(history(self.db, self.t)), 1)
        self.assertEqual(calls, [(fence, 15)])
        self.assertEqual(len(history(self.other, self.t)), 1)
        self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))

    def test_reconciled_release_rejects_event_for_another_task(self):
        fence = self.acquire()
        misrouted = []

        def append_for_other_task(db, task_id, kind, payload, now_ms):
            self.assertEqual(task_id, fence.task_id)
            event = append_event(db, self.u, kind, payload, now_ms)
            misrouted.append(event)
            return event

        with transaction(self.db):
            # The other task has the same owner, generation and deadline,
            # but different resources. Identical metadata is not authority.
            other_fence = claim(self.db, self.u, self.a, "other-chat", "other-work", 10, 5)
            self.assertEqual(other_fence.generation, fence.generation)
            with self.assertRaisesRegex(ConflictError, "not appended atomically"):
                self.recover(fence, journal=append_for_other_task)
            self.assertEqual([e.kind for e in history(self.db, self.t)], ["CREATED"])
            self.assertEqual([e.kind for e in history(self.db, self.u)], ["CREATED"])
        self.assertEqual(len(misrouted), 1)
        self.assertEqual(misrouted[0].task_id, self.u)
        self.assertEqual(misrouted[0].payload, self.payload(fence, 15))
        self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))
        self.assertEqual(
            self.row(self.u, self.other), (self.a, 1, "other-chat", "other-work", 15)
        )
        self.assertEqual([e.kind for e in history(self.other, self.t)], ["CREATED"])
        self.assertEqual([e.kind for e in history(self.other, self.u)], ["CREATED"])

    def test_reconciled_release_with_actual_a014_commits_event_and_generation(self):
        fence = self.acquire()
        proof_calls = []

        def confirm(checked, expiry):
            proof_calls.append((checked, expiry, self.db.in_transaction))
            return self.confirm_for_test(checked, expiry)

        with transaction(self.db):
            with self.assertRaises(ConflictError):
                release(self.db, fence, 15)
            release_reconciled(
                self.db, fence, 15, observed_expiry_ms=15,
                verify_stopped=confirm, append_event=append_event,
            )
            self.assertEqual(proof_calls, [(fence, 15, True)])
            self.assertEqual(self.row(self.t), (self.a, 1, None, None, 0))
            self.assertEqual(history(self.db, self.t)[-1].kind, "OWNER_RECONCILED")
            self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))
            self.assertEqual([e.kind for e in history(self.other, self.t)], ["CREATED"])
        reopened = self.connection()
        events = history(reopened, self.t)
        self.assertEqual([e.seq for e in events], [1, 2])
        self.assertEqual([e.kind for e in events], ["CREATED", "OWNER_RECONCILED"])
        self.assertEqual(events[-1].payload, self.payload(fence, 15))
        self.assertEqual(events[-1].at_ms, 15)
        self.assertEqual(self.row(self.t, reopened), (self.a, 1, None, None, 0))
        with transaction(reopened):
            second = claim(reopened, self.t, self.a, "chat", "work", 16, 5)
            with self.assertRaises(ConflictError):
                assert_fence(reopened, fence, 16)
            assert_fence(reopened, second, 16)
        self.assertEqual(second.generation, 2)

    def test_rolled_back_reconciliation_leaves_no_proof_or_release(self):
        fence = self.acquire()
        with self.assertRaisesRegex(RuntimeError, "caller aborted"):
            with transaction(self.db):
                self.recover(fence)
                raise RuntimeError("caller aborted")
        reopened = self.connection()
        self.assertEqual([e.kind for e in history(reopened, self.t)], ["CREATED"])
        self.assertEqual(self.row(self.t, reopened), (self.a, 1, "chat", "work", 15))
        with transaction(reopened):
            with self.assertRaises(ConflictError):
                release(reopened, fence, 17)
            with self.assertRaises(ConflictError):
                claim(reopened, self.u, self.b, "chat", "new", 17, 5)

    def test_reconciliation_requires_current_owner_generation_and_deadline(self):
        fence = self.acquire()
        checks = []

        def confirm(checked, expiry):
            checks.append((checked, expiry))
            return self.confirm_for_test(checked, expiry)

        with transaction(self.db):
            renew(self.db, fence, 14, 6)
            for wrong in (Fence(self.t, self.b, 1), Fence(self.t, self.a, 2)):
                with self.subTest(wrong=wrong), self.assertRaises(ConflictError):
                    self.recover(wrong, now=20, deadline=20, verify=confirm)
            with self.assertRaises(ConflictError):
                self.recover(fence, now=20, deadline=15, verify=confirm)
            with self.assertRaises(ConflictError):
                self.recover(fence, now=19, deadline=20, verify=confirm)
            self.assertEqual(checks, [])
            self.recover(fence, now=20, deadline=20, verify=confirm)
            self.assertEqual(checks, [(fence, 20)])
            second = claim(self.db, self.t, self.a, "chat", "work", 20, 6)
            with self.assertRaises(ConflictError):
                self.recover(fence, now=26, deadline=26, verify=confirm)
            self.assertEqual(checks, [(fence, 20)])
            self.assertEqual(second.generation, 2)
        self.assertEqual(self.row(self.t), (self.a, 2, "chat", "work", 26))
        self.assertEqual(len(history(self.db, self.t)), 2)

    def test_reconciled_release_rolls_back_on_actual_journal_insert_failure(self):
        fence = self.acquire()
        calls = []

        def confirm(checked, deadline):
            calls.append((checked, deadline))
            return self.confirm_for_test(checked, deadline)

        with transaction(self.db):
            self.db.execute("""
                CREATE TEMP TRIGGER controlled_reconciliation_insert_failure
                BEFORE INSERT ON main.events
                WHEN NEW.kind = 'OWNER_RECONCILED'
                BEGIN SELECT RAISE(ABORT, 'controlled event insertion failure'); END
            """)
            # Default journal is the real A014.append_event, not a substitute.
            with self.assertRaises((sqlite3.IntegrityError, ContractError)) as caught:
                self.recover(fence, verify=confirm)
            exc = caught.exception
            while not isinstance(exc, sqlite3.IntegrityError):
                exc = exc.__cause__ or exc.__context__
                if exc is None:
                    self.fail("the real SQLite event insertion error was not preserved")
            self.assertIn("controlled event insertion failure", str(exc))
            self.assertEqual(len(history(self.db, self.t)), 1)
            self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
            self.db.execute("DROP TRIGGER controlled_reconciliation_insert_failure")
        self.assertEqual(calls, [(fence, 15)])
        self.assertEqual(len(history(self.other, self.t)), 1)
        self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))

    def test_event_and_release_failures_leave_no_partial_proof(self):
        fence = self.acquire()

        def journal_after_insert(*args):
            append_event(*args)
            raise RuntimeError("journal failed after insertion")

        with transaction(self.db):
            with self.assertRaisesRegex(RuntimeError, "journal failed"):
                self.recover(fence, journal=journal_after_insert)
            self.assertEqual(len(history(self.db, self.t)), 1)
            self.db.execute("""
                CREATE TEMP TRIGGER controlled_release_failure
                BEFORE UPDATE OF expires_ms ON main.owners
                WHEN NEW.expires_ms = 0
                BEGIN SELECT RAISE(ABORT, 'controlled clear failure'); END
            """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "controlled clear failure"):
                self.recover(fence)
            self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
            self.assertEqual(len(history(self.db, self.t)), 1)
            self.db.execute("DROP TRIGGER controlled_release_failure")
        self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))
        self.assertEqual(len(history(self.other, self.t)), 1)

    def _raw_reconciliation_snapshot(self, db):
        # Read the original SQLite storage class and bytes. A damaged TEXT
        # fixture must not be decoded by Python's SQLite driver here.
        queries = (
            "SELECT * FROM tasks ORDER BY task_id",
            "SELECT * FROM owners ORDER BY task_id",
            "SELECT task_id, seq, kind, at_ms, typeof(payload_json), "
            "CAST(payload_json AS BLOB) FROM events ORDER BY task_id, seq",
        )
        return tuple(tuple(tuple(row) for row in db.execute(sql)) for sql in queries)

    def _assert_stored_checkpoint_damage_blocks_reconciliation(self, damaged, marker):
        fence = self.acquire()
        self.assertEqual(self.db.execute("PRAGMA encoding").fetchone()[0], "UTF-8")
        with transaction(self.db):
            checkpoint = append_event(
                self.db, self.t, "CHECKPOINT", {"phase": {"label": "готово"}}, 11
            )
            corrupt = self.db.execute(
                "UPDATE events SET payload_json=CAST(? AS TEXT) "
                "WHERE task_id=? AND seq=?",
                (damaged, self.t, checkpoint.seq),
            )
            self.assertEqual(corrupt.rowcount, 1)
        before = self._raw_reconciliation_snapshot(self.other)
        self.assertIn(
            (self.t, checkpoint.seq, "CHECKPOINT", 11, "text", damaged), before[2]
        )
        self.assertFalse(any(e[2] == "OWNER_RECONCILED" for e in before[2]))
        checks = []

        def confirm(checked, expiry):
            checks.append((checked, expiry))
            return self.confirm_for_test(checked, expiry)

        with self.assertRaises(ContractError) as rejected:
            with transaction(self.db):
                # recover passes the genuine A014.append_event by default.
                self.recover(fence, now=15, verify=confirm)
        self.assertEqual(checks, [(fence, 15)])
        self.assertFalse(self.db.in_transaction)
        self.assertNotIn(marker, str(rejected.exception))
        self.assertNotIn(marker, "".join(traceback.format_exception(rejected.exception)))
        reopened = self.connection()
        for db in (self.other, reopened):
            self.assertEqual(self._raw_reconciliation_snapshot(db), before)
            self.assertEqual(self.row(self.t, db), (self.a, 1, "chat", "work", 15))
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM events WHERE kind='OWNER_RECONCILED'"
                ).fetchone()[0],
                0,
            )

    def test_corrupt_checkpoint_metadata_prevents_reconciled_release(self):
        self._assert_stored_checkpoint_damage_blocks_reconciliation(
            b'{"phase":{"prompt_text":"A017-fixture-forbidden"}}',
            "A017-fixture-forbidden",
        )

    def test_unreadable_checkpoint_text_prevents_reconciled_release(self):
        self._assert_stored_checkpoint_damage_blocks_reconciliation(
            b'{"phase":{"label":"A017-fixture-invalid-utf8-\xff"}}',
            "A017-fixture-invalid-utf8",
        )

    def _assert_count_changes(self, enabled):
        actual = self.db.execute("PRAGMA count_changes").fetchone()
        self.assertIsNotNone(actual, "SQLite does not support PRAGMA count_changes")
        self.assertEqual(actual[0], int(enabled))

    def _set_count_changes(self, enabled):
        self.db.execute("PRAGMA count_changes=ON" if enabled else "PRAGMA count_changes=OFF")
        self._assert_count_changes(enabled)

    def _assert_ownership_lifecycle_under_count_changes(self, enabled):
        self._set_count_changes(enabled)
        proof_calls = []

        def confirm(checked, expiry):
            proof_calls.append((checked, expiry))
            return self.confirm_for_test(checked, expiry)

        with transaction(self.db):
            first = claim(self.db, self.t, self.a, "chat", "work", 10, 5)
            self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 15))
            with self.assertRaises(ConflictError):
                claim(self.db, self.t, self.b, "new-chat", "new-work", 11, 5)
            renew(self.db, first, 12, 8)
            self.assertEqual(self.row(self.t), (self.a, 1, "chat", "work", 20))
            release(self.db, first, 19)
            self.assertEqual(self.row(self.t), (self.a, 1, None, None, 0))

            second = claim(self.db, self.t, self.a, "chat", "work", 19, 3)
            self.assertEqual(second.generation, first.generation + 1)
            with self.assertRaises(ConflictError):
                assert_fence(self.db, first, 19)
            assert_fence(self.db, second, 21)
            with self.assertRaises(ConflictError):
                renew(self.db, second, 22, 100)
            with self.assertRaises(ConflictError):
                release(self.db, second, 22)
            self.assertEqual(self.row(self.t), (self.a, 2, "chat", "work", 22))
            release_reconciled(
                self.db, second, 22, observed_expiry_ms=22,
                verify_stopped=confirm, append_event=append_event,
            )
            self.assertEqual(proof_calls, [(second, 22)])
            self.assertEqual(self.row(self.t), (self.a, 2, None, None, 0))
            self.assertIsNone(self.row(self.t, self.other))
            self.assertEqual([e.kind for e in history(self.other, self.t)], ["CREATED"])

        for db in (self.other, self.connection()):
            self.assertEqual(self.row(self.t, db), (self.a, 2, None, None, 0))
            events = history(db, self.t)
            self.assertEqual([(e.seq, e.kind) for e in events],
                             [(1, "CREATED"), (2, "OWNER_RECONCILED")])
            self.assertEqual(events[1].at_ms, 22)
            self.assertEqual(events[1].payload, self.payload(second, 22))
        with transaction(self.db):
            third = claim(self.db, self.t, self.b, "chat", "work", 23, 5)
            self.assertEqual(third.generation, 3)
            with self.assertRaises(ConflictError):
                assert_fence(self.db, second, 23)
            assert_fence(self.db, third, 23)
        self.assertEqual(self.row(self.t, self.other), (self.b, 3, "chat", "work", 28))
        self._assert_count_changes(enabled)

    def test_count_changes_on_preserves_ownership_lifecycle(self):
        self._assert_ownership_lifecycle_under_count_changes(True)

    def test_count_changes_off_preserves_ownership_lifecycle(self):
        self._assert_ownership_lifecycle_under_count_changes(False)

    def _assert_zero_row_reconciliation_rolls_back(self, enabled):
        self._set_count_changes(enabled)
        fence = self.acquire()
        before = self._raw_reconciliation_snapshot(self.other)

        with transaction(self.db):
            self.db.execute("""
                CREATE TEMP TRIGGER ignored_reconciliation_event
                BEFORE INSERT ON main.events
                WHEN NEW.kind = 'OWNER_RECONCILED'
                BEGIN SELECT RAISE(IGNORE); END
            """)
            with self.assertRaises(ContractError):
                self.recover(fence, now=15)
            self.assertEqual(self._raw_reconciliation_snapshot(self.db), before)
            self.db.execute("DROP TRIGGER ignored_reconciliation_event")

            self.db.execute("""
                CREATE TEMP TRIGGER ignored_reconciliation_clear
                BEFORE UPDATE OF expires_ms ON main.owners
                WHEN NEW.expires_ms = 0
                BEGIN SELECT RAISE(IGNORE); END
            """)
            with self.assertRaisesRegex(ConflictError, "owner changed before release"):
                self.recover(fence, now=15)
            # Even with a real A014 insert before clear, neither half is
            # committed if a test caller catches the zero-row clear failure.
            self.assertEqual(self._raw_reconciliation_snapshot(self.db), before)
            self.db.execute("DROP TRIGGER ignored_reconciliation_clear")

        for db in (self.other, self.connection()):
            self.assertEqual(self._raw_reconciliation_snapshot(db), before)
            self.assertEqual(self.row(self.t, db), (self.a, 1, "chat", "work", 15))
            self.assertEqual([e.kind for e in history(db, self.t)], ["CREATED"])
        self._assert_count_changes(enabled)

    def test_count_changes_on_rejects_zero_row_reconciliation(self):
        self._assert_zero_row_reconciliation_rolls_back(True)

    def test_count_changes_off_rejects_zero_row_reconciliation(self):
        self._assert_zero_row_reconciliation_rolls_back(False)

    def test_invalid_inputs_fail_without_reserving_any_resource(self):
        self.db.execute("BEGIN IMMEDIATE")
        for now, ttl in [
            (False, 1), (-1, 1), (1.0, 5), (1, True), (1, 2.5), (1, 0),
            (0, -1), (2**63 - 1, 1), (0, 2**63),
        ]:
            with self.subTest(now=now, ttl=ttl), self.assertRaises(ContractError):
                claim(self.db, self.t, self.a, "chat", "work", now, ttl)
        for index in range(4):
            for bad in (None, "", 42, False, "\ud800"):
                args = [self.t, self.a, "chat", "work"]
                args[index] = bad
                with self.subTest(index=index, bad=bad), self.assertRaises(ContractError):
                    claim(self.db, *args, 10, 5)
        with self.assertRaises(ContractError):
            claim(self.db, new_id(), self.a, "chat", "work", 10, 5)
        self.assertIsNone(self.row(self.t))
        fence = claim(self.db, self.t, self.a, "chat", "work", 0, 1)
        with self.assertRaises(ContractError):
            assert_fence(self.db, fence, False)
        with self.assertRaises(ContractError):
            renew(self.db, fence, 0, True)
        with self.assertRaises(ContractError):
            release(self.db, fence, -1)
        with self.assertRaises(ContractError):
            self.recover(fence, now=1, deadline=True)
        assert_fence(self.db, fence, 0)
        self.db.rollback()
        self.assertIsNone(self.row(self.t))

    def test_generation_exhaustion_cannot_wrap_or_promote_to_real(self):
        first = self.acquire()
        self.db.execute("BEGIN IMMEDIATE")
        release(self.db, first, 11)
        self.db.execute("UPDATE owners SET generation=? WHERE task_id=?",
                        (2**63 - 1, self.t))
        with self.assertRaises(ConflictError):
            claim(self.db, self.t, self.b, "chat", "work", 12, 5)
        self.assertEqual(self.row(self.t), (self.a, 2**63 - 1, None, None, 0))
        self.db.rollback()

    def test_f1_claim_still_requires_exact_builtin_strings(self):
        # Only Fence construction detaches a string subclass. Claim's raw
        # identifiers and resource keys must still be exact built-in strings.
        values = [self.t, self.a, "chat", "work"]
        with transaction(self.db):
            for i, value in enumerate(values):
                args = values.copy()
                args[i] = _PlainId(value)
                with self.subTest(field=i), self.assertRaises(ContractError):
                    claim(self.db, *args, 10, 5)
                self.assertIsNone(self.row(self.t))
            self.assertEqual(claim(self.db, *values, 10, 5), Fence(self.t, self.a, 1))
        self.assertEqual(self.row(self.t, self.other), (self.a, 1, "chat", "work", 15))


class _PlainId(str):
    """Ordinary inherited string representation."""


class _DisplayId(str):
    def __str__(self):
        # The display string names the neighbour, not the underlying ID.
        return str.swapcase(self)


class FenceConsumerTests(unittest.TestCase):
    TASK = " Task e\u0301 "
    OWNER = " Owner 界 "

    def _seed(self, db):
        with transaction(db):
            create_schema(db)
        # Both tasks exist at v0 with equally live leases. Reusing the same
        # owner and deadline makes generation the only difference on re-claim.
        for task, owner, chat, work in (
            (self.TASK, self.OWNER, "chat", "work"),
            (self.TASK.swapcase(), self.OWNER.swapcase(), "chat2", "work2"),
        ):
            create_task(db, task, "demo", {}, 0)
            with transaction(db):
                old = claim(db, task, owner, chat, work, 10, 10)
                release(db, old, 11)
                current = claim(db, task, owner, chat, work, 12, 8)
            self.assertEqual(old, Fence(task, owner, 1))
            self.assertEqual(current, Fence(task, owner, 2))
            self.assertEqual(
                tuple(db.execute("SELECT * FROM owners WHERE task_id=?", (task,)).fetchone()),
                (task, owner, 2, chat, work, 20),
            )

    @staticmethod
    def _typed(row):
        return tuple((type(value), value) for value in row)

    def _snapshot(self, db):
        tables = (
            "tasks", "stages", "attempts", "events", "budgets",
            "requests", "owners", "artifacts", "decisions",
        )
        return {
            table: [self._typed(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in tables
        }

    def _exercise(self, path, consumer, fence, now, allowed):
        with closing(connect(path)) as db, closing(connect(path)) as observer:
            self._seed(db)
            expected = self._snapshot(observer)
            args = (db, fence, now) if consumer is assert_fence else (
                db, fence, 0, State.ANALYZING, {}, now
            )
            if not allowed:
                # A representation error is not evidence of a lease conflict.
                with self.assertRaises(ConflictError):
                    consumer(*args)
            elif consumer is assert_fence:
                self.assertIsNone(consumer(*args))
            else:
                self.assertEqual(consumer(*args), 1)
                expected["tasks"][0] = self._typed(
                    (self.TASK, "demo", "ANALYZING", 1, 0, now, "{}")
                )
                expected["events"].append(self._typed((
                    self.TASK, 2, "STATE_CHANGED", now,
                    '{"from":"CREATED","to":"ANALYZING","version":1}',
                )))
            self.assertFalse(db.in_transaction)
            self.assertEqual(self._snapshot(observer), expected)
        with closing(connect(path)) as reopened:
            self.assertEqual(self._snapshot(reopened), expected)

    def _compare(self, *, task=TASK, owner=OWNER, generation=2, now=19, allowed=False):
        for task_type, owner_type in (
            (str, str), (_PlainId, str), (str, _PlainId), (_PlainId, _PlainId),
            (_DisplayId, str), (str, _DisplayId), (_DisplayId, _DisplayId),
        ):
            for consumer in (assert_fence, transition):
                with self.subTest(task=task_type, owner=owner_type, consumer=consumer.__name__):
                    # Never let a successful transition change the version,
                    # journal or lease observed by a different consumer.
                    with tempfile.TemporaryDirectory() as tmp:
                        fence = Fence(task_type(task), owner_type(owner), generation)
                        self._exercise(Path(tmp) / "f1.db", consumer, fence, now, allowed)
                        self.assertIs(type(fence.task_id), str)
                        self.assertIs(type(fence.owner_id), str)
                        self.assertEqual(fence, Fence(task, owner, generation))

    def test_f1_current_generation_accepts_equivalent_fence(self):
        self._compare(allowed=True)

    def test_f1_rejects_foreign_task(self):
        self._compare(task=self.TASK.swapcase())

    def test_f1_rejects_foreign_owner(self):
        self._compare(owner=self.OWNER.swapcase())

    def test_f1_rejects_previous_generation(self):
        self._compare(generation=1)

    def test_f1_rejects_exact_deadline(self):
        self._compare(now=20)


if __name__ == "__main__":
    unittest.main()
