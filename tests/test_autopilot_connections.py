"""Offline v1 schema checks using real, private SQLite databases."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from autopilot.contracts import ContractError
from autopilot.db_schema import DDL, SCHEMA_VERSION, connect, create_schema


# Independent contract fixture: column order, constrained values, and all NULLs
# permitted in an initial record. Parents precede children.
ROWS = {
    "tasks": dict(task_id="t", project="demo", state="CREATED", version=0,
                  created_ms=100, updated_ms=100, config_json="{}"),
    "stages": dict(task_id="t", stage_id="s", spec_json="{}"),
    "attempts": dict(attempt_id="a", task_id="t", stage_id="s", number=1,
                     status="OPEN", binding_json="{}", started_ms=100, ended_ms=None),
    "events": dict(task_id="t", seq=1, kind="CREATED", at_ms=100, payload_json="{}"),
    "budgets": dict(task_id="t", metric="tool_calls", limit_value=10, used_value=None),
    "requests": dict(request_id="r", attempt_id="a", action="send", input_digest="a" * 64,
                     status="INTENT", result_digest=None, created_ms=100, updated_ms=100),
    "owners": dict(task_id="t", owner_id="o", generation=1, chat_key=None,
                   workspace_key=None, expires_ms=0),
    "artifacts": dict(attempt_id="a", name="patch", digest="b" * 64, path="changes.patch"),
    "decisions": dict(task_id="t", decision_id="d", kind="approval",
                      binding_digest="c" * 64, outcome="APPROVED", at_ms=100),
}
COMPOSITE_KEYS = {
    "stages": ("task_id", "stage_id"),
    "events": ("task_id", "seq"),
    "budgets": ("task_id", "metric"),
    "artifacts": ("attempt_id", "name"),
    "decisions": ("task_id", "decision_id"),
}
COUNTERS = {"version", "seq", "limit_value", "used_value"}
POSITIVE = {"number", "generation"}


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


class IgnoredSettingConnection(sqlite3.Connection):
    """Inject a PRAGMA setter that does not take effect; reads remain real."""

    ignore_statement = None

    def execute(self, sql, parameters=(), /):
        if sql == self.ignore_statement:
            return super().execute("SELECT NULL WHERE 0")
        return super().execute(sql, parameters)


class SchemaTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite3"
        self.db = self.open_db()

    def open_db(self):
        db = connect(self.path)
        self.addCleanup(db.close)
        return db

    def install(self):
        self.db.execute("BEGIN IMMEDIATE")
        create_schema(self.db)
        self.db.commit()

    def add(self, table, **changes):
        row = ROWS[table] | changes
        marks = ", ".join("?" for _ in row)
        self.db.execute(f"INSERT INTO {table} VALUES ({marks})", tuple(row.values()))

    def test_connection_settings_and_no_implicit_migration(self):
        self.assertEqual(tables(self.db), set())
        self.assertEqual(version(self.db), 0)
        self.db.execute("CREATE TABLE legacy (marker TEXT)")
        self.db.execute("INSERT INTO legacy VALUES ('keep')")
        self.db.execute("PRAGMA user_version = 77")
        for db in (self.db, self.open_db()):
            self.assertIsNone(db.isolation_level)
            self.assertFalse(db.in_transaction)
            self.assertIs(db.row_factory, sqlite3.Row)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(tables(db), {"legacy"})
            self.assertEqual(version(db), 77)
            self.assertEqual(db.execute("SELECT * FROM legacy").fetchone()["marker"], "keep")

    def test_effective_connection_options_checked_after_setting(self):
        # The allowed sqlite3 operations really execute except for the one
        # injected no-op. Missing a readback must make a negative case fail.
        for pragma, bad, wanted in (
            ("main.synchronous", "OFF", "FULL"),
            ("main.synchronous", "NORMAL", "FULL"),
            ("foreign_keys", "OFF", "ON"),
            ("busy_timeout", "15", "5000"),
        ):
            with self.subTest(pragma=pragma, actual=bad):
                raw = sqlite3.connect(
                    self.path, isolation_level=None, factory=IgnoredSettingConnection
                )
                self.addCleanup(raw.close)
                raw.execute(f"PRAGMA {pragma} = {bad}")
                raw.ignore_statement = f"PRAGMA {pragma} = {wanted}"
                with patch("autopilot.db_schema.sqlite3.connect", return_value=raw):
                    with self.assertRaisesRegex(ContractError, pragma.split(".")[-1]):
                        connect(self.path)
                with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                    raw.execute("SELECT 1")

    def test_existing_file_v1_rejects_off_and_memory_journals(self):
        self.install()
        self.add("tasks")
        before = self.path.read_bytes()
        for mode in ("off", "memory"):
            with self.subTest(mode=mode):
                raw = sqlite3.connect(self.path, isolation_level=None)
                self.addCleanup(raw.close)
                self.assertEqual(
                    raw.execute(f"PRAGMA journal_mode = {mode}").fetchone()[0], mode
                )
                self.assertEqual(version(raw), 1)
                with patch("autopilot.db_schema.sqlite3.connect", return_value=raw):
                    with self.assertRaisesRegex(ContractError, "journal_mode"):
                        connect(self.path)
                with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                    raw.execute("SELECT 1")
                self.assertEqual(self.path.read_bytes(), before)
                reopened = self.open_db()
                self.assertEqual(version(reopened), 1)
                self.assertEqual(dict(reopened.execute("SELECT * FROM tasks").fetchone()),
                                 ROWS["tasks"])

    def test_existing_file_keeps_wal_mode_with_full_sync(self):
        self.install()
        self.add("tasks")
        self.assertEqual(self.db.execute("PRAGMA journal_mode = WAL").fetchone()[0], "wal")
        reopened = self.open_db()
        self.assertEqual(reopened.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(reopened.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(version(reopened), 1)
        self.assertEqual(dict(reopened.execute("SELECT * FROM tasks").fetchone()),
                         ROWS["tasks"])

    def test_explicit_in_memory_database_still_supports_rollback(self):
        db = connect(Path(":memory:"))
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "memory")
        db.execute("BEGIN")
        create_schema(db)
        db.rollback()
        self.assertEqual(tables(db), set())
        self.assertEqual(version(db), 0)

    def test_schema_requires_transaction_and_rolls_back_with_version(self):
        with self.assertRaises(ContractError):
            create_schema(self.db)
        self.assertEqual(tables(self.db), set())
        self.assertEqual(version(self.db), 0)
        self.db.execute("BEGIN IMMEDIATE")
        create_schema(self.db)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(version(self.db), 1)
        self.assertEqual(tables(self.db), set(ROWS))
        self.db.rollback()
        reopened = self.open_db()
        self.assertEqual(version(reopened), 0)
        self.assertEqual(tables(reopened), set())

    def test_late_ddl_failure_does_not_commit_caller_work(self):
        self.db.execute("CREATE TABLE decisions (marker TEXT)")
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("INSERT INTO decisions VALUES ('pending')")
        with self.assertRaises(sqlite3.OperationalError):
            create_schema(self.db)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(version(self.db), 0)
        self.db.rollback()
        reopened = self.open_db()
        self.assertEqual(tables(reopened), {"decisions"})
        self.assertEqual(reopened.execute("SELECT * FROM decisions").fetchall(), [])
        self.assertEqual(version(reopened), 0)

    def test_exact_v1_layout_and_reopen(self):
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertIsInstance(DDL, tuple)
        self.assertTrue(all(isinstance(statement, str) for statement in DDL))
        self.install()
        for table in ROWS:
            self.add(table)
        reopened = self.open_db()
        self.assertEqual(version(reopened), 1)
        self.assertEqual(tables(reopened), set(ROWS))
        self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
        for table, fixture in ROWS.items():
            with self.subTest(table=table):
                info = reopened.execute(f"PRAGMA table_info({table})").fetchall()
                self.assertEqual([col["name"] for col in info], list(fixture))
                key = COMPOSITE_KEYS.get(table, (next(iter(fixture)),))
                for col in info:
                    name = col["name"]
                    numeric = name.endswith("_ms") or name in COUNTERS | POSITIVE
                    self.assertEqual(col["type"], "INTEGER" if numeric else "TEXT")
                    self.assertEqual(col["notnull"], int(fixture[name] is not None))
                    self.assertEqual(col["pk"], key.index(name) + 1 if name in key else 0)
                data = reopened.execute(f"SELECT * FROM {table}").fetchone()
                self.assertEqual(dict(data), fixture)

    def test_invalid_values_rejected_before_valid_insertion(self):
        self.install()
        for table, fixture in ROWS.items():
            for column, valid in fixture.items():
                invalid = [] if valid is None else [None]
                if column.endswith("_ms") or column in COUNTERS | POSITIVE:
                    invalid.extend([1.5, "not-an-integer"])
                if column in COUNTERS | POSITIVE:
                    invalid.append(-1)
                if column in POSITIVE:
                    invalid.append(0)
                for value in invalid:
                    with self.subTest(table=table, column=column, value=value):
                        with self.assertRaises(sqlite3.IntegrityError):
                            self.add(table, **{column: value})
            # No duplicate key is present during the invalid inserts.
            self.add(table)
        self.db.execute("UPDATE budgets SET limit_value = 0, used_value = 0")
        used = self.db.execute("SELECT used_value FROM budgets").fetchone()[0]
        self.assertEqual(used, 0)

    def test_v1_schema_preserves_negative_integer_timestamp_fixture(self):
        # A v1 storage rule, not application-level acceptance of these times.
        # Direct SQLite writes model existing malformed rows for API regressions.
        self.install()
        self.add("tasks", created_ms=-1)
        self.add("stages")
        self.add("attempts", started_ms=-1)
        self.add("requests", created_ms=-1)
        reopened = self.open_db()

        for table, column, pk, row_id in (
            ("tasks", "created_ms", "task_id", "t"),
            ("attempts", "started_ms", "attempt_id", "a"),
            ("requests", "created_ms", "request_id", "r"),
        ):
            with self.subTest(table=table, column=column):
                query = f"SELECT {column}, typeof({column}) FROM {table} WHERE {pk} = ?"
                row = reopened.execute(query, (row_id,)).fetchone()
                self.assertEqual(tuple(row), (-1, "integer"))

                for invalid in (-0.5, "invalid-time"):
                    with self.subTest(invalid=invalid):
                        with self.assertRaises(sqlite3.IntegrityError):
                            self.db.execute(
                                f"UPDATE {table} SET {column} = ? WHERE {pk} = ?",
                                (invalid, row_id),
                            )
                        row = reopened.execute(query, (row_id,)).fetchone()
                        self.assertEqual(tuple(row), (-1, "integer"))

    def test_orphans_and_cross_task_stage_rejected(self):
        self.install()
        for table in ROWS:
            if table != "tasks":
                parent_key = "attempt_id" if table in {"requests", "artifacts"} else "task_id"
                with self.subTest(table=table), self.assertRaises(sqlite3.IntegrityError):
                    self.add(table, **{parent_key: "missing"})
            self.add(table)
        self.add("tasks", task_id="t2")
        self.add("stages", task_id="t2", stage_id="other")
        # Both identifiers exist, but this pair does not.
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("attempts", attempt_id="a2", task_id="t2")
        self.add("stages", task_id="t2")
        self.add("attempts", attempt_id="a2", task_id="t2")
        self.add("events", task_id="t2")
        self.add("budgets", task_id="t2")
        self.add("decisions", task_id="t2")
        self.add("artifacts", attempt_id="a2")

    def test_scoped_uniqueness_and_action_reuse_across_attempts(self):
        self.install()
        for table in ROWS:
            self.add(table)
            with self.subTest(table=table), self.assertRaises(sqlite3.IntegrityError):
                self.add(table)
        self.db.execute("UPDATE attempts SET status = 'FAILED', ended_ms = 101")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("attempts", attempt_id="a2")
        self.add("attempts", attempt_id="a2", number=2)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("requests", request_id="r2")
        self.add("requests", request_id="r2", attempt_id="a2")
        self.add("requests", request_id="r3", action="verify")

    def test_resource_keys_are_independently_unique_and_releasable(self):
        self.install()
        for task in ("t", "t2", "t3"):
            self.add("tasks", task_id=task)
        self.add("owners", chat_key="chat", workspace_key="ws", expires_ms=500)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("owners", task_id="t2", owner_id="o2", chat_key="chat", workspace_key="ws2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add("owners", task_id="t2", owner_id="o2", chat_key="chat2", workspace_key="ws")
        self.db.execute("UPDATE owners SET chat_key = NULL, workspace_key = NULL, expires_ms = 0")
        self.add("owners", task_id="t2", owner_id="o2")
        self.add("owners", task_id="t3", owner_id="o3", chat_key="chat", workspace_key="ws")


if __name__ == "__main__":
    unittest.main()
