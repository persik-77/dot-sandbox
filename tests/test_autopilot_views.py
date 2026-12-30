"""Attempt history against the authoritative W2 schema in private SQLite files."""

import json
import sqlite3
import unittest
from collections import UserDict
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import patch
from uuid import UUID

from autopilot.contracts import ConflictError, ContractError, State, canonical_json, new_id
from autopilot.db_schema import connect, create_schema
from autopilot.stage_attempts import attempt_history, begin_attempt, finish_attempt


class ViewsMapping(Mapping):
    """A test mapping with independently observable key and item views."""

    def __init__(self, values, *, entries=None, iteration=None, keys=None):
        self.values_by_key = values
        self.entries = tuple(values.items() if entries is None else entries)
        self.iteration = tuple(values if iteration is None else iteration)
        self.explicit_keys = self.iteration if keys is None else tuple(keys)

    def __iter__(self):
        return iter(self.iteration)

    def __len__(self):
        return len(self.iteration)

    def __getitem__(self, key):
        return self.values_by_key[key]

    def keys(self):
        return self.explicit_keys

    def items(self):
        return self.entries


class FaultingViewMapping(ViewsMapping):
    """Raise a supplied error only in the selected view or original-key read."""

    def __init__(self, values, view, error, *, failed_key=None, **views):
        super().__init__(values, **views)
        self.view = view
        self.error = error
        self.failed_key = failed_key

    def _fail(self, view, key=None):
        if view == self.view and (self.failed_key is None or key is self.failed_key):
            raise self.error

    def __iter__(self):
        self._fail("iteration")
        return super().__iter__()

    def __len__(self):
        self._fail("length")
        return super().__len__()

    def keys(self):
        self._fail("keys")
        return super().keys()

    def items(self):
        self._fail("items")
        return super().items()

    def __getitem__(self, key):
        self._fail("lookup", key)
        return super().__getitem__(key)


class ReorderedList(list):
    def __iter__(self):
        return reversed(self)


class ReorderedTuple(tuple):
    def __iter__(self):
        return reversed(self)


class ChangingPairsMapping(ViewsMapping):
    """Reuse an earlier value but change it before yielding the next pair."""

    def __init__(self):
        self.shared = ["first observation"]
        super().__init__({"first": self.shared, "next": None})

    def items(self):
        yield ("first", self.shared)
        self.shared[0] = "later observation"
        yield ("next", None)


class ChangingLookupMapping(ViewsMapping):
    """Return the same object with changed contents during direct lookup."""

    def __init__(self):
        self.shared = {"ready": True}
        super().__init__({"check": self.shared})

    def __getitem__(self, key):
        self.shared["ready"] = 1
        return super().__getitem__(key)


class PresentedKey(str):
    """Same textual name can have different lookup behavior inside a mapping."""

    def __str__(self):
        return "unrelated"

    def __eq__(self, other):
        return self is other

    __hash__ = object.__hash__


class ConformingIdentifier(str):
    """Expose a separate SQLite-adapted value for the isolation regression."""

    def __new__(cls, text, alternate):
        value = super().__new__(cls, text)
        value.alternate = alternate
        value.adaptations = []
        return value

    def __conform__(self, protocol):
        self.adaptations.append(protocol)
        if protocol is sqlite3.PrepareProtocol:
            return self.alternate
        return None

    def __str__(self):
        return self.alternate

    def __bool__(self):
        return True

    def encode(self, *args, **kwargs):
        raise AssertionError("encoding must use the exact built-in identifier")


class PresentedOutcome(str):
    """Text whose conversion, equality and hash disagree with its stored value."""

    def __str__(self):
        return "SUCCEEDED"

    def __eq__(self, other):
        return type(other) is str and other == "SUCCEEDED"

    def __hash__(self):
        return hash("SUCCEEDED")


class AttemptHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "attempts.sqlite3"
        self.db = self.connect()
        self.db.execute("BEGIN IMMEDIATE")
        create_schema(self.db)
        self.add_task("t")
        self.add_task("other")
        self.db.executemany(
            "INSERT INTO stages(task_id, stage_id, spec_json) VALUES(?, ?, '{}')",
            [("t", "s"), ("t", "next"), ("other", "s"), ("other", "foreign-only")],
        )
        self.db.commit()

    def connect(self):
        db = connect(self.path)
        self.addCleanup(db.close)
        db.execute("PRAGMA reverse_unordered_selects=ON")
        return db

    def add_task(self, task_id):
        self.db.execute(
            """
            INSERT INTO tasks(task_id, project, state, version, created_ms, updated_ms, config_json)
            VALUES (?, 'fixture', ?, 0, 0, 0, '{}')
            """,
            (task_id, State.CREATED.value),
        )

    def test_exact_snapshot_unmodified_arguments_and_detached_history(self):
        task, stage = " Тест ' ? ", "s/ß"
        self.add_task(task)
        self.db.execute("INSERT INTO stages VALUES(?, ?, '{}')", (task, stage))
        inputs = {"stage_id": stage, "task_id": task, "nested": ["二", True, None, 1]}
        prepared = json.loads(json.dumps(inputs))
        self.db.execute("BEGIN")
        attempt = begin_attempt(self.db, task, stage, MappingProxyType(inputs), 0)
        self.assertEqual(inputs, prepared)
        self.assertEqual(UUID(hex=attempt).version, 4)
        self.assertEqual(UUID(hex=attempt).hex, attempt)
        inputs["nested"][0] = "modified"
        expected = json.dumps(
            {**prepared, "attempt_id": attempt}, sort_keys=True,
            separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        )
        rows = attempt_history(self.db, task, stage)
        self.assertEqual(rows, [{
            "attempt_id": attempt, "task_id": task, "stage_id": stage,
            "number": 1, "status": "OPEN", "binding_json": expected,
            "started_ms": 0, "ended_ms": None,
        }])
        rows[0]["status"] = "FAILED"
        self.assertEqual(attempt_history(self.db, task, stage)[0]["status"], "OPEN")
        self.assertEqual(attempt_history(self.db, task.strip(), stage), [])
        self.db.commit()

    def test_caller_controls_commit_and_rollback(self):
        with self.assertRaises(ContractError):
            begin_attempt(self.db, "t", "s", {}, 1)
        self.assertFalse(self.db.in_transaction)
        observer = self.connect()
        self.db.execute("BEGIN IMMEDIATE")
        begin_attempt(self.db, "t", "s", {}, 1)
        self.assertEqual(attempt_history(observer, "t", "s"), [])
        self.db.rollback()
        self.assertEqual(attempt_history(self.db, "t", "s"), [])
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", {}, 2)
        self.db.commit()
        with self.assertRaises(ContractError):
            finish_attempt(self.db, attempt, "SUCCEEDED", 3)
        self.db.execute("BEGIN IMMEDIATE")
        finish_attempt(self.db, attempt, "SUCCEEDED", 3)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(attempt_history(observer, "t", "s")[0]["status"], "OPEN")
        self.db.rollback()
        row, = attempt_history(self.db, "t", "s")
        self.assertEqual((row["number"], row["status"], row["ended_ms"]), (1, "OPEN", None))

    def test_deferred_competitor_observes_committed_open_across_stages(self):
        peer = self.connect()
        peer.execute("PRAGMA count_changes=ON")
        peer.execute("BEGIN DEFERRED")
        self.db.execute("BEGIN IMMEDIATE")
        first = begin_attempt(self.db, "t", "s", {}, 0)
        self.db.commit()
        with self.assertRaises(ConflictError):
            begin_attempt(peer, "t", "next", {}, 1)
        finish_attempt(peer, first, "SUCCEEDED", 2)
        second = begin_attempt(peer, "t", "next", {}, 3)
        peer.commit()
        self.assertEqual(attempt_history(self.db, "t", "s")[0]["ended_ms"], 2)
        self.assertEqual(attempt_history(self.db, "t", "next")[0]["attempt_id"], second)

    def test_restart_open_exclusion_task_isolation_and_stage_numbering(self):
        self.db.execute("BEGIN")
        first = begin_attempt(self.db, "t", "s", {}, 10)
        self.db.commit()
        self.db.close()
        db = self.connect()
        db.execute("BEGIN IMMEDIATE")
        for stage in ("s", "next"):
            with self.subTest(stage=stage), self.assertRaises(ConflictError):
                begin_attempt(db, "t", stage, {}, 11)
        other = begin_attempt(db, "other", "s", {}, 11)
        finish_attempt(db, first, "UNKNOWN", 12)
        second_stage = begin_attempt(db, "t", "next", {}, 13)
        finish_attempt(db, second_stage, "CANCELLED", 14)
        db.commit()
        db.close()
        db = self.connect()
        db.row_factory = None
        db.execute("BEGIN")
        retry = begin_attempt(db, "t", "s", {}, 15)
        db.commit()
        self.assertEqual(len({first, other, second_stage, retry}), 4)
        self.assertEqual([r["number"] for r in attempt_history(db, "t", "s")], [1, 2])
        self.assertEqual(attempt_history(db, "other", "s")[0]["attempt_id"], other)
        self.assertEqual(attempt_history(db, "t", "next")[0]["number"], 1)

    def test_all_outcomes_and_order_not_inferred_from_clock(self):
        self.db.execute("BEGIN")
        identifiers = []
        outcomes = ["FAILED", "CANCELLED", "UNKNOWN", "SUCCEEDED"]
        for index, status in enumerate(outcomes):
            now = 100 - index
            attempt = begin_attempt(self.db, "t", "s", {"idx": index}, now)
            finish_attempt(self.db, attempt, status, now)
            identifiers.append(attempt)
        self.db.commit()
        rows = attempt_history(self.db, "t", "s")
        self.assertEqual([r["attempt_id"] for r in rows], identifiers)
        self.assertEqual([r["number"] for r in rows], [1, 2, 3, 4])
        self.assertEqual([r["status"] for r in rows], outcomes)
        self.assertEqual([r["ended_ms"] for r in rows], [100, 99, 98, 97])

    def test_stale_close_does_not_change_closed_or_replacement_attempt(self):
        self.db.execute("BEGIN")
        first = begin_attempt(self.db, "t", "s", {}, 1)
        finish_attempt(self.db, first, "FAILED", 2)
        begin_attempt(self.db, "t", "s", {}, 3)
        self.db.commit()
        before = attempt_history(self.db, "t", "s")
        peer = self.connect()
        peer.execute("BEGIN IMMEDIATE")
        for target, outcome in ((first, "FAILED"), (first, "SUCCEEDED"), ("missing", "UNKNOWN")):
            with self.subTest(target=target, outcome=outcome), self.assertRaises(ConflictError):
                finish_attempt(peer, target, outcome, 4)
        peer.commit()
        self.assertEqual(attempt_history(self.db, "t", "s"), before)

    def test_str_subclass_cannot_close_attempt_with_nonterminal_outcome(self):
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", {"stage_id": "s"}, 1)
        self.db.commit()
        before = attempt_history(self.db, "t", "s")

        self.db.execute("BEGIN IMMEDIATE")
        for text in ("OPEN", "UNKNOWN_STATUS"):
            with self.subTest(outcome=text), self.assertRaises(ContractError):
                finish_attempt(self.db, attempt, PresentedOutcome(text), 2)
            self.assertTrue(self.db.in_transaction)
            self.assertEqual(attempt_history(self.db, "t", "s"), before)
        with self.assertRaises(ConflictError):
            begin_attempt(self.db, "t", "next", {}, 3)
        self.db.commit()

        peer = self.connect()
        self.assertEqual(attempt_history(peer, "t", "s"), before)
        self.assertEqual(attempt_history(peer, "t", "next"), [])
        self.assertEqual((before[0]["status"], before[0]["ended_ms"]), ("OPEN", None))

    def test_str_subclass_valid_outcome_saves_the_exact_underlying_text(self):
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", {}, 1)
        finish_attempt(self.db, attempt, PresentedOutcome("FAILED"), 2)
        closed, = attempt_history(self.db, "t", "s")
        self.assertEqual((closed["status"], closed["ended_ms"]), ("FAILED", 2))
        with self.assertRaises(ConflictError):
            finish_attempt(self.db, attempt, PresentedOutcome("UNKNOWN"), 3)
        self.db.commit()
        self.assertEqual(attempt_history(self.connect(), "t", "s"), [closed])

    def test_invalid_times_statuses_and_backdated_end_do_not_close(self):
        self.db.execute("BEGIN")
        bad_times = (True, None, -1, 1.0, "2", 1 << 63)
        for value in bad_times:
            with self.subTest(start=value), self.assertRaises(ContractError):
                begin_attempt(self.db, "t", "s", {}, value)
        attempt = begin_attempt(self.db, "t", "s", {}, 2)
        for value in bad_times + (1,):
            with self.subTest(end=value), self.assertRaises(ContractError):
                finish_attempt(self.db, attempt, "SUCCEEDED", value)
        for status in ("OPEN", "COMPLETED", "failed", "UNKNOWN ", None, [], 1):
            with self.subTest(status=status), self.assertRaises(ContractError):
                finish_attempt(self.db, attempt, status, 5)
        self.assertEqual(attempt_history(self.db, "t", "s")[0]["status"], "OPEN")

    def test_invalid_snapshot_and_unknown_stage_leave_no_attempt(self):
        self.db.execute("BEGIN")
        for binding in (
            None, [], {"attempt_id": "forged"}, {"task_id": "other"},
            {"stage_id": "next"}, {"nested": [0.25]}, {"nested": {1: "not a string"}},
        ):
            with self.subTest(binding=binding), self.assertRaises(ContractError):
                begin_attempt(self.db, "t", "s", binding, 1)
        for task, stage in (("", "s"), ("t", None), ("t", "missing"), (1, "s")):
            with self.subTest(task=task, stage=stage), self.assertRaises(ContractError):
                begin_attempt(self.db, task, stage, {}, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_collision_never_replaces_a_closed_attempt(self):
        self.db.execute("BEGIN")
        first = begin_attempt(self.db, "t", "s", {}, 1)
        finish_attempt(self.db, first, "FAILED", 2)
        with patch("autopilot.stage_attempts.new_id", return_value=first), self.assertRaises(ConflictError):
            begin_attempt(self.db, "t", "s", {}, 3)
        self.assertEqual(attempt_history(self.db, "t", "s")[0]["status"], "FAILED")
        begin_attempt(self.db, "t", "s", {}, 3)
        self.assertEqual([r["number"] for r in attempt_history(self.db, "t", "s")], [1, 2])

    def test_high_water_mark_and_sqlite_integer_exhaustion(self):
        self.db.execute("BEGIN")
        self.db.execute(
            "INSERT INTO attempts VALUES('old','t','s',?,'FAILED','{}',1,2)",
            ((1 << 63) - 2,),
        )
        last = begin_attempt(self.db, "t", "s", {}, 3)
        finish_attempt(self.db, last, "FAILED", 4)
        with self.assertRaises(ConflictError):
            begin_attempt(self.db, "t", "s", {}, 5)
        self.assertEqual(attempt_history(self.db, "t", "s")[-1]["number"], (1 << 63) - 1)

    def assert_rejected_without_allocating(self, cases, *, sanitized=False):
        self.db.execute("BEGIN IMMEDIATE")
        with patch("autopilot.stage_attempts.new_id") as generate:
            for label, binding in cases:
                with self.subTest(label=label):
                    with self.assertRaises(ContractError) as rejected:
                        begin_attempt(self.db, "t", "s", binding, 1)
                    if sanitized:
                        self.assertEqual(str(rejected.exception), "invalid preparation binding")
                        self.assertIsNone(rejected.exception.__cause__)
                        self.assertTrue(rejected.exception.__suppress_context__)
                    self.assertTrue(self.db.in_transaction)
                    self.assertEqual(attempt_history(self.db, "t", "s"), [])
                    self.assertEqual(
                        self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
                    )
            generate.assert_not_called()
        first = begin_attempt(self.db, "t", "s", {"task_id": "t", "stage_id": "s"}, 2)
        self.db.commit()
        row, = attempt_history(self.db, "t", "s")
        self.assertEqual((row["attempt_id"], row["number"], row["status"]), (first, 1, "OPEN"))

    def test_rejects_duplicate_task_ids_in_both_orders(self):
        conflicting = [("task_id", "t"), ("task_id", "other")]
        self.assert_rejected_without_allocating([
            ("valid then conflicting", ViewsMapping({"task_id": "t"}, entries=conflicting)),
            ("conflicting then valid", ViewsMapping({"task_id": "t"}, entries=conflicting[::-1])),
        ])

    def test_rejects_hidden_repeated_and_disguised_attempt_ids(self):
        hidden = ViewsMapping(
            {"task_id": "t"}, entries=[("task_id", "t"), ("attempt_id", "hidden")]
        )
        only_iterated = ViewsMapping(
            {"task_id": "t", "attempt_id": "hidden"},
            keys=["task_id"], entries=[("task_id", "t")],
        )
        repeated = ViewsMapping(
            {"task_id": "t"},
            entries=[("attempt_id", "first"), ("attempt_id", "second"), ("task_id", "t")],
        )
        self.assert_rejected_without_allocating([
            ("hidden in items", hidden),
            ("hidden in iteration", only_iterated),
            ("repeated", repeated),
            ("disguised by __str__", {PresentedKey("attempt_id"): "injected"}),
        ])

    def test_rejects_nested_equal_text_duplicates_with_different_hashes(self):
        first, second = PresentedKey("check"), PresentedKey("check")
        cases = [
            ("one then two", {first: 1, second: 2}),
            ("two then one", {second: 2, first: 1}),
            ("in a custom view", ViewsMapping({"check": 1}, entries=[("check", 1), ("check", 2)])),
        ]
        self.assert_rejected_without_allocating([
            (label, {"nested": [MappingProxyType({"checks": checks})]})
            for label, checks in cases
        ])

    def test_rejects_inconsistent_mapping_key_and_lookup_views(self):
        self.assert_rejected_without_allocating([
            ("items substitute key", ViewsMapping({"a": 1}, entries=[("b", 1)])),
            ("items omit key", ViewsMapping({"a": 1}, entries=[])),
            ("iteration repeats key", ViewsMapping({"a": 1}, iteration=["a", "a"])),
            ("keys override", ViewsMapping({"a": 1}, keys=["b"])),
            ("items contradict lookup", ViewsMapping({"task_id": "t"}, entries=[("task_id", "other")])),
            ("nonstring key", ViewsMapping({1: "not text"})),
            ("nested key disagreement", {"nested": ViewsMapping({"x": 1}, keys=["y"])}),
            ("not equal despite bool/int equality",
             ViewsMapping({"meta": {"n": True}}, entries=[("meta", {"n": 1})])),
        ])

    def test_rejects_cyclic_binding_without_allocating(self):
        nested = []
        binding = {"nested": nested}
        nested.append(binding)
        self.assert_rejected_without_allocating([("cycle through list", binding)])

    def test_valid_mapping_views_preserve_exact_text_and_snapshot(self):
        name = PresentedKey("nested")
        source = UserDict({"task_id": "t", name: MappingProxyType({"n": ("ß", 1, True)})})
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", source, 1)
        self.db.commit()
        self.assertNotIn("attempt_id", source)
        self.assertEqual(source[name]["n"], ("ß", 1, True))
        row, = attempt_history(self.db, "t", "s")
        self.assertEqual(json.loads(row["binding_json"]), {
            "attempt_id": attempt, "task_id": "t", "nested": {"n": ["ß", 1, True]},
        })

    def test_wraps_top_level_mapping_read_errors_before_allocating(self):
        cases = [
            (view, FaultingViewMapping({"task_id": "t"}, view, OSError("input detail")))
            for view in ("iteration", "length", "keys", "items", "lookup")
        ]
        self.assert_rejected_without_allocating(cases, sanitized=True)

    def test_wraps_nested_lookup_error_on_each_original_key(self):
        keys = [PresentedKey("готовность") for _ in range(3)]
        values = {key: {"count": 1} for key in keys}
        cases = []
        for source, failed in zip(("iteration", "keys", "items"), keys, strict=True):
            read_fault = FaultingViewMapping(
                values, "lookup", OSError("input detail"), failed_key=failed,
                iteration=[keys[0]], keys=[keys[1]], entries=[(keys[2], {"count": 1})],
            )
            cases.append((source, {"nested": (MappingProxyType({"data": read_fault}),)}))
        self.assert_rejected_without_allocating(cases, sanitized=True)

    def test_nested_lookup_must_agree_for_each_original_key(self):
        keys = [PresentedKey("готовность") for _ in range(3)]
        cases = []
        for source, inconsistent in zip(("iteration", "keys", "items"), keys, strict=True):
            bad_value = ViewsMapping(
                {key: {"count": True if key is inconsistent else 1} for key in keys},
                iteration=[keys[0]], keys=[keys[1]], entries=[(keys[2], {"count": 1})],
            )
            cases.append((source, {"nested": [bad_value]}))
        self.assert_rejected_without_allocating(cases)

    def test_consistent_nested_views_match_a009_canonical_document(self):
        iter_key, keys_key, pair_key = (PresentedKey("поле") for _ in range(3))
        first = MappingProxyType({"x": True, "z": ("ß", 1, None)})
        second = UserDict({"z": ["ß", 1, None], "x": True})
        third = {"x": True, "z": ["ß", 1, None]}
        nested = ViewsMapping(
            {iter_key: first, keys_key: second, pair_key: third, "extra": 0},
            iteration=[iter_key, "extra"],
            keys=["extra", keys_key],
            entries=[(pair_key, {"z": ("ß", 1, None), "x": True}), ("extra", 0)],
        )
        binding = MappingProxyType({"task_id": "t", "stage_id": "s", "nested": [nested]})
        expected = canonical_json(binding)
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", binding, 1)
        self.db.commit()
        row, = attempt_history(self.connect(), "t", "s")
        expected_with_id = json.loads(expected)
        expected_with_id["attempt_id"] = attempt
        self.assertEqual(row["binding_json"], canonical_json(expected_with_id))
        persisted = json.loads(row["binding_json"])
        self.assertEqual(persisted.pop("attempt_id"), attempt)
        self.assertEqual(canonical_json(persisted), expected)
        self.assertEqual(canonical_json(binding), expected)
        self.assertEqual(len(binding), 3)
        self.assertIs(nested[iter_key], first)
        self.assertIs(nested[keys_key], second)
        self.assertIs(nested[pair_key], third)

    def test_binding_snapshot_does_not_catch_process_interrupts(self):
        self.db.execute("BEGIN IMMEDIATE")
        with patch("autopilot.stage_attempts.new_id") as generate:
            for error in (KeyboardInterrupt(), SystemExit(2), GeneratorExit()):
                nested = FaultingViewMapping({"a": 1}, "lookup", error)
                with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                    begin_attempt(self.db, "t", "s", {"nested": nested}, 1)
                self.assertEqual(attempt_history(self.db, "t", "s"), [])
            generate.assert_not_called()
        self.db.rollback()

    def test_sqlite_write_error_is_not_a_binding_error(self):
        self.db.execute("BEGIN IMMEDIATE")

        def deny_attempt_insert(action, table, column, database, origin):
            if action == sqlite3.SQLITE_INSERT and table == "attempts":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.db.set_authorizer(deny_attempt_insert)
        try:
            with self.assertRaises(sqlite3.DatabaseError) as refused:
                begin_attempt(self.db, "t", "s", {"task_id": "t"}, 1)
        finally:
            self.db.set_authorizer(None)
        self.assertEqual(refused.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual(attempt_history(self.db, "t", "s"), [])
        self.db.rollback()

    def test_attempt_binding_uses_a009_order_for_sequence_subclasses(self):
        steps = ReorderedList([1, 2])
        labels = ReorderedTuple(("α", "β"))
        self.assertEqual(list(steps), [2, 1])
        self.assertEqual(list(labels), ["β", "α"])
        binding = MappingProxyType({
            "task_id": "t",
            "stage_id": "s",
            "nested": [UserDict({"steps": steps, "labels": labels})],
        })
        expected = canonical_json(binding)
        self.assertEqual(json.loads(expected)["nested"], [
            {"steps": [1, 2], "labels": ["α", "β"]},
        ])
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", binding, 1)
        self.db.commit()
        self.assert_binding_bytes(self.connect(), "t", "s", attempt, expected)
        self.assertEqual(canonical_json(binding), expected)

    def test_attempt_binding_allows_an_unchanged_shared_value(self):
        shared = {"prepared": [True, 1, None]}
        nested = ViewsMapping({"right": shared, "left": shared})
        binding = UserDict({"nested": nested, "stage_id": "s"})
        expected = canonical_json(binding)
        self.db.execute("BEGIN IMMEDIATE")
        attempt = begin_attempt(self.db, "t", "s", binding, 1)
        self.db.commit()
        self.assert_binding_bytes(self.connect(), "t", "s", attempt, expected)
        self.assertEqual(canonical_json(binding), expected)
        self.assertIs(nested["right"], nested["left"])
        self.assertEqual(shared, {"prepared": [True, 1, None]})

    def assert_binding_bytes(self, db, task_id, stage_id, attempt_id, expected):
        row, = attempt_history(db, task_id, stage_id)
        original = json.loads(expected)
        self.assertEqual(row["binding_json"], canonical_json({
            **original, "attempt_id": attempt_id,
        }))
        readback = json.loads(row["binding_json"])
        self.assertEqual(readback.pop("attempt_id"), attempt_id)
        self.assertEqual(canonical_json(readback), expected)

    def test_attempt_binding_rejects_value_changed_between_pairs(self):
        binding = {"nested": (ChangingPairsMapping(),)}
        self.assert_rejected_without_allocating([
            ("changed before next item", binding),
        ], sanitized=True)

    def test_attempt_binding_rejects_same_value_mutated_during_lookup(self):
        binding = MappingProxyType({"metadata": ChangingLookupMapping()})
        self.assert_rejected_without_allocating([
            ("same object, different observed values", binding),
        ], sanitized=True)

    def test_attempt_binding_requires_a_decoded_object_before_allocating(self):
        self.db.execute("BEGIN IMMEDIATE")
        with patch("autopilot.stage_attempts.new_id") as generate:
            for encoded in ("[]", "true", "null", '"scalar"'):
                with self.subTest(encoded=encoded), patch(
                    "autopilot.stage_attempts.canonical_json", return_value=encoded
                ), self.assertRaises(ContractError):
                    begin_attempt(self.db, "t", "s", {"stage_id": "s"}, 1)
                self.assertEqual(attempt_history(self.db, "t", "s"), [])
            generate.assert_not_called()
        first = begin_attempt(self.db, "t", "s", {"stage_id": "s"}, 2)
        self.db.commit()
        row, = attempt_history(self.connect(), "t", "s")
        self.assertEqual((row["attempt_id"], row["number"]), (first, 1))

    def test_finish_rejects_invalid_persisted_starts_and_nonopen_rows(self):
        now = 10
        fixtures = (
            ("future", now + 1, None, "OPEN", "integer"),
            ("negative", -1, None, "OPEN", "integer"),
            ("fractional", 0.5, None, "OPEN", "real"),
            ("open-with-end", now, now, "OPEN", "integer"),
            ("already-closed", now, now, "FAILED", "integer"),
        )
        for name, start, end, status, storage_type in fixtures:
            with self.subTest(case=name):
                self.add_task(name)
                self.db.execute("INSERT INTO stages VALUES(?, 's', '{}')", (name,))
                self.db.execute("BEGIN IMMEDIATE")
                # Only the artificial fractional fixture needs to bypass CHECK.
                synthetic = storage_type == "real"
                if synthetic:
                    self.db.execute("PRAGMA ignore_check_constraints=ON")
                try:
                    self.db.execute(
                        "INSERT INTO attempts VALUES(?, ?, 's', 1, ?, '{}', ?, ?)",
                        (name, name, status, start, end),
                    )
                finally:
                    if synthetic:
                        self.db.execute("PRAGMA ignore_check_constraints=OFF")
                self.db.commit()
                self.assertEqual(
                    self.db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0
                )
                self.assertEqual(self.db.execute(
                    "SELECT typeof(started_ms) FROM attempts WHERE attempt_id = ?", (name,)
                ).fetchone()[0], storage_type)
                before = attempt_history(self.db, name, "s")
                self.assertEqual((before[0]["started_ms"], before[0]["ended_ms"]), (start, end))
                self.db.execute("BEGIN IMMEDIATE")
                with self.assertRaises(ConflictError):
                    finish_attempt(self.db, name, "SUCCEEDED", now)
                self.assertTrue(self.db.in_transaction)
                self.assertEqual(attempt_history(self.db, name, "s"), before)
                self.db.commit()
                self.assertEqual(attempt_history(self.connect(), name, "s"), before)

    def test_finish_accepts_zero_and_exact_start_time(self):
        now = 10
        for task, start in (("t", 0), ("other", now)):
            with self.subTest(task=task, start=start):
                self.db.execute("BEGIN IMMEDIATE")
                attempt = begin_attempt(self.db, task, "s", {}, start)
                finish_attempt(self.db, attempt, "SUCCEEDED", now)
                self.db.commit()
                row, = attempt_history(self.connect(), task, "s")
                self.assertEqual(
                    (row["status"], row["started_ms"], row["ended_ms"]),
                    ("SUCCEEDED", start, now),
                )

    def test_begin_uses_exact_task_and_stage_without_sqlite_adaptation(self):
        task = ConformingIdentifier("t", "other")
        stage = ConformingIdentifier("next", "s")
        self.db.execute("BEGIN IMMEDIATE")
        neighbor = begin_attempt(self.db, "other", "s", {"marker": "other"}, 1)
        finish_attempt(self.db, neighbor, "FAILED", 2)
        neighbor_before = attempt_history(self.db, "other", "s")
        attempt = begin_attempt(self.db, task, stage, {"task_id": "t", "stage_id": "next"}, 3)
        self.db.commit()

        peer = self.connect()
        row, = attempt_history(peer, "t", "next")
        self.assertEqual(
            (row["attempt_id"], row["task_id"], row["stage_id"], row["number"]),
            (attempt, "t", "next", 1),
        )
        self.assertEqual(json.loads(row["binding_json"]), {
            "task_id": "t", "stage_id": "next", "attempt_id": attempt,
        })
        self.assertEqual(attempt_history(peer, "other", "s"), neighbor_before)
        self.assertEqual(task.adaptations, [])
        self.assertEqual(stage.adaptations, [])

    def test_history_uses_exact_task_and_stage_without_sqlite_adaptation(self):
        self.db.execute("BEGIN IMMEDIATE")
        target = begin_attempt(self.db, "t", "next", {"marker": "target"}, 1)
        neighbor = begin_attempt(self.db, "other", "s", {"marker": "other"}, 1)
        self.db.commit()
        self.assertNotEqual(target, neighbor)
        task = ConformingIdentifier("t", "other")
        stage = ConformingIdentifier("next", "s")
        row, = attempt_history(self.connect(), task, stage)
        self.assertEqual((row["attempt_id"], row["task_id"], row["stage_id"]), (target, "t", "next"))
        self.assertEqual(task.adaptations, [])
        self.assertEqual(stage.adaptations, [])

    def test_finish_uses_exact_attempt_id_without_sqlite_adaptation(self):
        self.db.execute("BEGIN IMMEDIATE")
        target = begin_attempt(self.db, "t", "s", {}, 1)
        neighbor = begin_attempt(self.db, "other", "s", {}, 1)
        before = attempt_history(self.db, "other", "s")
        supplied = ConformingIdentifier(target, neighbor)
        finish_attempt(self.db, supplied, "SUCCEEDED", 2)
        self.db.commit()

        peer = self.connect()
        row, = attempt_history(peer, "t", "s")
        self.assertEqual((row["attempt_id"], row["status"], row["ended_ms"]), (target, "SUCCEEDED", 2))
        self.assertEqual(attempt_history(peer, "other", "s"), before)
        self.assertEqual(supplied.adaptations, [])

    def test_empty_and_unencodable_identifiers_fail_before_allocation_or_sql(self):
        self.db.execute("BEGIN IMMEDIATE")
        neighbor = begin_attempt(self.db, "other", "s", {}, 1)
        neighbor_before = attempt_history(self.db, "other", "s")
        total_before = self.db.total_changes
        with patch("autopilot.stage_attempts.new_id", wraps=new_id) as generate:
            for text in ("", "\ud800", "embedded\udcff"):
                with self.subTest(text=repr(text)):
                    task = ConformingIdentifier(text, "other")
                    stage = ConformingIdentifier(text, "s")
                    attempt = ConformingIdentifier(text, neighbor)
                    with self.assertRaises(ContractError):
                        begin_attempt(self.db, task, "s", {}, 2)
                    with self.assertRaises(ContractError):
                        begin_attempt(self.db, "t", stage, {}, 2)
                    with self.assertRaises(ContractError):
                        finish_attempt(self.db, attempt, "SUCCEEDED", 2)
                    with self.assertRaises(ContractError):
                        attempt_history(self.db, task, "s")
                    with self.assertRaises(ContractError):
                        attempt_history(self.db, "t", stage)
                    self.assertEqual(task.adaptations + stage.adaptations + attempt.adaptations, [])
            generate.assert_not_called()
        self.assertEqual(self.db.total_changes, total_before)
        self.assertEqual(attempt_history(self.db, "t", "s"), [])
        self.assertEqual(attempt_history(self.db, "other", "s"), neighbor_before)
        self.db.commit()
        self.assertEqual(attempt_history(self.connect(), "other", "s"), neighbor_before)

    def test_composite_foreign_key_rejects_stage_owned_by_another_task(self):
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(
            [row[0] for row in self.db.execute(
                "SELECT task_id FROM stages WHERE stage_id = ?", ("foreign-only",)
            )],
            ["other"],
        )
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ConflictError) as rejected:
            begin_attempt(self.db, "t", "foreign-only", {}, 1)
        cause = rejected.exception.__cause__
        self.assertIsInstance(cause, sqlite3.IntegrityError)
        self.assertEqual(cause.sqlite_errorcode, sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(attempt_history(self.db, "t", "foreign-only"), [])
        self.assertEqual(attempt_history(self.db, "other", "foreign-only"), [])
        attempt = begin_attempt(self.db, "other", "foreign-only", {}, 2)
        self.db.commit()
        peer = self.connect()
        row, = attempt_history(peer, "other", "foreign-only")
        self.assertEqual((row["attempt_id"], row["number"], row["status"]), (attempt, 1, "OPEN"))
        self.assertEqual(attempt_history(peer, "t", "foreign-only"), [])


if __name__ == "__main__":
    unittest.main()
