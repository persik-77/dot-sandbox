"""File-backed positive and negative controls for AP100-W2 migrations."""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import autopilot.db_schema as schema
from autopilot.contracts import ContractError, State, new_id
from autopilot.db_migrations import migrate, schema_version


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite3"
        self.db = schema.connect(self.path)
        self.addCleanup(lambda: self.db.close())

    def reopen(self):
        self.db.close()
        self.db = schema.connect(self.path)

    def assert_rejected(self, target=1, *, match=""):
        before = self.path.read_bytes()
        version = schema_version(self.db)
        with self.assertRaisesRegex(ContractError, match):
            migrate(self.db, target)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(schema_version(self.db), version)
        self.assertEqual(self.path.read_bytes(), before)

    def assert_rolled_back(self):
        self.assertFalse(self.db.in_transaction)
        for connection in ("same", "reopened"):
            with self.subTest(connection=connection):
                if connection == "reopened":
                    self.reopen()
                self.assertEqual(schema_version(self.db), 0)
                self.assertIsNone(self.db.execute("SELECT 1 FROM main.sqlite_schema").fetchone())
        migrate(self.db)
        self.assertEqual(schema_version(self.db), 1)

    def insert_task(self):
        task_id = new_id()
        self.db.execute(
            "INSERT INTO tasks(task_id,project,state,version,created_ms,updated_ms,config_json) "
            "VALUES (?,?,?,0,1,1,?)", (task_id, "project", State.CREATED.value, "{}")
        )
        return task_id

    def test_empty_upgrade_reopen_and_no_op_preserve_records(self):
        self.assertEqual(schema_version(self.db), 0)
        self.assertFalse(self.db.in_transaction)
        self.assertIsNone(migrate(self.db))
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(schema_version(self.db), 1)
        self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0], 0)
        tables = {r[0] for r in self.db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        self.assertEqual(tables, {
            "tasks", "stages", "attempts", "events", "budgets", "requests",
            "owners", "artifacts", "decisions",
        })
        task_id = self.insert_task()
        self.db.execute("ANALYZE")  # Internal statistics are not schema drift.
        self.reopen()
        before = self.path.read_bytes()
        with patch.object(schema, "create_schema") as create:
            self.assertIsNone(migrate(self.db, target=1))
            create.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.db.execute("SELECT task_id FROM tasks").fetchone()[0], task_id)
        self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0], 0)
        self.assertFalse(self.db.in_transaction)

    def test_v1_rejects_foreign_application_id_without_changes(self):
        def snapshot():
            catalog = tuple(tuple(r) for r in self.db.execute(
                "SELECT type,name,tbl_name,rootpage,sql FROM main.sqlite_schema ORDER BY type,name"
            ))
            tasks = tuple(tuple(r) for r in self.db.execute("SELECT * FROM main.tasks"))
            return catalog, tasks

        migrate(self.db)
        task_id = self.insert_task()
        original = snapshot()
        for application_id in (42, -1):
            with self.subTest(application_id=application_id):
                self.db.execute(f"PRAGMA main.application_id = {application_id}")
                self.reopen()
                self.assertEqual(schema_version(self.db), 1)
                self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0],
                                 application_id)
                self.assertEqual(snapshot(), original)
                before = self.path.read_bytes()
                with patch.object(schema, "create_schema") as create:
                    self.assert_rejected(match="application_id")
                    create.assert_not_called()
                self.reopen()
                self.assertEqual(schema_version(self.db), 1)
                self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0],
                                 application_id)
                self.assertEqual(snapshot(), original)
                self.assertEqual(self.path.read_bytes(), before)

        # A matching v1 with the contract's own marker is still a no-op.
        self.db.execute("PRAGMA main.application_id = 0")
        self.reopen()
        before = self.path.read_bytes()
        migrate(self.db)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT task_id FROM tasks").fetchone()[0], task_id)

    def test_v0_rolls_back_if_ddl_stamps_foreign_application_id(self):
        create = schema.create_schema

        def stamp_foreign_identity(db):
            create(db)
            db.execute("PRAGMA main.application_id = 42")

        with patch.object(schema, "create_schema", stamp_foreign_identity):
            with self.assertRaisesRegex(ContractError, "application_id"):
                migrate(self.db)
        self.assertFalse(self.db.in_transaction)
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA main.application_id").fetchone()[0], 0)
        self.assert_rolled_back()

    def test_v0_rejects_unsafe_connection_before_creating_schema(self):
        cases = (
            ("main.journal_mode", "OFF", "off", "rollback journaling"),
            ("main.journal_mode", "MEMORY", "memory", "rollback journaling"),
            ("foreign_keys", "OFF", 0, "foreign_keys"),
            ("main.synchronous", "NORMAL", 1, "synchronous"),
            ("ignore_check_constraints", "ON", 1, "CHECK constraints"),
        )
        for pragma, value, actual, diagnostic in cases:
            with self.subTest(pragma=pragma, value=value):
                self.reopen()
                self.db.execute(f"PRAGMA {pragma} = {value}")
                self.assertEqual(self.db.execute(f"PRAGMA {pragma}").fetchone()[0], actual)
                with patch.object(schema, "create_schema") as create:
                    self.assert_rejected(match=diagnostic)
                    create.assert_not_called()
                self.assertIsNone(self.db.execute("SELECT 1 FROM main.sqlite_schema").fetchone())
                self.assertEqual(self.db.execute(f"PRAGMA {pragma}").fetchone()[0], actual)
        self.reopen()
        migrate(self.db)
        self.assertEqual(schema_version(self.db), 1)

    def test_v1_rejects_unsafe_reopened_connection_without_changes(self):
        migrate(self.db)
        task_id = self.insert_task()
        cases = (
            ("main.journal_mode", "OFF", "off", "rollback journaling"),
            ("main.journal_mode", "MEMORY", "memory", "rollback journaling"),
            ("foreign_keys", "OFF", 0, "foreign_keys"),
            ("main.synchronous", "OFF", 0, "synchronous"),
            ("main.synchronous", "NORMAL", 1, "synchronous"),
            ("ignore_check_constraints", "ON", 1, "CHECK constraints"),
        )
        baseline = self.path.read_bytes()
        for pragma, value, actual, diagnostic in cases:
            with self.subTest(pragma=pragma, value=value):
                self.reopen()
                self.db.execute(f"PRAGMA {pragma} = {value}")
                self.assertEqual(self.db.execute(f"PRAGMA {pragma}").fetchone()[0], actual)
                # The schema and data are valid. Guard the connection itself,
                # not just the absence of violations in foreign_key_check.
                self.assertIsNone(self.db.execute("PRAGMA main.foreign_key_check").fetchone())
                with patch.object(schema, "create_schema") as create:
                    self.assert_rejected(match=diagnostic)
                    create.assert_not_called()
                self.assertEqual(self.db.execute(f"PRAGMA {pragma}").fetchone()[0], actual)
                self.assertEqual(self.path.read_bytes(), baseline)
        self.reopen()
        migrate(self.db)
        self.assertEqual(self.db.execute("SELECT task_id FROM tasks").fetchone()[0], task_id)
        self.assertEqual(self.path.read_bytes(), baseline)

    def test_v1_reopened_with_wal_extra_and_foreign_keys_is_accepted(self):
        self.assertEqual(self.db.execute("PRAGMA main.journal_mode = WAL").fetchone()[0], "wal")
        migrate(self.db)
        task_id = self.insert_task()
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA main.journal_mode").fetchone()[0], "wal")
        self.db.execute("PRAGMA main.synchronous = EXTRA")
        self.assertEqual(self.db.execute("PRAGMA main.synchronous").fetchone()[0], 3)
        migrate(self.db)
        self.assertEqual(schema_version(self.db), 1)
        self.assertEqual(self.db.execute("PRAGMA main.synchronous").fetchone()[0], 3)
        self.assertEqual(self.db.execute("SELECT task_id FROM tasks").fetchone()[0], task_id)

    def test_in_memory_main_supports_real_rollback_journal(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA main.synchronous = FULL")
            self.assertEqual(db.execute("PRAGMA main.journal_mode").fetchone()[0], "memory")
            migrate(db)
            migrate(db)
            self.assertEqual(schema_version(db), 1)
            db.execute("PRAGMA main.journal_mode = OFF")
            with self.assertRaisesRegex(ContractError, "rollback journaling"):
                migrate(db)
            self.assertFalse(db.in_transaction)
            self.assertEqual(schema_version(db), 1)

    def test_reject_unsupported_targets_and_downgrade(self):
        for target in (True, False, None, "1", 1.0, -1, 0, 2):
            with self.subTest(target=target):
                self.assert_rejected(target)
        migrate(self.db)
        self.assert_rejected(0)
        self.assert_rejected(2)

    def test_unknown_markers_remain_inspectable(self):
        for version in (-1, 2, 2147483647):
            with self.subTest(version=version):
                self.db.execute(f"PRAGMA main.user_version = {version}")
                self.assertEqual(schema_version(self.db), version)
                self.assert_rejected()

    def test_nonempty_unversioned_main_never_adopted(self):
        self.db.execute("PRAGMA main.application_id = 42")
        self.assert_rejected(match="application_id")
        self.db.execute("PRAGMA main.application_id = 0")
        self.db.execute("CREATE VIEW legacy AS SELECT 1 AS marker")
        self.assert_rejected()
        self.db.execute("DROP VIEW legacy")
        self.db.execute("CREATE TABLE legacy(v TEXT)")
        self.db.execute("INSERT INTO legacy VALUES ('retained')")
        self.assert_rejected()
        self.reopen()
        self.assertEqual(self.db.execute("SELECT v FROM legacy").fetchone()[0], "retained")

    def test_v1_marker_alone_is_not_proof(self):
        self.db.execute("PRAGMA main.user_version = 1")
        self.assert_rejected()

    def test_v1_extra_trigger_and_missing_constraints(self):
        migrate(self.db)
        self.db.execute("CREATE TRIGGER extra AFTER INSERT ON tasks BEGIN SELECT 1; END")
        self.assert_rejected()
        self.db.execute("DROP TRIGGER extra")
        self.db.execute("CREATE TABLE copy AS SELECT * FROM events")
        self.db.execute("DROP TABLE events")
        self.db.execute("ALTER TABLE copy RENAME TO events")
        self.assert_rejected()  # Column names still match; constraints do not.

    def test_v1_rejects_foreign_key_violations_without_repair(self):
        migrate(self.db)
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute(
            "INSERT INTO events(task_id,seq,kind,at_ms,payload_json) VALUES (?,1,'CREATED',1,'{}')",
            (new_id(),),
        )
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assert_rejected(match="orphaned records")
        self.assertIsNotNone(self.db.execute("PRAGMA foreign_key_check").fetchone())

    def test_nested_call_leaves_caller_transaction_intact(self):
        self.db.execute("BEGIN")
        self.db.execute("CREATE TABLE caller_owns_this(v TEXT)")
        with self.assertRaises(ContractError):
            migrate(self.db)
        self.assertTrue(self.db.in_transaction)
        self.db.execute("INSERT INTO caller_owns_this VALUES ('still here')")
        self.db.execute("ROLLBACK")
        self.assert_rolled_back()

    def test_no_op_also_requires_writer_lock(self):
        migrate(self.db)
        self.db.execute("PRAGMA busy_timeout = 0")
        with closing(schema.connect(self.path)) as peer:
            peer.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError) as failure:
                migrate(self.db)
            self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.assertFalse(self.db.in_transaction)
            self.assertTrue(peer.in_transaction)
            peer.execute("ROLLBACK")
        migrate(self.db)

    def test_denied_second_table_rolls_back_first_on_disk(self):
        seen = []

        def authorizer(op, name, arg, database, source):
            if op == sqlite3.SQLITE_CREATE_TABLE and database == "main":
                seen.append(name)
                if len(seen) == 2:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.db.set_authorizer(authorizer)
        try:
            with self.assertRaises((sqlite3.DatabaseError, ContractError)):
                migrate(self.db)
        finally:
            self.db.set_authorizer(None)
        self.assertEqual(len(seen), 2)
        self.assert_rolled_back()

    def test_interruption_after_version_stamp_rolls_back_everything(self):
        original = schema.create_schema

        def interrupted(db):
            original(db)
            self.assertEqual(schema_version(db), 1)
            self.assertTrue(db.in_transaction)
            raise KeyboardInterrupt

        with patch.object(schema, "create_schema", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                migrate(self.db)
        self.assert_rolled_back()

    def test_reject_partial_creation_before_commit(self):
        def incomplete(db):
            db.execute("CREATE TABLE incomplete(v TEXT)")
            db.execute("PRAGMA main.user_version = 1")

        with patch.object(schema, "create_schema", incomplete):
            with self.assertRaises(ContractError):
                migrate(self.db)
        self.assert_rolled_back()

    def test_failed_commit_rolls_back_version_and_schema(self):
        def refuse_commit(op, name, arg, database, source):
            if op == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.db.set_authorizer(refuse_commit)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                migrate(self.db)
        finally:
            self.db.set_authorizer(None)
        self.assert_rolled_back()


if __name__ == "__main__":
    unittest.main()
