"""A016 contract tests against A012's real schema, never an external sender."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from autopilot.contracts import ConflictError, ContractError, digest, new_id
from autopilot.db_schema import connect, create_schema
from autopilot.action_reservations import acknowledge, lookup, reserve


class _DigestText(str):
    """The underlying characters are the only supported value of this type."""

    def __str__(self):
        raise AssertionError("caller-defined formatting must not run")

    def __eq__(self, other):
        raise AssertionError("caller-defined equality must not run")

    def __ne__(self, other):
        raise AssertionError("caller-defined inequality must not run")

    def __conform__(self, protocol):
        raise AssertionError("caller-defined SQL adaptation must not run")


class _IdentifierText(str):
    """Fixture with different built-in and alternate identifier text."""

    def __new__(cls, actual, alternate):
        value = super().__new__(cls, actual)
        value.alternate = alternate
        value.adaptations = 0
        return value

    def __bool__(self):
        raise AssertionError("caller-defined truth testing must not run")

    def __str__(self):
        raise AssertionError("caller-defined formatting must not run")

    def __eq__(self, other):
        raise AssertionError("caller-defined equality must not run")

    def __ne__(self, other):
        raise AssertionError("caller-defined inequality must not run")

    def encode(self, *args, **kwargs):
        raise AssertionError("caller-defined encoding must not run")

    def __conform__(self, protocol):
        self.adaptations += 1
        return self.alternate


class RequestTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.sqlite3"
        self.db = self.connection()
        self.task = new_id()
        self.stage = new_id()
        self.attempt = new_id()
        self.inputs = digest({"version": 1})
        self.result = digest({"accepted": True})
        self.other = digest({"version": 2})
        self.db.execute("BEGIN IMMEDIATE")
        create_schema(self.db)
        self.db.execute(
            "INSERT INTO tasks "
            "(task_id, project, state, version, created_ms, updated_ms, config_json) "
            "VALUES (?, 'unit', 'RUNNING', 0, 0, 0, '{}')",
            (self.task,),
        )
        self.db.execute(
            "INSERT INTO stages (task_id, stage_id, spec_json) VALUES (?, ?, '{}')",
            (self.task, self.stage),
        )
        self.open_attempt(self.attempt, 1)
        self.db.commit()

    def connection(self):
        db = connect(self.path)
        self.addCleanup(db.close)
        return db

    def open_attempt(self, attempt_id, number):
        self.db.execute(
            "INSERT INTO attempts "
            "(attempt_id, task_id, stage_id, number, status, binding_json, started_ms) "
            "VALUES (?, ?, ?, ?, 'OPEN', '{}', 0)",
            (attempt_id, self.task, self.stage, number),
        )

    def reopen(self):
        self.db.close()
        self.db = self.connection()

    def first(self):
        self.db.execute("BEGIN IMMEDIATE")
        key, created = reserve(self.db, self.attempt, "send", self.inputs, 10)
        self.assertIs(created, True)
        self.assertEqual(UUID(hex=key).hex, key)
        self.assertEqual(UUID(hex=key).version, 4)
        self.db.commit()
        return key

    def test_requires_caller_transaction_even_for_replays(self):
        with self.assertRaises(ContractError):
            reserve(self.db, self.attempt, "send", self.inputs, 10)
        self.assertFalse(self.db.in_transaction)
        key = self.first()
        with self.assertRaises(ContractError):
            reserve(self.db, self.attempt, "send", self.inputs, 11)
        with self.assertRaises(ContractError):
            acknowledge(self.db, key, self.inputs, self.result, 12)
        self.assertEqual(lookup(self.db, key)["status"], "INTENT")

    def test_only_caller_can_publish_or_roll_back_intent(self):
        observer = self.connection()
        self.db.execute("BEGIN IMMEDIATE")
        key, first = reserve(self.db, self.attempt, "send", self.inputs, 10)
        self.assertIs(first, True)
        self.assertTrue(self.db.in_transaction)
        self.assertIsNone(lookup(observer, key))
        self.assertEqual(
            reserve(self.db, self.attempt, "send", self.inputs, 11), (key, False)
        )
        self.db.rollback()
        self.assertIsNone(lookup(self.db, key))
        committed = self.first()
        self.assertEqual(lookup(observer, committed)["status"], "INTENT")

    def test_reopened_intent_is_not_permission_to_resend(self):
        key = self.first()
        self.reopen()  # No durable receipt: interrupted before or after send.
        self.db.execute("BEGIN IMMEDIATE")
        same, created = reserve(self.db, self.attempt, "send", self.inputs, 90)
        self.assertEqual(same, key)
        self.assertIs(created, False)
        self.assertEqual(
            lookup(self.db, key),
            dict(request_id=key, attempt_id=self.attempt, action="send",
                 input_digest=self.inputs, status="INTENT", result_digest=None,
                 created_ms=10, updated_ms=10),
        )
        with self.assertRaises(ConflictError):
            reserve(self.db, self.attempt, "send", self.other, 91)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)

    def test_uncommitted_receipt_is_lost_not_retried(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        acknowledge(self.db, key, self.inputs, self.result, 20)
        self.assertEqual(lookup(self.db, key)["status"], "ACKNOWLEDGED")
        self.reopen()  # Closing without commit rolls the receipt back.
        self.assertIsNone(lookup(self.db, key)["result_digest"])
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual(
            reserve(self.db, self.attempt, "send", self.inputs, 21), (key, False)
        )
        self.assertEqual(lookup(self.db, key)["status"], "INTENT")

    def test_first_reservation_cannot_predate_attempt(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute(
            "UPDATE attempts SET started_ms = 10 WHERE attempt_id = ?",
            (self.attempt,),
        )
        changes = self.db.total_changes
        with self.assertRaises(ConflictError):
            reserve(self.db, self.attempt, "send", self.inputs, 9)
        self.assertEqual(self.db.total_changes, changes)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)

        key, first = reserve(self.db, self.attempt, "send", self.inputs, 10)
        self.assertIs(first, True)
        before = lookup(self.db, key)
        self.assertEqual((before["created_ms"], before["updated_ms"]), (10, 10))
        self.assertEqual(
            reserve(self.db, self.attempt, "send", self.inputs, 9), (key, False)
        )
        self.db.commit()
        self.reopen()
        self.assertEqual(lookup(self.db, key), before)

    def test_first_receipt_cannot_predate_intent(self):
        key = self.first()
        before = lookup(self.db, key)
        self.assertEqual(
            (before["status"], before["result_digest"], before["updated_ms"]),
            ("INTENT", None, 10),
        )
        self.db.execute("BEGIN IMMEDIATE")
        changes = self.db.total_changes
        with self.assertRaises(ConflictError):
            acknowledge(self.db, key, self.inputs, self.result, 9)
        self.assertEqual(self.db.total_changes, changes)
        self.assertEqual(lookup(self.db, key), before)
        self.db.commit()
        self.reopen()
        self.assertEqual(lookup(self.db, key), before)

        self.db.execute("BEGIN IMMEDIATE")
        acknowledge(self.db, key, self.inputs, self.result, 10)
        self.db.commit()
        self.reopen()
        self.assertEqual(
            lookup(self.db, key),
            {**before, "status": "ACKNOWLEDGED", "result_digest": self.result},
        )

    def test_immutable_receipt_survives_reopen(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        acknowledge(self.db, key, self.inputs, self.result, 20)
        self.db.commit()
        self.reopen()
        before = lookup(self.db, key)
        self.assertEqual(before["status"], "ACKNOWLEDGED")
        self.assertEqual(before["result_digest"], self.result)
        self.assertEqual((before["created_ms"], before["updated_ms"]), (10, 20))
        self.db.execute("BEGIN IMMEDIATE")
        changes = self.db.total_changes
        acknowledge(self.db, key, self.inputs, self.result, 30)
        acknowledge(self.db, key, self.inputs, self.result, 9)
        self.assertEqual(
            reserve(self.db, self.attempt, "send", self.inputs, 31), (key, False)
        )
        with self.assertRaises(ConflictError):
            reserve(self.db, self.attempt, "send", self.other, 32)
        for supplied, receipt in [(self.other, self.result), (self.inputs, self.other)]:
            with self.assertRaises(ConflictError):
                acknowledge(self.db, key, supplied, receipt, 33)
        self.assertEqual(self.db.total_changes, changes)
        self.db.commit()
        self.assertEqual(lookup(self.db, key), before)

    def test_unknown_or_mismatched_receipt_cannot_ack(self):
        key = self.first()
        bogus = new_id()
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ConflictError):
            acknowledge(self.db, bogus, self.inputs, self.result, 20)
        with self.assertRaises(ConflictError):
            acknowledge(self.db, key, self.other, self.result, 21)
        self.assertIsNone(lookup(self.db, bogus))
        self.assertEqual(lookup(self.db, key)["status"], "INTENT")
        self.assertIsNone(lookup(self.db, key)["result_digest"])

    def test_scope_is_exact_action_and_attempt(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        ids = {key}
        for action in ("Send", "send ", "send'?", "отправить"):
            other, first = reserve(self.db, self.attempt, action, self.inputs, 20)
            self.assertIs(first, True)
            self.assertNotIn(other, ids)
            self.assertEqual(lookup(self.db, other)["action"], action)
            ids.add(other)
        self.db.execute(
            "UPDATE attempts SET status='FAILED', ended_ms=21 WHERE attempt_id=?",
            (self.attempt,),
        )
        for attempt in (self.attempt, new_id()):
            with self.assertRaises(ConflictError):
                reserve(self.db, attempt, "another", self.inputs, 22)
        self.assertEqual(
            reserve(self.db, self.attempt, "send", self.inputs, 23), (key, False)
        )
        acknowledge(self.db, key, self.inputs, self.result, 24)
        second = new_id()
        self.open_attempt(second, 2)
        next_key, first = reserve(self.db, second, "send", self.inputs, 25)
        self.assertIs(first, True)
        self.assertNotIn(next_key, ids)
        self.assertEqual(lookup(self.db, next_key)["status"], "INTENT")
        self.assertEqual(lookup(self.db, key)["status"], "ACKNOWLEDGED")

    def test_reserve_validates_and_compares_exact_digest_text(self):
        self.db.execute("BEGIN IMMEDIATE")
        key, first = reserve(self.db, self.attempt, "send", _DigestText(self.inputs), 10)
        self.assertIs(first, True)
        before = lookup(self.db, key)
        self.assertEqual(before["input_digest"], self.inputs)
        self.assertEqual(before["status"], "INTENT")
        changes = self.db.total_changes
        self.assertEqual(
            reserve(self.db, self.attempt, "send", _DigestText(self.inputs), 11),
            (key, False),
        )
        with self.assertRaises(ConflictError):
            reserve(self.db, self.attempt, "send", _DigestText(self.other), 12)
        with self.assertRaises(ContractError):
            reserve(self.db, self.attempt, "other", _DigestText("g" * 64), 13)
        self.assertEqual(self.db.total_changes, changes)
        self.db.commit()
        self.reopen()
        self.assertEqual(lookup(self.db, key), before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)

    def test_ack_validates_and_compares_exact_digest_text(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        pending = lookup(self.db, key)
        with self.assertRaises(ConflictError):
            acknowledge(self.db, key, _DigestText(self.other), _DigestText(self.result), 19)
        self.assertEqual(lookup(self.db, key), pending)
        acknowledge(self.db, key, _DigestText(self.inputs), _DigestText(self.result), 20)
        saved = lookup(self.db, key)
        self.assertEqual(
            saved,
            {**pending, "status": "ACKNOWLEDGED", "result_digest": self.result,
             "updated_ms": 20},
        )
        changes = self.db.total_changes
        acknowledge(self.db, key, _DigestText(self.inputs), _DigestText(self.result), 9)
        for supplied, receipt in [(self.other, self.result), (self.inputs, self.other)]:
            with self.assertRaises(ConflictError):
                acknowledge(self.db, key, _DigestText(supplied), _DigestText(receipt), 21)
        self.assertEqual(self.db.total_changes, changes)
        self.db.commit()
        self.reopen()
        self.assertEqual(lookup(self.db, key), saved)

    def _journal_attempt(self):
        from autopilot.task_journal import create_task, transaction

        task, stage, attempt = new_id(), new_id(), new_id()
        create_task(self.db, task, "journal-test", {}, 0)
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO stages (task_id, stage_id, spec_json) VALUES (?, ?, '{}')",
                (task, stage),
            )
            self.db.execute(
                "INSERT INTO attempts "
                "(attempt_id, task_id, stage_id, number, status, binding_json, started_ms) "
                "VALUES (?, ?, ?, 1, 'OPEN', '{}', 0)",
                (attempt, task, stage),
            )
        return task, attempt

    def test_rollback_keeps_request_and_journal_in_sync(self):
        # The production helpers are needed only for these integration controls.
        from autopilot.task_journal import append_event, history, transaction

        class AbortTransaction(Exception):
            pass

        task, attempt = self._journal_attempt()

        observer = self.connection()
        initial_history = history(observer, task)
        self.assertEqual([event.kind for event in initial_history], ["CREATED"])
        with self.assertRaises(AbortTransaction):
            with transaction(self.db):
                discarded, first = reserve(self.db, attempt, "send", self.inputs, 10)
                self.assertIs(first, True)
                append_event(self.db, task, "TEST_REQUEST_INTENT", {"request_id": discarded}, 10)
                self.assertEqual(lookup(self.db, discarded)["status"], "INTENT")
                self.assertEqual(len(history(self.db, task)), len(initial_history) + 1)
                self.assertIsNone(lookup(observer, discarded))
                self.assertEqual(history(observer, task), initial_history)
                raise AbortTransaction
        self.assertIsNone(lookup(observer, discarded))
        self.assertEqual(history(observer, task), initial_history)

        with transaction(self.db):
            key, first = reserve(self.db, attempt, "send", self.inputs, 10)
            self.assertIs(first, True)
            event = append_event(self.db, task, "TEST_REQUEST_INTENT", {"request_id": key}, 10)
        pending = lookup(observer, key)
        self.assertEqual(pending["status"], "INTENT")
        committed_history = initial_history + [event]
        self.assertEqual(history(observer, task), committed_history)

        with self.assertRaises(AbortTransaction):
            with transaction(self.db):
                acknowledge(self.db, key, self.inputs, self.result, 20)
                append_event(self.db, task, "TEST_REQUEST_ACK", {"request_id": key}, 20)
                self.assertEqual(lookup(self.db, key)["status"], "ACKNOWLEDGED")
                self.assertEqual(len(history(self.db, task)), len(committed_history) + 1)
                self.assertEqual(lookup(observer, key), pending)
                self.assertEqual(history(observer, task), committed_history)
                raise AbortTransaction
        self.reopen()
        self.assertEqual(lookup(self.db, key), pending)
        self.assertEqual(history(self.db, task), committed_history)

    def test_only_consistent_open_attempt_can_commit_new_intent(self):
        from autopilot.task_journal import append_event, history, transaction

        task, attempt = self._journal_attempt()
        observer = self.connection()
        before = history(observer, task)
        self.assertEqual([event.kind for event in before], ["CREATED"])
        cases = (
            ("open but already ended", "OPEN", 5, 8, "integer"),
            ("negative start", "OPEN", -1, None, "integer"),
            ("fractional start", "OPEN", 0.5, None, "real"),
            ("future start", "OPEN", 11, None, "integer"),
            ("closed", "FAILED", 5, 8, "integer"),
        )
        for label, status, started, ended, storage_type in cases:
            with self.subTest(case=label):
                # Prepare representative stored values in this private test DB.
                # Re-enable checks before calling any production API.
                self.db.execute("PRAGMA ignore_check_constraints = ON")
                try:
                    self.db.execute(
                        "UPDATE attempts SET status=?, started_ms=?, ended_ms=? "
                        "WHERE attempt_id=?",
                        (status, started, ended, attempt),
                    )
                finally:
                    self.db.execute("PRAGMA ignore_check_constraints = OFF")
                self.assertEqual(
                    self.db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0
                )
                self.assertEqual(
                    tuple(observer.execute(
                        "SELECT status, started_ms, ended_ms, typeof(started_ms) "
                        "FROM attempts WHERE attempt_id=?", (attempt,)
                    ).fetchone()),
                    (status, started, ended, storage_type),
                )

                with transaction(self.db):
                    changes = self.db.total_changes
                    with self.assertRaises(ConflictError):
                        reserve(self.db, attempt, "send", self.inputs, 10)
                    self.assertEqual(self.db.total_changes, changes)
                self.assertEqual(observer.execute(
                    "SELECT COUNT(*) FROM requests WHERE attempt_id=?", (attempt,)
                ).fetchone()[0], 0)
                self.assertEqual(history(observer, task), before)

        with transaction(self.db):
            self.db.execute(
                "UPDATE attempts SET status='OPEN', started_ms=10, ended_ms=NULL "
                "WHERE attempt_id=?", (attempt,)
            )
            key, first = reserve(self.db, attempt, "send", self.inputs, 10)
            self.assertIs(first, True)
            event = append_event(self.db, task, "TEST_REQUEST_INTENT", {"request_id": key}, 10)
            pending = lookup(self.db, key)
            self.assertEqual((pending["status"], pending["created_ms"]), ("INTENT", 10))
            self.assertIsNone(lookup(observer, key))
            self.assertEqual(history(observer, task), before)
        self.assertEqual(lookup(observer, key), pending)
        self.assertEqual(history(observer, task), before + [event])

        self.reopen()
        with transaction(self.db):
            self.assertEqual(reserve(self.db, attempt, "send", self.inputs, 11), (key, False))
            self.db.execute(
                "UPDATE attempts SET status='FAILED', ended_ms=11 WHERE attempt_id=?",
                (attempt,),
            )
            changes = self.db.total_changes
            self.assertEqual(reserve(self.db, attempt, "send", self.inputs, 12), (key, False))
            with self.assertRaises(ConflictError):
                reserve(self.db, attempt, "send", self.other, 12)
            with self.assertRaises(ConflictError):
                reserve(self.db, attempt, "other", self.inputs, 12)
            self.assertEqual(self.db.total_changes, changes)
        self.assertEqual(lookup(observer, key), pending)
        self.assertEqual(observer.execute(
            "SELECT COUNT(*) FROM requests WHERE attempt_id=?", (attempt,)
        ).fetchone()[0], 1)
        self.assertEqual(history(observer, task), before + [event])

    def test_first_receipt_rejects_invalid_stored_intent_time(self):
        cases = (
            ("negative", -1, "integer"),
            ("fractional", 0.5, "real"),
            ("future", 21, "integer"),
            ("nonnumeric", "not-a-time", "text"),
        )
        keys = {}
        self.db.execute("BEGIN IMMEDIATE")
        for label, _, _ in cases:
            key, first = reserve(self.db, self.attempt, label, self.inputs, 10)
            self.assertIs(first, True)
            keys[label] = key
        self.db.commit()
        observer = self.connection()

        for label, created_ms, kind in cases:
            with self.subTest(case=label):
                key = keys[label]
                # Introduce one invalid value in this private, disposable DB.
                self.db.execute("PRAGMA ignore_check_constraints = ON")
                try:
                    self.db.execute(
                        "UPDATE requests SET created_ms = ? WHERE request_id = ?",
                        (created_ms, key),
                    )
                finally:
                    self.db.execute("PRAGMA ignore_check_constraints = OFF")
                self.assertEqual(self.db.execute(
                    "SELECT typeof(created_ms) FROM requests WHERE request_id = ?", (key,)
                ).fetchone()[0], kind)

                before = lookup(observer, key)
                self.assertEqual(before["created_ms"], created_ms)
                self.assertEqual(
                    (before["status"], before["result_digest"], before["updated_ms"]),
                    ("INTENT", None, 10),
                )
                self.db.execute("BEGIN IMMEDIATE")
                changes = self.db.total_changes
                with self.assertRaises(ConflictError):
                    acknowledge(self.db, key, self.inputs, self.result, 20)
                self.assertEqual(self.db.total_changes, changes)
                self.assertEqual(lookup(self.db, key), before)
                self.db.commit()
                self.reopen()
                self.assertEqual(lookup(self.db, key), before)

    def test_zero_and_equal_receipt_times_and_read_only_replay(self):
        saved = {}
        self.db.execute("BEGIN IMMEDIATE")
        for created_ms in (0, 10):
            key, first = reserve(
                self.db, self.attempt, f"at-{created_ms}", self.inputs, created_ms
            )
            self.assertIs(first, True)
            acknowledge(self.db, key, self.inputs, self.result, created_ms)
            record = lookup(self.db, key)
            self.assertEqual(
                (record["created_ms"], record["updated_ms"], record["status"]),
                (created_ms, created_ms, "ACKNOWLEDGED"),
            )
            self.assertEqual(record["result_digest"], self.result)
            saved[key] = record
        self.db.execute(
            "UPDATE attempts SET status='FAILED', ended_ms=11 WHERE attempt_id=?",
            (self.attempt,),
        )
        self.db.commit()
        self.reopen()

        self.db.execute("BEGIN IMMEDIATE")
        changes = self.db.total_changes
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            for key, record in saved.items():
                # Earlier than the later receipt, and equal to the one at zero.
                acknowledge(self.db, key, self.inputs, self.result, 0)
                with self.assertRaises(ConflictError):
                    acknowledge(self.db, key, self.inputs, self.other, 12)
                self.assertEqual(lookup(self.db, key), record)
        finally:
            self.db.set_trace_callback(None)
        self.assertFalse(any(sql.lstrip().upper().startswith("UPDATE") for sql in statements))
        self.assertEqual(self.db.total_changes, changes)
        self.db.commit()
        self.reopen()
        for key, record in saved.items():
            self.assertEqual(lookup(self.db, key), record)

    def test_reservation_binds_exact_attempt_and_action_text(self):
        _, alternative_attempt = self._journal_attempt()
        wrapped_attempt = _IdentifierText(self.attempt, alternative_attempt)
        wrapped_action = _IdentifierText("send", "nearby")
        self.db.execute("BEGIN IMMEDIATE")
        attempt_neighbor, first = reserve(self.db, alternative_attempt, "send", self.inputs, 10)
        self.assertIs(first, True)
        action_neighbor, first = reserve(self.db, self.attempt, "nearby", self.inputs, 10)
        self.assertIs(first, True)
        neighbor_rows = {key: lookup(self.db, key) for key in (attempt_neighbor, action_neighbor)}

        key, first = reserve(self.db, wrapped_attempt, wrapped_action, self.inputs, 10)
        self.assertIs(first, True)
        self.assertNotIn(key, neighbor_rows)
        saved = lookup(self.db, key)
        self.assertEqual((saved["attempt_id"], saved["action"]), (self.attempt, "send"))
        self.assertEqual(
            reserve(self.db, wrapped_attempt, "send", self.inputs, 11), (key, False)
        )
        self.assertEqual(
            reserve(self.db, self.attempt, wrapped_action, self.inputs, 11), (key, False)
        )
        with self.assertRaises(ConflictError):
            reserve(self.db, wrapped_attempt, wrapped_action, self.other, 11)

        invalid_attempt = _IdentifierText("", alternative_attempt)
        invalid_action = _IdentifierText("\ud800", "nearby")
        with self.assertRaises(ContractError):
            reserve(self.db, invalid_attempt, "another", self.inputs, 12)
        with self.assertRaises(ContractError):
            reserve(self.db, self.attempt, invalid_action, self.inputs, 12)
        for value in (wrapped_attempt, wrapped_action, invalid_attempt, invalid_action):
            self.assertEqual(value.adaptations, 0)

        self.db.commit()
        self.reopen()
        for request_id, before in {**neighbor_rows, key: saved}.items():
            self.assertEqual(lookup(self.db, request_id), before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 3)

    def test_receipt_and_lookup_bind_exact_request_text_after_close(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        neighbor, first = reserve(self.db, self.attempt, "nearby", self.inputs, 11)
        self.assertIs(first, True)
        self.db.execute(
            "UPDATE attempts SET status='FAILED', ended_ms=12 WHERE attempt_id=?",
            (self.attempt,),
        )

        wrapped_key = _IdentifierText(key, neighbor)
        other_before = lookup(self.db, neighbor)
        target_before = lookup(self.db, key)
        self.assertEqual(lookup(self.db, wrapped_key), target_before)
        acknowledge(self.db, wrapped_key, self.inputs, self.result, 20)
        saved = lookup(self.db, wrapped_key)
        self.assertEqual(
            saved,
            {**target_before, "status": "ACKNOWLEDGED", "result_digest": self.result,
             "updated_ms": 20},
        )
        acknowledge(self.db, wrapped_key, self.inputs, self.result, 9)
        with self.assertRaises(ConflictError):
            acknowledge(self.db, wrapped_key, self.inputs, self.other, 21)
        invalid_key = _IdentifierText("\ud800", neighbor)
        with self.assertRaises(ContractError):
            acknowledge(self.db, invalid_key, self.inputs, self.result, 21)
        with self.assertRaises(ContractError):
            lookup(self.db, invalid_key)
        self.assertEqual((wrapped_key.adaptations, invalid_key.adaptations), (0, 0))

        self.db.commit()
        self.reopen()
        self.assertEqual(lookup(self.db, key), saved)
        self.assertEqual(lookup(self.db, neighbor), other_before)

    def _count_changes_mode(self):
        row = self.db.execute("PRAGMA count_changes").fetchone()
        self.assertIsNotNone(row, "SQLite does not expose PRAGMA count_changes")
        return row[0]

    def test_count_changes_modes_commit_one_request_and_one_receipt_event(self):
        from autopilot.task_journal import append_event, history, transaction

        original_mode = self._count_changes_mode()
        for mode in (0, 1):
            with self.subTest(count_changes=mode):
                task, attempt = self._journal_attempt()
                observer = self.connection()
                initial = history(observer, task)
                self.assertEqual([event.kind for event in initial], ["CREATED"])

                def reserve_and_log():
                    key, first = reserve(self.db, attempt, "send", self.inputs, 10)
                    if first:
                        append_event(self.db, task, "TEST_REQUEST_INTENT", {"request_id": key}, 10)
                    return key, first

                def acknowledge_and_log(key, now_ms, result):
                    before = lookup(self.db, key)
                    acknowledge(self.db, key, self.inputs, result, now_ms)
                    after = lookup(self.db, key)
                    if before["status"] == "INTENT" and after["status"] == "ACKNOWLEDGED":
                        append_event(self.db, task, "TEST_REQUEST_ACK", {"request_id": key}, now_ms)

                self.db.execute(f"PRAGMA count_changes = {mode}")
                try:
                    self.assertEqual(self._count_changes_mode(), mode)
                    with transaction(self.db):
                        key, first = reserve_and_log()
                        self.assertIs(first, True)
                        self.assertEqual(reserve_and_log(), (key, False))
                        self.assertIsNone(lookup(observer, key))
                        self.assertEqual(history(observer, task), initial)
                    pending = lookup(observer, key)
                    self.assertEqual((pending["status"], pending["created_ms"]), ("INTENT", 10))
                    intent_history = history(observer, task)
                    self.assertEqual(len(intent_history), 2)
                    self.assertEqual((intent_history[-1].kind, intent_history[-1].payload),
                                     ("TEST_REQUEST_INTENT", {"request_id": key}))

                    with transaction(self.db):
                        acknowledge_and_log(key, 20, self.result)
                        self.assertEqual(lookup(observer, key), pending)
                        self.assertEqual(history(observer, task), intent_history)
                    receipt = lookup(observer, key)
                    self.assertEqual(
                        receipt,
                        {**pending, "status": "ACKNOWLEDGED", "result_digest": self.result,
                         "updated_ms": 20},
                    )

                    with transaction(self.db):
                        self.assertEqual(reserve_and_log(), (key, False))
                        acknowledge_and_log(key, 9, self.result)
                    with self.assertRaises(ConflictError):
                        with transaction(self.db):
                            acknowledge_and_log(key, 21, self.other)
                    self.assertEqual(self._count_changes_mode(), mode)
                    reopened = self.connection()
                    self.assertEqual(lookup(observer, key), receipt)
                    self.assertEqual(lookup(reopened, key), receipt)
                    self.assertEqual(reopened.execute(
                        "SELECT COUNT(*) FROM requests WHERE attempt_id = ?", (attempt,)
                    ).fetchone()[0], 1)
                    expected = [
                        (1, "CREATED", {}),
                        (2, "TEST_REQUEST_INTENT", {"request_id": key}),
                        (3, "TEST_REQUEST_ACK", {"request_id": key}),
                    ]
                    for connection in (observer, reopened):
                        self.assertEqual(
                            [(event.seq, event.kind, event.payload)
                             for event in history(connection, task)],
                            expected,
                        )
                finally:
                    self.db.execute(f"PRAGMA count_changes = {original_mode}")

    def test_count_changes_modes_do_not_accept_returning_zero_rows(self):
        self.db.execute(
            "CREATE TEMP TRIGGER ignore_test_ack BEFORE UPDATE OF result_digest ON requests "
            "WHEN OLD.action IN ('ignored-0', 'ignored-1') "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
        original_mode = self._count_changes_mode()
        for mode in (0, 1):
            with self.subTest(count_changes=mode):
                self.db.execute(f"PRAGMA count_changes = {mode}")
                try:
                    self.assertEqual(self._count_changes_mode(), mode)
                    self.db.execute("BEGIN IMMEDIATE")
                    with self.assertRaises(ConflictError):
                        reserve(self.db, new_id(), "missing-attempt", self.inputs, 10)
                    key, first = reserve(self.db, self.attempt, f"ignored-{mode}", self.inputs, 10)
                    self.assertIs(first, True)
                    pending = lookup(self.db, key)
                    with self.assertRaises(ConflictError):
                        acknowledge(self.db, key, self.inputs, self.result, 20)
                    self.assertEqual(lookup(self.db, key), pending)
                    self.db.commit()
                    observer = self.connection()
                    self.assertEqual(lookup(observer, key), pending)
                    self.assertEqual(observer.execute(
                        "SELECT COUNT(*) FROM requests WHERE action = 'missing-attempt'"
                    ).fetchone()[0], 0)
                    self.assertEqual(self._count_changes_mode(), mode)
                finally:
                    if self.db.in_transaction:
                        self.db.rollback()
                    self.db.execute(f"PRAGMA count_changes = {original_mode}")

    def test_invalid_inputs_do_not_mutate_storage(self):
        key = self.first()
        self.db.execute("BEGIN IMMEDIATE")
        changes = self.db.total_changes
        for bad in (None, b"a" * 64, "a" * 63, "g" * 64, "F" * 64, "a" * 64 + "\n"):
            with self.subTest(digest=bad):
                with self.assertRaises(ContractError):
                    reserve(self.db, self.attempt, "other", bad, 20)
                with self.assertRaises(ContractError):
                    acknowledge(self.db, key, bad, self.result, 20)
                with self.assertRaises(ContractError):
                    acknowledge(self.db, key, self.inputs, bad, 20)
        for bad in (True, False, -1, 1.0, 2**63, "10", None):
            with self.subTest(timestamp=bad):
                with self.assertRaises(ContractError):
                    reserve(self.db, self.attempt, "other", self.inputs, bad)
                with self.assertRaises(ContractError):
                    acknowledge(self.db, key, self.inputs, self.result, bad)
        for bad in ("", None, True, 1, b"send", "\ud800"):
            with self.assertRaises(ContractError):
                reserve(self.db, self.attempt, bad, self.inputs, 20)
            with self.assertRaises(ContractError):
                lookup(self.db, bad)
        self.assertEqual(self.db.total_changes, changes)
