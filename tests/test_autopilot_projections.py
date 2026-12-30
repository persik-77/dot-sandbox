"""Offline contract checks against the real W2 schema, guards, and ownership."""

from collections import UserDict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import importlib.util
from itertools import product
import json
from pathlib import Path
import sqlite3
import sys
import traceback
import tempfile
from threading import Barrier
from types import MappingProxyType
import unittest
from unittest.mock import patch

from autopilot.contracts import (
    CheckStatus, ConflictError, ContractError, Event, PolicyError, State, canonical_json, new_id,
)
from autopilot.transitions import ALLOWED
from autopilot.db_schema import connect
from autopilot.db_migrations import migrate
from autopilot import task_journal as journal_module
from autopilot.task_journal import append_event, create_task, history, transaction, transition
from autopilot.stage_attempts import begin_attempt, finish_attempt
from autopilot.task_ownership import assert_fence, claim, release


class ProjectionKey(str):
    __eq__ = object.__eq__
    __hash__ = object.__hash__

    def __str__(self):
        return "not-the-declared-name"


class AliasedProof(Mapping):
    """Three declared key objects with the same exact text but separate reads."""

    def __init__(self, base, field, disagree=None, error=False, override=None):
        self.base = dict(base)
        self.field = field
        self.aliases = tuple(ProjectionKey(field) for _ in range(3))
        self.disagree = disagree
        self.error = error
        self.override = override
        self.reads = [0, 0, 0]

    def __len__(self):
        return len(self.base)

    def __iter__(self):
        return iter(self.aliases[0] if name == self.field else name for name in self.base)

    def keys(self):
        return tuple(self.aliases[1] if name == self.field else name for name in reversed(self.base))

    def items(self):
        return tuple(
            (self.aliases[2] if name == self.field else name, self.base[name])
            for name in reversed(self.base)
        )

    def __getitem__(self, key):
        for index, alias in enumerate(self.aliases):
            if key is alias:
                self.reads[index] += 1
                if index == self.disagree:
                    if self.error:
                        raise OSError("fixture: key could not be read")
                    return self.override
                return self.base[self.field]
        return self.base[key]


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite3"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        migrate(self.db)
        self.task = new_id()
        create_task(self.db, self.task, "demo-1", {"route": "direct", "mode": "Standard"}, 10)
        with transaction(self.db):
            self.fence = claim(self.db, self.task, new_id(), "chat", "work", 11, 1000)

    def state(self):
        return tuple(self.db.execute(
            "SELECT state, version, updated_ms FROM tasks WHERE task_id = ?", (self.task,)
        ).fetchone())

    def raw_history(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT seq, kind, at_ms, payload_json FROM events "
            "WHERE task_id = ? ORDER BY seq", (self.task,),
        )]

    def committed(self):
        with closing(connect(self.path)) as observer:
            state = tuple(observer.execute(
                "SELECT state, version, updated_ms FROM tasks WHERE task_id = ?", (self.task,),
            ).fetchone())
            events = [tuple(row) for row in observer.execute(
                "SELECT seq, kind, at_ms, payload_json FROM events "
                "WHERE task_id = ? ORDER BY seq", (self.task,),
            )]
        return state, events

    def committed_attempts(self):
        with closing(connect(self.path)) as observer:
            return [tuple(row) for row in observer.execute(
                "SELECT * FROM attempts WHERE task_id = ? ORDER BY attempt_id", (self.task,),
            )]

    def raw_committed(self):
        """Independent observations without asking SQLite to decode suspect TEXT."""
        with closing(connect(self.path)) as observer:
            task = tuple(observer.execute(
                "SELECT typeof(state), CAST(state AS BLOB), version, updated_ms "
                "FROM tasks WHERE task_id = ?", (self.task,),
            ).fetchone())
            events = [tuple(row) for row in observer.execute(
                "SELECT seq, typeof(kind), CAST(kind AS BLOB), at_ms, "
                "typeof(payload_json), CAST(payload_json AS BLOB) "
                "FROM events WHERE task_id = ? ORDER BY seq", (self.task,),
            )]
            attempts = [tuple(row) for row in observer.execute(
                "SELECT typeof(attempt_id), CAST(attempt_id AS BLOB), "
                "typeof(task_id), CAST(task_id AS BLOB), typeof(stage_id), CAST(stage_id AS BLOB), "
                "number, typeof(status), CAST(status AS BLOB), started_ms, ended_ms, "
                "typeof(binding_json), CAST(binding_json AS BLOB) "
                "FROM attempts WHERE task_id = ? ORDER BY attempt_id", (self.task,),
            )]
        return task, events, attempts

    def assert_bad_journal_rejected_by_all(
        self, error, pattern, target=State.ANALYZING, sensitive_marker=None, *, facts=None, now_ms=20,
    ):
        before = self.raw_committed()
        messages = []
        for operation in ("history", "append", "transition"):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(error, pattern) as raised:
                    if operation == "history":
                        history(self.db, self.task)
                    elif operation == "append":
                        with transaction(self.db):
                            append_event(self.db, self.task, "INDEXED", {}, 20)
                    else:
                        transition(
                            self.db, self.fence, before[0][2], target,
                            {} if facts is None else facts, now_ms,
                        )
                messages.append(str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
                if sensitive_marker is not None:
                    self.assertNotIn(sensitive_marker, messages[-1])
                    diagnostic = "".join(traceback.format_exception(raised.exception))
                    self.assertNotIn(sensitive_marker, diagnostic)
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(self.raw_committed(), before)
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages, [messages[0]] * 3)
        return messages[0]

    def assert_initial(self):
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.state(), (State.CREATED.value, 0, 10))
        self.assertEqual(history(self.db, self.task), [
            Event(task_id=self.task, seq=1, kind="CREATED", at_ms=10, payload={})
        ])

    def assert_corrupt_history_fails_closed(self):
        frozen_state, frozen_rows = self.committed()
        self.assertEqual(frozen_state, (State.CREATED.value, 0, 10))
        # Do not let a broken fixture pass by targeting an invalid edge.
        with self.assertRaisesRegex(ContractError, "journal|CREATED"):
            transition(self.db, self.fence, 0, State.ANALYZING, {}, 15)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.committed(), (frozen_state, frozen_rows))
        with self.assertRaisesRegex(ContractError, "journal|CREATED"):
            with transaction(self.db):
                append_event(self.db, self.task, "QUEUED", {}, 15)
        self.assertEqual(self.committed(), (frozen_state, frozen_rows))
        with self.assertRaisesRegex(ContractError, "journal|CREATED"):
            history(self.db, self.task)

    def test_create_and_duplicate(self):
        self.assert_initial()
        row = self.db.execute(
            "SELECT project, created_ms, config_json FROM tasks WHERE task_id = ?", (self.task,)
        ).fetchone()
        self.assertEqual(tuple(row), ("demo-1", 10, '{"mode":"Standard","route":"direct"}'))
        with self.assertRaises(ConflictError):
            create_task(self.db, self.task, "replacement", {}, 40)
        self.assert_initial()

    def test_transaction_reserves_writer_and_rejects_nesting(self):
        with closing(connect(self.path)) as other:
            other.execute("PRAGMA busy_timeout = 0")
            with transaction(self.db):
                # Before any mutation, another writer must already be excluded.
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
                with self.assertRaises(ContractError):
                    with transaction(self.db):
                        self.fail("entered a nested transaction")
                with self.assertRaises(ContractError):
                    create_task(self.db, new_id(), "second", {}, 12)
                with self.assertRaises(ContractError):
                    transition(self.db, self.fence, 0, State.ANALYZING, {}, 12)
                append_event(self.db, self.task, "QUEUED", {}, 13)
                self.assertEqual(len(history(other, self.task)), 1)
            self.assertEqual(len(history(other, self.task)), 2)

    def test_append_requires_caller_and_preserves_task_boundaries(self):
        other = new_id()
        with self.assertRaises(ContractError):
            append_event(self.db, self.task, "QUEUED", {}, 11)
        create_task(self.db, other, "second", {}, 12)
        payload = {"z": [{"label": "проба"}], "a": 0}
        with transaction(self.db):
            with self.assertRaises(ContractError):
                append_event(self.db, new_id(), "QUEUED", {}, 12)
            event = append_event(self.db, self.task, "QUEUED", payload, 13)
            second = append_event(self.db, other, "RECEIVED", {}, 14)
            third = append_event(self.db, self.task, "CHECKED", {}, 13)
        payload["z"][0]["label"] = "changed"
        self.assertEqual(event.payload["z"][0]["label"], "проба")
        self.assertEqual((event.seq, second.seq, third.seq), (2, 2, 3))
        self.assertEqual(history(self.db, self.task)[1:], [event, third])
        self.assertEqual(history(self.db, other)[1:], [second])
        encoded = self.db.execute(
            "SELECT payload_json FROM events WHERE task_id = ? AND seq = 2", (self.task,)
        ).fetchone()[0]
        self.assertEqual(encoded, '{"a":0,"z":[{"label":"проба"}]}')

    def test_rollback_on_interruption_does_not_consume_seq(self):
        with self.assertRaises(KeyboardInterrupt):
            with transaction(self.db):
                append_event(self.db, self.task, "INTENT", {"i": 1}, 12)
                raise KeyboardInterrupt
        self.assert_initial()
        with transaction(self.db):
            self.assertEqual(append_event(self.db, self.task, "SAVED", {}, 13).seq, 2)

    def test_failed_commit_rolls_back(self):
        missing = new_id()
        before = self.committed()
        with self.assertRaises(sqlite3.IntegrityError):
            with transaction(self.db):
                self.db.execute("PRAGMA defer_foreign_keys = ON")
                append_event(self.db, self.task, "CHECKPOINT", {}, 12)
                self.db.execute(
                    "INSERT INTO events(task_id, seq, kind, at_ms, payload_json) "
                    "VALUES (?, 1, 'ORPHAN', 9, '{}')", (missing,),
                )
                self.assertTrue(self.db.in_transaction)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.committed(), before)
        with closing(connect(self.path)) as observer:
            self.assertEqual(observer.execute(
                "SELECT COUNT(*) FROM events WHERE task_id = ?", (missing,),
            ).fetchone()[0], 0)
        self.assertEqual(history(self.db, missing), [])
        create_task(self.db, missing, "second", {}, 14)

    def test_ignored_creation_event_is_not_success(self):
        self.db.execute(
            "CREATE TEMP TRIGGER ignore_create BEFORE INSERT ON events "
            "WHEN NEW.kind = 'CREATED' BEGIN SELECT RAISE(IGNORE); END"
        )
        other = new_id()
        with self.assertRaises(ContractError):
            create_task(self.db, other, "second", {}, 14)
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM tasks WHERE task_id = ?", (other,)
        ).fetchone())
        self.assertEqual(history(self.db, other), [])
        self.assert_initial()

    def test_transition_reopen_and_stale_version(self):
        self.assertEqual(transition(self.db, self.fence, 0, State.ANALYZING, {}, 12), 1)
        with closing(connect(self.path)) as reopened:
            with self.assertRaises(ConflictError):
                transition(reopened, self.fence, 0, State.PLANNING, {}, 13)
            self.assertFalse(reopened.in_transaction)
            self.assertEqual(self.state(), (State.ANALYZING.value, 1, 12))
            self.assertEqual(history(reopened, self.task)[1:], [
                Event(task_id=self.task, seq=2, kind="STATE_CHANGED", at_ms=12,
                      payload={"from": State.CREATED.value, "to": State.ANALYZING.value,
                               "version": 1}),
            ])
            self.assertEqual(transition(reopened, self.fence, 1, State.PLANNING, {}, 14), 2)
        self.assertEqual(self.state(), (State.PLANNING.value, 2, 14))
        self.assertEqual([e.seq for e in history(self.db, self.task)], [1, 2, 3])

    def test_rejects_bad_fences_and_disallowed_edges(self):
        for fence, target, time in [
            (replace(self.fence, generation=self.fence.generation + 1), State.ANALYZING, 12),
            (replace(self.fence, owner_id=new_id()), State.ANALYZING, 12),
            (self.fence, State.ANALYZING, 1012),
            (self.fence, State.RUNNING, 12),
        ]:
            with self.subTest(fence=fence, target=target, time=time):
                with self.assertRaises(ContractError):
                    transition(self.db, fence, 0, target, {}, time)
                self.assert_initial()

    def test_journal_failure_rolls_back_state_change(self):
        self.db.execute(
            "CREATE TEMP TRIGGER fail_event BEFORE INSERT ON events "
            "WHEN NEW.kind = 'STATE_CHANGED' "
            "BEGIN SELECT RAISE(ABORT, 'journal failed'); END"
        )
        before = self.committed()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "journal failed"):
            transition(self.db, self.fence, 0, State.ANALYZING, {}, 12)
        self.assertEqual(self.committed(), before)
        self.assert_initial()
        self.db.execute("DROP TRIGGER fail_event")
        self.assertEqual(transition(self.db, self.fence, 0, State.ANALYZING, {}, 13), 1)
        self.assertEqual(history(self.db, self.task)[-1].seq, 2)

    def test_invalid_inputs_never_reach_journal(self):
        for project in ("", "Bad", "x/y", "a" * 49):
            with self.subTest(project=project), self.assertRaises(ContractError):
                create_task(self.db, new_id(), project, {}, 12)
        for version in (False, 0.0, -1):
            with self.subTest(version=version), self.assertRaises(ContractError):
                transition(self.db, self.fence, version, State.ANALYZING, {}, 12)
        with transaction(self.db):
            for bad in (True, 1.0, -1, 1 << 63):
                with self.subTest(time=bad), self.assertRaises(ContractError):
                    append_event(self.db, self.task, "QUEUED", {}, bad)
            for payload in ({"score": 0.5}, {1: "not a string key"}, []):
                with self.subTest(payload=payload), self.assertRaises(ContractError):
                    append_event(self.db, self.task, "QUEUED", payload, 12)
            for key in ("api_key", "Prompt", "accessToken", "agent_output", "credentials",
                        "prompt_text", "AgentResponseBody", "authorization_header"):
                with self.subTest(key=key), self.assertRaises(PolicyError):
                    append_event(self.db, self.task, "QUEUED", {"items": [{key: "x"}]}, 12)
        self.assert_initial()

    def test_trigger_rollback_preserves_original_error(self):
        self.db.execute(
            "CREATE TEMP TRIGGER abort_transaction BEFORE INSERT ON events "
            "BEGIN SELECT RAISE(ROLLBACK, 'transaction aborted'); END"
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "transaction aborted"):
            transition(self.db, self.fence, 0, State.ANALYZING, {}, 12)
        self.assert_initial()

    def test_deleted_intermediate_event_blocks_append_and_transition(self):
        with transaction(self.db):
            append_event(self.db, self.task, "FIRST", {}, 12)
            append_event(self.db, self.task, "SECOND", {}, 13)
            self.db.execute("DELETE FROM events WHERE task_id = ? AND seq = 2", (self.task,))
        self.assertEqual([row[0] for row in self.raw_history()], [1, 3])
        self.assert_corrupt_history_fails_closed()

    def test_deleted_initial_event_blocks_append_and_transition(self):
        with transaction(self.db):
            append_event(self.db, self.task, "FIRST", {}, 12)
            self.db.execute("DELETE FROM events WHERE task_id = ? AND seq = 1", (self.task,))
        self.assertEqual([row[0] for row in self.raw_history()], [2])
        self.assert_corrupt_history_fails_closed()

    def test_no_events_on_existing_task_is_not_a_fresh_start(self):
        with transaction(self.db):
            self.db.execute("DELETE FROM events WHERE task_id = ?", (self.task,))
        self.assertEqual(self.raw_history(), [])
        self.assert_corrupt_history_fails_closed()
        with self.assertRaises(PolicyError):
            with transaction(self.db):
                append_event(self.db, self.task, "CREATED", {}, 16)
        self.assertEqual(self.raw_history(), [])

    def test_contiguous_numbers_without_created_kind_are_invalid(self):
        with transaction(self.db):
            self.db.execute(
                "UPDATE events SET kind = 'FIRST' WHERE task_id = ? AND seq = 1", (self.task,),
            )
        self.assertEqual([row[:2] for row in self.raw_history()], [(1, "FIRST")])
        self.assert_corrupt_history_fails_closed()

    def test_direct_append_cannot_forge_state_history(self):
        class MaskedKind(str):
            __hash__ = object.__hash__
            __eq__ = object.__eq__

            def __str__(self):
                return "QUEUED"

        with transaction(self.db):
            with self.assertRaises(PolicyError):
                append_event(self.db, self.task, MaskedKind("CREATED"), {}, 12)
            with self.assertRaises(PolicyError):
                append_event(self.db, self.task, "CREATED", {}, 12)
            with self.assertRaises(PolicyError):
                append_event(
                    self.db, self.task, "STATE_CHANGED",
                    {"from": State.CREATED.value, "to": State.ANALYZING.value, "version": 1}, 12,
                )
        self.assert_initial()

    def test_owner_reconciliation_metadata_is_closed_and_typed(self):
        payload = {
            "owner_id": self.fence.owner_id,
            "generation": self.fence.generation,
            "expires_ms": 1011,
            "writers_stopped": True,
            "reconciled": True,
        }
        missing = dict(payload)
        del missing["writers_stopped"]
        bad_payloads = (
            missing, {**payload, "note": "unexpected free text"}, {**payload, "owner_id": ""},
            {**payload, "generation": True}, {**payload, "expires_ms": 0},
            {**payload, "writers_stopped": 1}, {**payload, "reconciled": False},
        )
        with transaction(self.db):
            for bad in bad_payloads:
                with self.subTest(bad=bad), self.assertRaises(ContractError):
                    append_event(self.db, self.task, "OWNER_RECONCILED", bad, 1012)
            result = append_event(self.db, self.task, "OWNER_RECONCILED", payload, 1012)
        self.assertEqual(result.seq, 2)
        self.assertEqual(result.payload, payload)
        self.assertEqual(history(self.db, self.task)[1:], [result])
        # Recording the observation alone does not release the owner.
        self.assertEqual(self.db.execute(
            "SELECT expires_ms FROM owners WHERE task_id = ?", (self.task,),
        ).fetchone()[0], 1011)

    def step(self, target, facts=None):
        version = self.state()[1]
        return transition(
            self.db, self.fence, version, target, {} if facts is None else facts, 20 + version,
        )

    def assert_transition_unchanged(self, target, facts, pattern, *, now_ms=None):
        before = self.committed()
        with self.assertRaisesRegex(ContractError, pattern):
            if now_ms is None:
                self.step(target, facts)
            else:
                transition(self.db, self.fence, before[0][1], target, facts, now_ms)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.committed(), before)

    def assert_replay_rejected(self, target, facts):
        before = self.committed()
        self.assert_transition_unchanged(target, facts, "state journal")
        with self.assertRaisesRegex(ContractError, "state journal|journal payload"):
            history(self.db, self.task)
        with self.assertRaisesRegex(ContractError, "state journal"):
            with transaction(self.db):
                append_event(self.db, self.task, "CHECKPOINT", {}, 35)
        self.assertEqual(self.committed(), before)

    def test_missing_last_state_event_blocks_transition(self):
        self.assertEqual(self.step(State.ANALYZING), 1)
        self.db.execute(
            "DELETE FROM events WHERE task_id = ? AND seq = 2", (self.task,),
        )
        self.assertEqual(self.state(), (State.ANALYZING.value, 1, 20))
        self.assertEqual([row[0] for row in self.raw_history()], [1])
        self.assert_replay_rejected(State.PLANNING, {})

    def test_state_journal_rejects_wrong_from_to_or_version(self):
        self.step(State.ANALYZING)
        self.step(State.PLANNING)
        good = {"from": State.ANALYZING.value, "to": State.PLANNING.value, "version": 2}
        bad = (
            {**good, "from": State.RECOVERING.value},
            {**good, "to": State.PAUSED.value},
            {**good, "to": "not-a-state"},
            {**good, "version": 3},
            {**good, "version": True},
        )
        for tampered in bad:
            with self.subTest(tampered=tampered):
                self.db.execute(
                    "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 3",
                    (canonical_json(tampered), self.task),
                )
                self.assertEqual([row[0] for row in self.raw_history()], [1, 2, 3])
                self.assert_replay_rejected(
                    State.PREPARING, {"approval_required": True, "approved": True},
                )
        self.db.execute(
            "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 3",
            (canonical_json(good), self.task),
        )
        self.assertEqual(self.step(
            State.PREPARING, {"approval_required": True, "approved": True},
        ), 3)

    def test_contiguous_journal_with_duplicate_json_field_is_rejected(self):
        self.step(State.ANALYZING)
        encoded = self.raw_history()[1][3]
        self.db.execute(
            "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2",
            (encoded[:-1] + ',"version":1}', self.task),
        )
        self.assert_transition_unchanged(State.PLANNING, {}, "duplicate field")
        with self.assertRaisesRegex(ContractError, "duplicate field"):
            history(self.db, self.task)

    def test_wrong_persisted_state_blocks_transition(self):
        self.step(State.ANALYZING)
        self.db.execute(
            "UPDATE tasks SET state = ? WHERE task_id = ?", (State.PLANNING.value, self.task),
        )
        self.assertEqual(self.state(), (State.PLANNING.value, 1, 20))
        self.assert_replay_rejected(
            State.PREPARING, {"approval_required": True, "approved": True},
        )

    def preparing(self):
        self.step(State.ANALYZING)
        self.step(State.PLANNING)
        self.step(State.PREPARING, {"approval_required": True, "approved": True})

    def verifying(self):
        self.preparing()
        self.step(State.RUNNING, {"approval_required": True, "approved": True})
        self.step(State.VERIFYING, {"writers_stopped": True, "frozen": True})

    def test_recovery_rejects_forged_origin_and_needs_real_retry(self):
        self.verifying()
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        self.step(State.NEEDS_INPUT)
        self.step(State.RECOVERING)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        facts = {"reconciled": True, "approval_required": True, "approved": True}
        for fake in (State.PLANNING, State.PREPARING):
            with self.subTest(fake=fake):
                self.assert_transition_unchanged(
                    State.PREPARING, {**facts, "recovery_origin": fake},
                    "recovery_origin contradicts",
                )
        before = self.committed()
        with self.assertRaises(ContractError):
            self.step(State.PREPARING, facts)
        self.assertEqual(self.committed(), before)
        self.assertEqual(self.step(
            State.PREPARING, {**facts, "retry_authorized": True},
        ), before[0][1] + 1)

    def test_recovery_replays_past_interleaved_nonstate_events(self):
        self.verifying()
        self.step(State.NEEDS_INPUT)
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {}, 33)
        self.step(State.RECOVERING)
        with transaction(self.db):
            append_event(self.db, self.task, "INDEXED", {"count": 1}, 34)
        before = self.state()[1]
        supplied = {
            "reconciled": True, "recovery_origin": State.VERIFYING,
            "approval_required": True, "approved": True, "next_stage_ready": True,
        }
        self.assertEqual(self.step(State.PREPARING, supplied), before + 1)
        events = history(self.db, self.task)
        self.assertEqual([event.seq for event in events], list(range(1, len(events) + 1)))
        self.assertEqual(
            [event.payload["version"] for event in events if event.kind == "STATE_CHANGED"],
            list(range(1, before + 2)),
        )
        self.assertEqual([event.kind for event in events[-4:]], [
            "CHECKPOINT", "STATE_CHANGED", "INDEXED", "STATE_CHANGED",
        ])

    def test_recovery_origin_resets_after_productive_exit(self):
        self.verifying()
        self.step(State.RECOVERING)
        facts = {"reconciled": True, "approval_required": True, "approved": True}
        self.step(State.PREPARING, {**facts, "retry_authorized": True})
        self.step(State.NEEDS_INPUT)
        self.step(State.RECOVERING)
        self.assert_transition_unchanged(
            State.PREPARING, {**facts, "recovery_origin": State.VERIFYING, "retry_authorized": True},
            "recovery_origin contradicts",
        )
        self.assertEqual(history(self.db, self.task)[-1].payload["to"], State.RECOVERING.value)

    def add_stage(self, task):
        stage = new_id()
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO stages(task_id, stage_id, spec_json) VALUES (?, ?, '{}')", (task, stage),
            )
        return stage

    def open_attempt(self, task, at_ms, stage=None):
        stage = self.add_stage(task) if stage is None else stage
        with transaction(self.db):
            attempt = begin_attempt(self.db, task, stage, {
                "task_id": task, "stage_id": stage, "preparation": {"revision": 1},
            }, at_ms)
            append_event(self.db, task, "ATTEMPT_OPENED", {"attempt_id": attempt}, at_ms)
        return attempt, stage

    def resume_facts(self):
        return {
            "reconciled": True, "approval_required": True, "approved": True,
            "resume_existing_attempt": True,
        }

    def assert_resume_unchanged(self, facts, pattern, *, now_ms=None):
        attempts = self.committed_attempts()
        self.assert_transition_unchanged(State.PREPARING, facts, pattern, now_ms=now_ms)
        self.assertEqual(self.committed_attempts(), attempts)

    def test_resume_preparing_requires_existing_open_attempt(self):
        self.preparing()
        self.step(State.RECOVERING)
        facts = self.resume_facts()
        self.assert_resume_unchanged(facts, "exactly one OPEN attempt")

        other = new_id()
        create_task(self.db, other, "second", {}, 24)
        self.open_attempt(other, 24)
        closed, _ = self.open_attempt(self.task, 24)
        with transaction(self.db):
            finish_attempt(self.db, closed, "SUCCEEDED", 25)
            append_event(self.db, self.task, "ATTEMPT_CLOSED", {"attempt_id": closed}, 25)
        self.assert_resume_unchanged(facts, "exactly one OPEN attempt")
        self.open_attempt(self.task, 26)
        second_stage, second = self.add_stage(self.task), new_id()
        # The public writer prevents this. Insert the ambiguous storage fixture
        # on a different stage so the validator sees two OPEN rows.
        self.db.execute(
            "INSERT INTO attempts(attempt_id, task_id, stage_id, number, status, "
            "binding_json, started_ms, ended_ms) VALUES (?, ?, ?, 1, 'OPEN', ?, 27, NULL)",
            (second, self.task, second_stage, canonical_json({"attempt_id": second})),
        )
        self.assert_resume_unchanged(facts, "exactly one OPEN attempt")

    def test_resume_same_preparation_preserves_history_and_full_attempt(self):
        self.preparing()
        chosen, stage = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {}, 25)
        self.step(State.NEEDS_INPUT)
        self.step(State.RECOVERING)
        with transaction(self.db):
            append_event(self.db, self.task, "INDEXED", {"count": 1}, 27)
        facts = self.resume_facts()
        without_flag = {key: value for key, value in facts.items() if key != "resume_existing_attempt"}
        self.assert_resume_unchanged(without_flag, "explicit confirmation")
        self.assert_resume_unchanged({**facts, "resume_existing_attempt": 1}, "explicit confirmation")
        before = self.committed()
        attempts = self.committed_attempts()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0][:3], (chosen, self.task, stage))
        self.assertEqual(self.step(State.PREPARING, facts), before[0][1] + 1)
        after = self.committed()
        self.assertEqual(after[1][:-1], before[1])
        self.assertEqual(after[1][-1][0], before[1][-1][0] + 1)
        self.assertEqual(after[1][-1][1], "STATE_CHANGED")
        self.assertEqual(after[1][-3][1], "STATE_CHANGED")
        self.assertEqual(after[1][-2][1], "INDEXED")
        self.assertEqual(self.committed_attempts(), attempts)

    def test_resume_rejects_replaced_or_unjournaled_preparation(self):
        self.preparing()
        chosen, stage = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        with transaction(self.db):
            finish_attempt(self.db, chosen, "CANCELLED", 25)
            append_event(self.db, self.task, "ATTEMPT_CLOSED", {"attempt_id": chosen}, 25)
        replacement, _ = self.open_attempt(self.task, 26, stage=stage)
        self.assertNotEqual(replacement, chosen)
        self.assert_resume_unchanged(self.resume_facts(), "same OPEN attempt", now_ms=27)
        # Even when the replacement journal entry is disguised as metadata,
        # the currently OPEN identity does not equal the one at chain entry.
        self.db.execute(
            "UPDATE events SET kind = 'CHECKPOINT', payload_json = '{}' "
            "WHERE task_id = ? AND kind = 'ATTEMPT_OPENED' AND seq = "
            "(SELECT MAX(seq) FROM events WHERE task_id = ?)", (self.task, self.task),
        )
        self.assert_resume_unchanged(self.resume_facts(), "same OPEN attempt", now_ms=27)

    def test_resume_rejects_inconsistent_binding_or_end_time(self):
        self.preparing()
        chosen, _ = self.open_attempt(self.task, 23)
        self.step(State.RECOVERING)
        binding_json = self.committed_attempts()[0][5]
        binding = json.loads(binding_json)
        corrupt = (
            ({key: value for key, value in binding.items() if key != "attempt_id"}, "attempt_id"),
            ({**binding, "attempt_id": new_id()}, "attempt_id"),
            ({**binding, "task_id": new_id()}, "task_id"),
            ({**binding, "stage_id": new_id()}, "stage_id"),
        )
        for bad, field in corrupt:
            with self.subTest(field=field, bad=bad):
                self.db.execute(
                    "UPDATE attempts SET binding_json = ? WHERE attempt_id = ?",
                    (canonical_json(bad), chosen),
                )
                self.assert_resume_unchanged(self.resume_facts(), f"OPEN attempt binding.*{field}")
        self.db.execute("PRAGMA ignore_check_constraints = ON")
        try:
            self.db.execute(
                "UPDATE attempts SET binding_json = ?, ended_ms = 24 WHERE attempt_id = ?",
                (binding_json, chosen),
            )
        finally:
            self.db.execute("PRAGMA ignore_check_constraints = OFF")
        self.assert_resume_unchanged(self.resume_facts(), "OPEN attempt with no end time")

    def test_resume_rejects_non_unicode_scalar_in_saved_binding(self):
        self.preparing()
        stage = self.add_stage(self.task)
        with transaction(self.db):
            attempt = begin_attempt(self.db, self.task, stage, {
                "task_id": self.task, "stage_id": stage,
                "preparation": {"stages": [{"label": "🧪🚀", "counter": 2**80}]},
            }, 23)
            append_event(self.db, self.task, "ATTEMPT_OPENED", {"attempt_id": attempt}, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        opening = self.committed_attempts()[0]
        self.assertEqual(opening[0], attempt)
        encoded = opening[5]
        for label, damaged in (
            ("surrogate value", r',"fixture":[{"label":"\ud800"}]}'),
            ("surrogate key", r',"fixture":[{"\udfff":true}]}'),
        ):
            with self.subTest(case=label):
                broken = encoded[:-1] + damaged
                self.db.execute(
                    "UPDATE attempts SET binding_json = ? WHERE attempt_id = ?", (broken, attempt),
                )
                self.assert_resume_unchanged(self.resume_facts(), "invalid OPEN attempt binding")
                self.assertEqual(self.committed_attempts()[0][5], broken)

        # Equivalent valid Unicode, different escaping and object ordering.
        reordered = json.dumps(dict(reversed(list(json.loads(encoded).items()))), ensure_ascii=True)
        self.assertNotEqual(reordered, encoded)
        self.db.execute(
            "UPDATE attempts SET binding_json = ? WHERE attempt_id = ?", (reordered, attempt),
        )
        before = self.committed()
        attempts = self.committed_attempts()
        self.assertEqual(self.step(State.PREPARING, self.resume_facts()), before[0][1] + 1)
        after = self.committed()
        self.assertEqual(after[1][:-1], before[1])
        self.assertEqual(after[1][-1][:2], (before[1][-1][0] + 1, "STATE_CHANGED"))
        self.assertEqual(self.committed_attempts(), attempts)

    def test_attempt_opened_has_closed_metadata(self):
        before = self.committed()
        with transaction(self.db):
            for bad in ({}, {"attempt_id": "not-an-id"}, {"attempt_id": new_id(), "note": "text"}):
                with self.subTest(bad=bad), self.assertRaisesRegex(ContractError, "ATTEMPT_OPENED"):
                    append_event(self.db, self.task, "ATTEMPT_OPENED", bad, 20)
        self.assertEqual(self.committed(), before)

    def test_recovery_rejects_synthesized_or_conflicting_retry_fact(self):
        class MisleadingItems(UserDict):
            def items(self):
                return [*self.data.items(), ("retry_authorized", True)]

        class ContradictoryValue(UserDict):
            def items(self):
                return {**self.data, "retry_authorized": True}.items()

        self.verifying()
        self.step(State.RECOVERING)
        clean = {"reconciled": True, "approval_required": True, "approved": True}
        self.assert_transition_unchanged(
            State.PREPARING, MisleadingItems(clean), "synthesized recovery fact",
        )
        self.assert_transition_unchanged(
            State.PREPARING, ContradictoryValue({**clean, "retry_authorized": False}),
            "inconsistent recovery fact values",
        )
        self.assertEqual(
            self.step(State.PREPARING, UserDict({**clean, "retry_authorized": True})), 7,
        )

    def put_state_event(self, origin, target, version, seq):
        # A corruption fixture, not a way to invoke a real state transition.
        payload = canonical_json({"from": origin.value, "to": target.value, "version": version})
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO events(task_id, seq, kind, at_ms, payload_json) "
                "VALUES (?, ?, 'STATE_CHANGED', 60, ?)", (self.task, seq, payload),
            )
            self.db.execute(
                "UPDATE tasks SET state = ?, version = ?, updated_ms = 60 WHERE task_id = ?",
                (target.value, version, self.task),
            )

    def test_historical_recovery_exit_must_match_last_wait_chain_origin(self):
        self.verifying()
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        self.step(State.NEEDS_INPUT)
        self.step(State.RECOVERING)
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {}, 40)
        current_version = self.state()[1]
        next_seq = len(self.raw_history()) + 1
        self.assertIn(State.PLANNING, ALLOWED[State.RECOVERING])
        self.assertNotIn(State.PLANNING, ALLOWED[State.VERIFYING])
        self.put_state_event(State.RECOVERING, State.PLANNING, current_version + 1, next_seq)
        self.assertEqual(self.state()[:2], (State.PLANNING.value, current_version + 1))
        self.assertEqual([row[0] for row in self.raw_history()], list(range(1, next_seq + 1)))
        wrong = (ALLOWED[State.VERIFYING] - {State.REVIEW_REQUIRED}) | {State.PLANNING}
        with patch.dict(ALLOWED, {State.VERIFYING: wrong}):
            self.assert_replay_rejected(
                State.PREPARING, {"approval_required": True, "approved": True},
            )

    def test_mutating_public_graph_cannot_expand_journal_edges(self):
        self.assertNotIn(State.PREPARING, ALLOWED[State.CREATED])
        self.put_state_event(State.CREATED, State.PREPARING, 1, 2)
        with patch.dict(ALLOWED, {State.CREATED: ALLOWED[State.CREATED] | {State.PREPARING}}):
            self.assert_replay_rejected(
                State.RUNNING, {"approval_required": True, "approved": True},
            )

    def test_corrupted_persisted_owner_reconciliation_is_rejected_on_read(self):
        valid = {
            "owner_id": self.fence.owner_id,
            "generation": self.fence.generation,
            "expires_ms": 1011,
            "writers_stopped": True,
            "reconciled": True,
        }
        with transaction(self.db):
            append_event(self.db, self.task, "OWNER_RECONCILED", valid, 1012)
        self.assertEqual(history(self.db, self.task)[-1].payload, valid)
        for bad in (
            {**valid, "writers_stopped": 1},
            {**valid, "reconciled": False},
            {**valid, "unexpected": True},
        ):
            with self.subTest(bad=bad):
                self.db.execute(
                    "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2",
                    (canonical_json(bad), self.task),
                )
                before = self.committed()
                with self.assertRaisesRegex(ContractError, "owner reconciliation"):
                    history(self.db, self.task)
                with self.assertRaisesRegex(ContractError, "owner reconciliation"):
                    with transaction(self.db):
                        append_event(self.db, self.task, "CHECKPOINT", {}, 1013)
                self.assertEqual(self.committed(), before)

    def test_recovery_checks_all_mapping_key_projections(self):
        class ExtraKey(UserDict):
            def keys(self):
                return (*self.data.keys(), "next_stage_ready")

        class ExtraLength(UserDict):
            def __len__(self):
                return len(self.data) + 1

        class Unreadable(UserDict):
            def items(self):
                return self.data.items()

            def __getitem__(self, key):
                if key == "retry_authorized":
                    raise KeyError(key)
                return super().__getitem__(key)

        self.verifying()
        self.step(State.RECOVERING)
        facts = {
            "reconciled": True, "approval_required": True, "approved": True,
            "retry_authorized": True,
        }
        for wrong in (ExtraKey(facts), ExtraLength(facts), Unreadable(facts)):
            with self.subTest(mapping=type(wrong).__name__):
                self.assert_transition_unchanged(State.PREPARING, wrong, "recovery fact")
        self.assertEqual(self.step(State.PREPARING, MappingProxyType(facts)), 7)

    def test_recovery_checks_typed_nested_projections_and_preserves_equivalent_copies(self):
        class TwoProjections(UserDict):
            def __init__(self, index, pairs):
                super().__init__(index)
                self.pairs = pairs

            def items(self):
                return self.pairs.items()

        self.verifying()
        self.step(State.RECOVERING)
        proof = {
            "reconciled": True, "approval_required": True, "approved": True,
            "retry_authorized": True, "required_checks": ("unit", "lint"),
            "results": {"unit": CheckStatus.PASSED, "lint": CheckStatus.PASSED},
        }
        for actual, paired in (
            (CheckStatus.FAILED, CheckStatus.PASSED),
            (CheckStatus.PASSED, CheckStatus.FAILED),
            (CheckStatus.PASSED, CheckStatus.PASSED.value),
        ):
            with self.subTest(actual=actual, paired=paired):
                results = TwoProjections(
                    {"unit": actual, "lint": CheckStatus.PASSED},
                    {"unit": paired, "lint": CheckStatus.PASSED},
                )
                self.assert_transition_unchanged(
                    State.PREPARING, {**proof, "results": results}, "inconsistent recovery fact values",
                )
        for field, conflicting in (
            ("required_checks", ["lint", "unit"]),
            ("required_checks", ["unit"]),
            ("results", {"unit": CheckStatus.FAILED, "lint": CheckStatus.PASSED}),
        ):
            with self.subTest(field=field, conflicting=conflicting):
                forged = TwoProjections(proof, {**proof, field: conflicting})
                self.assert_transition_unchanged(
                    State.PREPARING, forged, "inconsistent recovery fact values",
                )
        equal = dict(reversed(list(proof.items())))
        equal["required_checks"] = list(proof["required_checks"])
        equal["results"] = MappingProxyType(dict(reversed(list(proof["results"].items()))))
        self.assertIsNot(equal["results"], proof["results"])
        self.assertIsNot(equal["required_checks"], proof["required_checks"])
        self.assertEqual(self.step(State.PREPARING, TwoProjections(proof, equal)), 7)

    def test_commit_failure_rolls_back_state_and_event_across_connections(self):
        # A deferred constraint in a TEMP fixture fails on COMMIT, not on INSERT.
        # The trigger runs only after STATE_CHANGED has been inserted.
        self.db.execute("CREATE TEMP TABLE commit_parent(id INTEGER PRIMARY KEY)")
        self.db.execute(
            "CREATE TEMP TABLE commit_child("
            "parent_id INTEGER REFERENCES commit_parent(id) DEFERRABLE INITIALLY DEFERRED)"
        )
        self.db.execute(
            "CREATE TEMP TRIGGER fail_commit AFTER INSERT ON events "
            "WHEN NEW.kind = 'STATE_CHANGED' BEGIN "
            "INSERT INTO commit_child(parent_id) VALUES (1); END"
        )
        before = self.committed()
        trace = []
        self.db.set_trace_callback(trace.append)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.step(State.ANALYZING)
        finally:
            self.db.set_trace_callback(None)
        self.assertIn("COMMIT", trace)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.committed(), before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM commit_child").fetchone()[0], 0)

    def test_completion_cannot_erase_contradictory_nested_evidence(self):
        class MisleadingResult(UserDict):
            def items(self):
                return {"unit": CheckStatus.PASSED}.items()

        self.verifying()
        facts = {
            "cancelled": False, "approval_required": True, "approved": True,
            "review_required": False, "writers_stopped": True, "frozen": True,
            "binding_current": True, "source_unchanged": True, "scope_valid": True,
            "protected_unchanged": True, "suite_valid": True, "replay_passed": True,
            "artifacts_valid": True, "all_stages_done": True, "required_checks": ("unit",),
            "results": {"unit": CheckStatus.PASSED},
        }
        before = self.committed()
        with self.assertRaises(ContractError):
            self.step(
                State.COMPLETED, {**facts, "results": MisleadingResult({"unit": CheckStatus.FAILED})},
            )
        self.assertEqual(self.committed(), before)
        self.assertEqual(self.step(State.COMPLETED, facts), 6)

    def test_create_task_does_not_hide_configuration_mapping_projections(self):
        class HiddenProfile(UserDict):
            def keys(self):
                return (*self.data.keys(), "profile")

        missing = new_id()
        before = self.committed()
        with self.assertRaises(ContractError):
            create_task(self.db, missing, "second", HiddenProfile({"route": "direct"}), 20)
        self.assertEqual(self.committed(), before)
        with closing(connect(self.path)) as observer:
            self.assertIsNone(observer.execute(
                "SELECT 1 FROM tasks WHERE task_id = ?", (missing,),
            ).fetchone())

    def test_journal_matrix_matches_w2_and_unchanged_a011_for_all_pairs(self):
        expected = {
            "CREATED": "ANALYZING PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "ANALYZING": "PLANNING PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "PLANNING": "APPROVAL_REQUIRED PREPARING PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "APPROVAL_REQUIRED": "PREPARING FAILED CANCELLED",
            "PREPARING": "RUNNING PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "RUNNING": "VERIFYING PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "VERIFYING": "PREPARING REVIEW_REQUIRED COMPLETED PAUSED NEEDS_INPUT RECOVERING FAILED CANCELLED",
            "REVIEW_REQUIRED": "PREPARING COMPLETED FAILED CANCELLED",
            "COMPLETED": "",
            "PAUSED": "RECOVERING FAILED CANCELLED",
            "NEEDS_INPUT": "RECOVERING FAILED CANCELLED",
            "RECOVERING": (
                "ANALYZING PLANNING PREPARING VERIFYING APPROVAL_REQUIRED "
                "REVIEW_REQUIRED PAUSED NEEDS_INPUT FAILED CANCELLED"
            ),
            "FAILED": "",
            "CANCELLED": "",
        }
        pairs = tuple(product(State, repeat=2))
        self.assertEqual(len(pairs), 196)
        self.assertEqual(len(journal_module._JOURNAL_EDGES), 62)
        for current, target in pairs:
            with self.subTest(current=current, target=target):
                allowed = target.name in expected[current.name].split()
                self.assertEqual((current, target) in journal_module._JOURNAL_EDGES, allowed)
                self.assertEqual(target in ALLOWED.get(current, ()), allowed)

    def test_preimport_public_graph_mutation_cannot_expand_journal_edges(self):
        healthy = new_id()
        create_task(self.db, healthy, "second", {}, 12)
        with transaction(self.db):
            leader = claim(self.db, healthy, new_id(), "chat-second", "work-second", 13, 1000)
        self.assertEqual(transition(self.db, leader, 0, State.ANALYZING, {}, 14), 1)
        self.put_state_event(State.CREATED, State.PREPARING, 1, 2)
        before = self.committed()

        # Keep the number of edges constant, and load an isolated new module;
        # do not reload the actual module that the other tests are using.
        name = "autopilot._a014_preimport_fixture"
        self.assertNotIn(name, sys.modules)
        spec = importlib.util.spec_from_file_location(name, journal_module.__file__)
        fresh = importlib.util.module_from_spec(spec)
        wrong = (ALLOWED[State.CREATED] - {State.ANALYZING}) | {State.PREPARING}
        self.assertEqual(len(wrong), len(ALLOWED[State.CREATED]))
        with (
            patch.dict(ALLOWED, {State.CREATED: wrong}),
            patch.dict(sys.modules, {name: fresh}),
            patch.object(sys, "dont_write_bytecode", True),
        ):
            spec.loader.exec_module(fresh)
            self.assertEqual(fresh.history(self.db, healthy)[-1].payload["to"], State.ANALYZING.value)
            with self.assertRaisesRegex(ContractError, "historical edge"):
                fresh.history(self.db, self.task)
            with self.assertRaisesRegex(ContractError, "historical edge"):
                with fresh.transaction(self.db):
                    fresh.append_event(self.db, self.task, "CHECKPOINT", {}, 61)
            with self.assertRaisesRegex(ContractError, "historical edge"):
                fresh.transition(
                    self.db, self.fence, 1, State.RUNNING,
                    {"approval_required": True, "approved": True}, 61,
                )
        self.assertNotIn(name, sys.modules)
        self.assertIn(State.ANALYZING, ALLOWED[State.CREATED])
        self.assertEqual(self.committed(), before)

    def test_invalid_nonstate_payload_blocks_all_public_journal_paths(self):
        with transaction(self.db):
            event = append_event(self.db, self.task, "CHECKPOINT", {"count": 1}, 13)
        self.assertEqual(event.seq, 2)
        bad_payloads = (
            ("broken syntax", "{"),
            ("not an object", "[]"),
            ("duplicate key", '{"count":1,"count":2}'),
            ("fraction", '{"count":1.0}'),
            ("constant", '{"count":NaN}'),
            ("unpaired surrogate value", r'{"nested":[{"note":"\ud800"}]}'),
            ("unpaired surrogate key", r'{"nested":[{"\udfff":1}]}'),
        )
        for label, raw in bad_payloads:
            with self.subTest(case=label):
                self.db.execute("PRAGMA ignore_check_constraints = ON")
                try:
                    self.db.execute(
                        "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2",
                        (raw, self.task),
                    )
                finally:
                    self.db.execute("PRAGMA ignore_check_constraints = OFF")
                before = self.committed()
                attempts = self.committed_attempts()
                with self.assertRaisesRegex(ContractError, "journal payload") as shown:
                    history(self.db, self.task)
                self.assertIsNone(shown.exception.__cause__)
                with self.assertRaisesRegex(ContractError, "journal payload") as appended:
                    with transaction(self.db):
                        append_event(self.db, self.task, "INDEXED", {}, 14)
                self.assertEqual(str(shown.exception), str(appended.exception))
                self.assertIsNone(appended.exception.__cause__)
                self.assert_transition_unchanged(State.ANALYZING, {}, "journal payload")
                self.assertEqual(self.committed(), before)
                self.assertEqual(self.committed_attempts(), attempts)

        # A valid surrogate pair means an astral scalar, not two invalid
        # lone surrogates. Textual order and escape spelling are not a gate.
        raw = r'{"z":[{"\ud83e\uddea":"\ud83d\ude80","counter":1208925819614629174706176}],"a":true}'
        payload = {"a": True, "z": [{"🧪": "🚀", "counter": 2**80}]}
        self.db.execute(
            "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2", (raw, self.task),
        )
        self.assertEqual(history(self.db, self.task)[1].payload, payload)
        before = self.committed()
        with transaction(self.db):
            added = append_event(self.db, self.task, "INDEXED", {"ok": True}, 14)
        after_append = self.committed()
        self.assertEqual(added.seq, 3)
        self.assertEqual(after_append, (
            before[0], before[1] + [(3, "INDEXED", 14, '{"ok":true}')],
        ))
        self.assertEqual(self.step(State.ANALYZING), 1)
        after_transition = self.committed()
        self.assertEqual(after_transition[1][:-1], after_append[1])
        self.assertEqual(after_transition[1][-1][:2], (4, "STATE_CHANGED"))
        self.assertEqual(after_transition[1][1][3], raw)
        self.assertEqual([event.kind for event in history(self.db, self.task)], [
            "CREATED", "CHECKPOINT", "INDEXED", "STATE_CHANGED",
        ])

    def test_recovery_checks_each_original_key_and_keeps_input_evidence(self):
        self.verifying()
        self.step(State.RECOVERING)
        clean = {
            "reconciled": True, "approval_required": True, "approved": True,
            "retry_authorized": True, "recovery_origin": State.VERIFYING,
        }
        for field, contrary in (
            ("reconciled", False), ("retry_authorized", False),
            ("recovery_origin", State.PLANNING),
        ):
            for alias in range(3):
                for unreadable in (False, True):
                    with self.subTest(field=field, alias=alias, unreadable=unreadable):
                        facts = AliasedProof(clean, field, alias, unreadable, contrary)
                        self.assert_transition_unchanged(State.PREPARING, facts, "recovery fact")
        positive = AliasedProof(clean, "retry_authorized")
        self.assertEqual(self.step(State.PREPARING, positive), 7)
        self.assertEqual(positive.reads, [1, 1, 1])
        self.assertEqual(positive.base, clean)

    def test_recovery_checks_each_original_nested_status_and_freezes_pair_on_yield(self):
        self.verifying()
        self.step(State.RECOVERING)
        clean = {
            "reconciled": True, "approval_required": True, "approved": True,
            "retry_authorized": True, "required_checks": ("unit",),
            "results": {"unit": CheckStatus.PASSED},
        }
        for alias in range(3):
            for actual, other in (
                (CheckStatus.PASSED, CheckStatus.FAILED), (CheckStatus.FAILED, CheckStatus.PASSED),
            ):
                with self.subTest(alias=alias, actual=actual, other=other):
                    statuses = AliasedProof({"unit": actual}, "unit", alias, False, other)
                    self.assert_transition_unchanged(
                        State.PREPARING, {**clean, "results": statuses}, "recovery fact",
                    )
            missing = AliasedProof({"unit": CheckStatus.PASSED}, "unit", alias, True)
            self.assert_transition_unchanged(
                State.PREPARING, {**clean, "results": missing}, "recovery fact",
            )

        class ReusedPair(UserDict):
            def items(self):
                for key, value in self.data.items():
                    if key == "results":
                        reusable = {"unit": CheckStatus.FAILED}
                        yield key, reusable
                        reusable["unit"] = CheckStatus.PASSED
                    else:
                        yield key, value

        self.assert_transition_unchanged(State.PREPARING, ReusedPair(clean), "recovery fact values")
        accepted = AliasedProof({"unit": CheckStatus.PASSED}, "unit")
        self.assertEqual(self.step(State.PREPARING, {**clean, "results": accepted}), 7)
        self.assertGreater(min(accepted.reads), 0)

    def test_resume_preparation_flag_cannot_authorize_verification(self):
        self.verifying()
        self.step(State.RECOVERING)
        claims = {"reconciled": True, "writers_stopped": True, "frozen": True}
        self.assert_transition_unchanged(
            State.VERIFYING, {**claims, "resume_existing_attempt": True}, "resume_existing_attempt",
        )
        self.assertEqual(self.step(State.VERIFYING, {**claims, "resume_existing_attempt": False}), 7)

    def test_metadata_policy_is_symmetric_on_write_replay_and_continuation(self):
        marker = "A014_REDACTED_FIXTURE"
        payload = {"outer": [{"prompt_text": marker}]}
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {"heartbeat": 1}, 13)
        healthy = self.raw_committed()
        with self.assertRaises(PolicyError) as direct:
            with transaction(self.db):
                append_event(self.db, self.task, "CHECKPOINT", payload, 14)
        self.assertEqual(self.raw_committed(), healthy)
        self.db.execute(
            "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2",
            (canonical_json(payload), self.task),
        )
        self.assertEqual(self.assert_bad_journal_rejected_by_all(
            PolicyError, "private content is not journal metadata", sensitive_marker=marker,
        ), str(direct.exception))

    def test_journal_requires_readable_sqlite_text_not_blob(self):
        self.assertEqual(self.db.execute("PRAGMA encoding").fetchone()[0], "UTF-8")
        payload = {"label": "Каталог 🧪"}
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", payload, 13)
        self.assertEqual(history(self.db, self.task)[1].payload, payload)
        good = self.raw_committed()
        # Coordinates refer to the raw observer's (source type, original bytes).
        fields = (
            ("events", "payload_json", "journal payload", b'{"bad":"\xff"}', good[1][1][5], 4),
            ("events", "kind", "journal event kind", b"CHECKPOINT\xff", good[1][1][2], 1),
            ("tasks", "state", "journal state", b"CREATED\xff", good[0][1], 0),
        )
        for table, field, reason, malformed, normal, offset in fields:
            where = "task_id = ? AND seq = 2" if table == "events" else "task_id = ?"
            for storage, raw in (("text", malformed), ("blob", normal)):
                with self.subTest(field=field, storage=storage):
                    self.db.execute("PRAGMA ignore_check_constraints = ON")
                    try:
                        expression = "CAST(? AS TEXT)" if storage == "text" else "?"
                        self.db.execute(
                            f"UPDATE {table} SET {field} = {expression} WHERE {where}", (raw, self.task),
                        )
                    finally:
                        self.db.execute("PRAGMA ignore_check_constraints = OFF")
                    snapshot = self.raw_committed()
                    row = snapshot[1][1] if table == "events" else snapshot[0]
                    self.assertEqual(row[offset:offset + 2], (storage, raw))
                    self.assert_bad_journal_rejected_by_all(ContractError, reason)
            self.db.execute(
                f"UPDATE {table} SET {field} = CAST(? AS TEXT) WHERE {where}", (normal, self.task),
            )
        self.assertEqual(self.raw_committed(), good)
        self.assertEqual(self.step(State.ANALYZING), 1)

    def test_unknown_stored_states_do_not_leak_test_marker(self):
        marker = "A014_UNKNOWN_STATE_PRIVATE_FIXTURE"
        self.db.execute("PRAGMA ignore_check_constraints = ON")
        try:
            self.db.execute(
                "UPDATE tasks SET state = ? WHERE task_id = ?", (marker, self.task),
            )
        finally:
            self.db.execute("PRAGMA ignore_check_constraints = OFF")
        self.assert_bad_journal_rejected_by_all(
            ContractError, "invalid state journal states", sensitive_marker=marker,
        )
        self.db.execute(
            "UPDATE tasks SET state = ? WHERE task_id = ?", (State.CREATED.value, self.task),
        )
        self.assertEqual(self.step(State.ANALYZING), 1)
        self.db.execute(
            "UPDATE events SET payload_json = ? WHERE task_id = ? AND seq = 2",
            (canonical_json({"from": State.CREATED.value, "to": marker, "version": 1}), self.task),
        )
        self.assert_bad_journal_rejected_by_all(
            ContractError, "invalid state journal states", State.PLANNING, sensitive_marker=marker,
        )

    def test_journal_cast_uses_actual_utf16_encoding_without_changing_text_factory(self):
        for encoding, codec in (("UTF-16le", "utf-16-le"), ("UTF-16be", "utf-16-be")):
            with self.subTest(encoding=encoding):
                path = self.path.parent / (codec + ".sqlite3")
                with closing(sqlite3.connect(path, isolation_level=None)) as db:
                    # Encoding is chosen before the first schema access. Use
                    # the real migrator with the same required durable settings.
                    db.execute(f"PRAGMA encoding = '{encoding}'")
                    db.row_factory = sqlite3.Row
                    db.execute("PRAGMA foreign_keys = ON")
                    db.execute("PRAGMA synchronous = FULL")
                    db.execute("PRAGMA busy_timeout = 5000")
                    migrate(db)
                    self.assertEqual(db.execute("PRAGMA encoding").fetchone()[0], encoding)
                    factory = db.text_factory
                    task = new_id()
                    create_task(db, task, "encoding", {}, 10)
                    with transaction(db):
                        fence = claim(db, task, new_id(), "encoding-chat", "encoding-work", 11, 1000)
                        payload = {"label": "Наука 🧪"}
                        append_event(db, task, "CHECKPOINT", payload, 12)
                    stored = db.execute(
                        "SELECT typeof(payload_json), CAST(payload_json AS BLOB) "
                        "FROM events WHERE task_id = ? AND seq = 2", (task,),
                    ).fetchone()
                    self.assertEqual(tuple(stored), ("text", canonical_json(payload).encode(codec)))
                    self.assertEqual(history(db, task)[-1].payload, payload)
                    self.assertEqual(transition(db, fence, 0, State.ANALYZING, {}, 13), 1)
                    self.assertIs(db.text_factory, factory)

    def test_sqlite_authorizer_error_does_not_become_invalid_document(self):
        def authorizer(action, arg1, arg2, database, source):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and arg1 == "events" else sqlite3.SQLITE_OK

        before = self.raw_committed()
        with closing(connect(self.path)) as restricted:
            restricted.set_authorizer(authorizer)
            with self.assertRaises(sqlite3.DatabaseError):
                history(restricted, self.task)
        self.assertEqual(self.raw_committed(), before)

    def test_resume_rejects_malformed_sqlite_text_and_blob_binding_or_identity(self):
        self.preparing()
        chosen, _ = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        original = self.raw_committed()
        healthy = original[2][0]
        for field, offset, damaged, reason in (
            ("binding_json", 11, b'{"value":"\xff"}', "invalid OPEN attempt binding"),
            ("attempt_id", 0, b"invalid\xff", "OPEN attempt ID"),
        ):
            clean_bytes = healthy[offset + 1]
            for storage, raw in (("text", damaged), ("blob", clean_bytes)):
                with self.subTest(field=field, storage=storage):
                    self.db.execute("PRAGMA ignore_check_constraints = ON")
                    try:
                        expression = "CAST(? AS TEXT)" if storage == "text" else "?"
                        self.db.execute(
                            f"UPDATE attempts SET {field} = {expression} WHERE task_id = ?",
                            (raw, self.task),
                        )
                    finally:
                        self.db.execute("PRAGMA ignore_check_constraints = OFF")
                    before = self.raw_committed()
                    self.assertEqual(before[2][0][offset:offset + 2], (storage, raw))
                    with self.assertRaisesRegex(ContractError, reason) as raised:
                        transition(self.db, self.fence, before[0][2], State.PREPARING, self.resume_facts(), 30)
                    self.assertIsNone(raised.exception.__cause__)
                    self.assertFalse(self.db.in_transaction)
                    self.assertEqual(self.raw_committed(), before)
            self.db.execute(
                f"UPDATE attempts SET {field} = CAST(? AS TEXT) WHERE task_id = ?",
                (clean_bytes, self.task),
            )
        self.assertEqual(self.raw_committed(), original)
        self.assertEqual(self.committed_attempts()[0][0], chosen)
        self.assertEqual(transition(
            self.db, self.fence, original[0][2], State.PREPARING, self.resume_facts(), 30,
        ), original[0][2] + 1)

    def test_resume_validates_lifecycle_time_at_both_boundaries_and_rejects_corruption(self):
        now = 30
        fixtures = (
            (0, None, "OPEN", True, None),
            (now, None, "OPEN", True, None),
            (now + 1, None, "OPEN", False, "start time"),
            (-1, None, "OPEN", False, "start time"),
            (0.5, None, "OPEN", False, "start time"),
            (now, now, "OPEN", False, "no end time"),
            (now, now, "FAILED", False, "exactly one OPEN attempt"),
        )
        for index, (start, end, status, allowed, reason) in enumerate(fixtures):
            with self.subTest(start=start, end=end, status=status):
                path = self.path.parent / f"timing-{index}.sqlite3"
                with closing(connect(path)) as db:
                    migrate(db)
                    task = new_id()
                    create_task(db, task, "timing", {}, 10)
                    with transaction(db):
                        fence = claim(db, task, new_id(), "timing-chat", "timing-work", 11, 1000)
                    with patch.multiple(self, db=db, path=path, task=task, fence=fence):
                        self.preparing()
                        attempt, _ = self.open_attempt(task, 23)
                        self.step(State.PAUSED)
                        self.step(State.RECOVERING)
                        artificial = type(start) is float
                        if artificial:
                            db.execute("PRAGMA ignore_check_constraints = ON")
                        try:
                            db.execute(
                                "UPDATE attempts SET started_ms = ?, ended_ms = ?, status = ? WHERE attempt_id = ?",
                                (start, end, status, attempt),
                            )
                        finally:
                            if artificial:
                                db.execute("PRAGMA ignore_check_constraints = OFF")
                        self.assertEqual(db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0)
                        observed = db.execute(
                            "SELECT typeof(started_ms), started_ms FROM attempts WHERE attempt_id = ?", (attempt,),
                        ).fetchone()
                        self.assertEqual(tuple(observed), ("real" if artificial else "integer", start))
                        before = self.raw_committed()
                        if allowed:
                            self.assertEqual(transition(
                                db, fence, before[0][2], State.PREPARING, self.resume_facts(), now,
                            ), before[0][2] + 1)
                            after = self.raw_committed()
                            self.assertEqual(after[1][:-1], before[1])
                            self.assertEqual(after[1][-1][2], b"STATE_CHANGED")
                            self.assertEqual(after[2], before[2])
                        else:
                            with self.assertRaisesRegex(ContractError, reason):
                                transition(db, fence, before[0][2], State.PREPARING, self.resume_facts(), now)
                            self.assertEqual(self.raw_committed(), before)

    def test_resume_counts_both_open_attempts_even_if_one_has_invalid_time(self):
        self.preparing()
        chosen, _ = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        second_stage, second = self.add_stage(self.task), new_id()
        now = 30
        # A015 would not create this second OPEN and must not be bypassed by
        # production code. This SQL row is a purpose-built damaged fixture.
        self.db.execute(
            "INSERT INTO attempts(attempt_id, task_id, stage_id, number, status, "
            "binding_json, started_ms, ended_ms) VALUES (?, ?, ?, 1, 'OPEN', ?, ?, NULL)",
            (second, self.task, second_stage, canonical_json({"attempt_id": second}), now + 1),
        )
        rows = self.db.execute(
            "SELECT attempt_id, started_ms FROM attempts WHERE task_id = ? AND status = 'OPEN'",
            (self.task,),
        )
        self.assertCountEqual([tuple(row) for row in rows], [(chosen, 23), (second, now + 1)])
        self.assert_resume_unchanged(self.resume_facts(), "exactly one OPEN attempt", now_ms=now)

    def test_recovery_rejects_unsupported_structure_before_visiting_nested_values(self):
        class NeverTraverse(Mapping):
            visits = 0

            def _visited(self):
                self.visits += 1
                raise AssertionError("an unsupported proof value was visited")

            def __len__(self):
                self._visited()

            def __iter__(self):
                self._visited()

            def __getitem__(self, key):
                self._visited()

        self.verifying()
        self.step(State.RECOVERING)
        good = {"reconciled": True, "retry_authorized": True, "approval_required": True, "approved": True}
        poison = NeverTraverse()
        deep = poison
        for _ in range(20):
            deep = {"nested": deep}
        for key, value in (
            ("unrecognized_field", deep),
            ("reconciled", poison),
            ("recovery_origin", poison),
            ("required_checks", (poison,)),
            ("results", {"unit": poison}),
        ):
            with self.subTest(field=key):
                self.assert_transition_unchanged(
                    State.PREPARING, {**good, key: value}, "recovery fact",
                )
                self.assertEqual(poison.visits, 0)
        self.assertEqual(self.step(State.PREPARING, {
            **good, "required_checks": ("unit",), "results": {"unit": CheckStatus.PASSED},
        }), 7)

    def test_completed_dml_is_equivalent_with_count_changes_off_and_on(self):
        for enabled in (0, 1):
            with self.subTest(count_changes=enabled):
                path = self.path.parent / f"counts-{enabled}.sqlite3"
                with closing(connect(path)) as writer:
                    migrate(writer)
                    writer.execute(f"PRAGMA count_changes = {enabled}")
                    self.assertEqual(writer.execute("PRAGMA count_changes").fetchone()[0], enabled)
                    task = new_id()
                    create_task(writer, task, "counts", {}, 10)
                    with transaction(writer):
                        fence = claim(writer, task, new_id(), "counts-chat", "counts-work", 11, 1000)
                    with closing(connect(path)) as observer:
                        self.assertEqual([e.kind for e in history(observer, task)], ["CREATED"])
                        with transaction(writer):
                            event = append_event(writer, task, "CHECKPOINT", {"phase": "ready"}, 12)
                            self.assertEqual(event.seq, 2)
                            self.assertEqual(
                                [e.kind for e in history(observer, task)], ["CREATED"],
                            )
                        self.assertEqual(transition(writer, fence, 0, State.ANALYZING, {}, 13), 1)
                        before = history(observer, task)
                        self.assertEqual([e.seq for e in before], [1, 2, 3])
                        self.assertEqual([e.kind for e in before], [
                            "CREATED", "CHECKPOINT", "STATE_CHANGED",
                        ])
                        self.assertEqual(before[2].payload, {
                            "from": State.CREATED.value, "to": State.ANALYZING.value, "version": 1,
                        })
                        with self.assertRaisesRegex(ConflictError, "not created"):
                            create_task(writer, task, "duplicate", {}, 14)
                        writer.execute(
                            "CREATE TEMP TRIGGER ignore_required_event BEFORE INSERT ON events "
                            "WHEN NEW.kind IN ('IGNORED', 'CREATED', 'STATE_CHANGED') "
                            "BEGIN SELECT RAISE(IGNORE); END"
                        )
                        new_task = new_id()
                        with self.assertRaisesRegex(ConflictError, "journal insert was ignored"):
                            create_task(writer, new_task, "counts", {}, 15)
                        self.assertIsNone(observer.execute(
                            "SELECT 1 FROM tasks WHERE task_id = ?", (new_task,),
                        ).fetchone())
                        self.assertEqual(history(observer, new_task), [])
                        with self.assertRaisesRegex(ConflictError, "journal insert was ignored"):
                            with transaction(writer):
                                append_event(writer, task, "IGNORED", {}, 16)
                        with self.assertRaisesRegex(ConflictError, "journal insert was ignored"):
                            transition(writer, fence, 1, State.PLANNING, {}, 17)
                        self.assertEqual(history(observer, task), before)
                        self.assertEqual(tuple(observer.execute(
                            "SELECT state, version, updated_ms FROM tasks WHERE task_id = ?", (task,),
                        ).fetchone()), (State.ANALYZING.value, 1, 13))
                        self.assertEqual(writer.execute("PRAGMA count_changes").fetchone()[0], enabled)
                    with closing(connect(path)) as reopened:
                        self.assertEqual(history(reopened, task), before)
                    self.assertFalse(writer.in_transaction)

    def put_legacy_wide_checkpoint(self, count):
        # A v1 fixture in the unbounded-era canonical spelling, constructed
        # without asking the candidate encoder to validate its own test input.
        raw = json.dumps({"samples": [0] * count}, separators=(",", ":"), sort_keys=True)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO events(task_id, seq, kind, at_ms, payload_json) "
                "VALUES (?, 2, 'CHECKPOINT', 13, ?)", (self.task, raw),
            )
        return raw.encode("utf-8")

    def test_reopened_v1_wide_checkpoint_survives_history_and_continuation(self):
        count = 44000
        raw = self.put_legacy_wide_checkpoint(count)
        before = self.raw_committed()
        self.assertEqual(before[1][1][4:], ("text", raw))
        with closing(connect(self.path)) as reopened:
            self.assertEqual(reopened.execute("PRAGMA user_version").fetchone()[0], 1)
            events = history(reopened, self.task)
            self.assertEqual([event.kind for event in events], ["CREATED", "CHECKPOINT"])
            self.assertEqual(events[1].payload, {"samples": [0] * count})
            with transaction(reopened):
                extra = append_event(reopened, self.task, "INDEXED", {"count": count}, 14)
                self.assertEqual(self.raw_committed(), before)
            after_append = self.raw_committed()
            self.assertEqual(after_append[0], before[0])
            self.assertEqual(after_append[1][:-1], before[1])
            self.assertEqual(after_append[1][-1][:3], (3, "text", b"INDEXED"))
            self.assertEqual(extra.seq, 3)
            self.assertEqual(transition(reopened, self.fence, 0, State.ANALYZING, {}, 15), 1)
        with closing(connect(self.path)) as verified:
            after = history(verified, self.task)
            self.assertEqual(after[:2], events)
            self.assertEqual([item.kind for item in after[2:]], ["INDEXED", "STATE_CHANGED"])
        final = self.raw_committed()
        self.assertEqual(final[1][:-1], after_append[1])
        self.assertEqual(final[1][1][4:], ("text", raw))
        self.assertEqual(final[2], before[2])

    def test_native_writer_accepts_wide_builtin_checkpoint_with_exact_bytes(self):
        payload = {"samples": [0] * 50000}
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        with transaction(self.db):
            written = append_event(self.db, self.task, "CHECKPOINT", payload, 13)
        self.assertEqual(written.payload, payload)
        self.assertEqual(self.raw_committed()[1][1][4:], ("text", raw))
        with closing(connect(self.path)) as reopened:
            self.assertEqual(history(reopened, self.task)[1], written)

    def test_v1_checkpoint_outside_builtin_work_domain_is_not_rewritten_or_skipped(self):
        # Just outside A009's finite R7 limit for this particular built-in
        # shape, not an asserted byte-size limit for all historical documents.
        count = 131070
        raw = self.put_legacy_wide_checkpoint(count)
        before = self.raw_committed()
        self.assertEqual(before[1][1][4:], ("text", raw))
        with closing(connect(self.path)) as reopened, patch.object(self, "db", reopened):
            self.assert_bad_journal_rejected_by_all(
                ContractError, "journal payload outside the supported canonical value or work domain",
            )
        self.assertEqual(self.raw_committed(), before)

    def assert_reopened_bad_saved_preparation_resume(self):
        before = self.raw_committed()
        self.assertEqual(before[0][1], State.PREPARING.value.encode("utf-8"))
        self.assertEqual([entry[0] for entry in before[1]], list(range(1, len(before[1]) + 1)))
        versions = [json.loads(entry[5])["version"] for entry in before[1] if entry[2] == b"STATE_CHANGED"]
        self.assertEqual(versions, list(range(1, before[0][2] + 1)))
        with closing(connect(self.path)) as reopened, patch.object(self, "db", reopened):
            self.assert_bad_journal_rejected_by_all(
                ContractError, "state journal preparation resume lacks a stable prior opening",
                target=State.RUNNING, facts={"approval_required": True, "approved": True}, now_ms=61,
            )
        self.assertEqual(self.raw_committed(), before)

    def test_saved_preparation_resume_without_prior_opening_is_rejected(self):
        self.preparing()
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {"paused": True}, 25)
        self.assertEqual(self.committed_attempts(), [])
        self.put_state_event(
            State.RECOVERING, State.PREPARING, self.state()[1] + 1, len(self.raw_history()) + 1,
        )
        self.assert_reopened_bad_saved_preparation_resume()

    def test_saved_preparation_resume_after_replacement_in_wait_is_rejected(self):
        self.preparing()
        old, stage = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        self.step(State.NEEDS_INPUT)
        with transaction(self.db):
            finish_attempt(self.db, old, "CANCELLED", 26)
            append_event(self.db, self.task, "ATTEMPT_CLOSED", {"attempt_id": old}, 26)
        replacement, _ = self.open_attempt(self.task, 27, stage=stage)
        self.assertNotEqual(replacement, old)
        self.step(State.RECOVERING)
        self.put_state_event(
            State.RECOVERING, State.PREPARING, self.state()[1] + 1, len(self.raw_history()) + 1,
        )
        self.assert_reopened_bad_saved_preparation_resume()

    def test_saved_valid_preparation_resume_remains_readable_after_attempt_closes(self):
        self.preparing()
        attempt, _ = self.open_attempt(self.task, 23)
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        self.step(State.NEEDS_INPUT)
        with transaction(self.db):
            append_event(self.db, self.task, "CHECKPOINT", {"paused": True}, 26)
        self.step(State.RECOVERING)
        self.assertEqual(self.step(State.PREPARING, self.resume_facts()), 8)
        with transaction(self.db):
            finish_attempt(self.db, attempt, "SUCCEEDED", 30)
            append_event(self.db, self.task, "ATTEMPT_CLOSED", {"attempt_id": attempt}, 30)
        [row] = self.committed_attempts()
        self.assertEqual((row[0], row[4], row[7]), (attempt, "SUCCEEDED", 30))
        before = self.raw_committed()
        with closing(connect(self.path)) as reopened:
            events = history(reopened, self.task)
            self.assertEqual(events[-2].payload, {
                "from": State.RECOVERING.value, "to": State.PREPARING.value, "version": 8,
            })
            self.assertEqual(events[-1].kind, "ATTEMPT_CLOSED")
            with transaction(reopened):
                added = append_event(reopened, self.task, "INDEXED", {}, 31)
            self.assertEqual(added.seq, events[-1].seq + 1)
            self.assertEqual(transition(reopened, self.fence, 8, State.PAUSED, {}, 32), 9)
        after = self.raw_committed()
        self.assertEqual(after[1][:-2], before[1])
        self.assertEqual(after[2], before[2])

    def test_saved_retry_from_verifying_is_a_new_preparation_not_resume(self):
        self.verifying()
        self.step(State.PAUSED)
        self.step(State.RECOVERING)
        facts = {
            "reconciled": True, "retry_authorized": True, "approval_required": True, "approved": True,
        }
        version = self.step(State.PREPARING, facts)
        self.assertEqual(self.committed_attempts(), [])
        with closing(connect(self.path)) as reopened:
            events = history(reopened, self.task)
            self.assertEqual(events[-1].payload, {
                "from": State.RECOVERING.value, "to": State.PREPARING.value, "version": version,
            })
            self.assertFalse(any(event.kind == "ATTEMPT_OPENED" for event in events))
            self.assertEqual(transition(
                reopened, self.fence, version, State.PAUSED, {}, 40,
            ), version + 1)

    def r349_rows(self, db):
        """Compare every v1 row, including its SQLite storage classes."""
        snapshot = {}
        for table in (
            "tasks", "stages", "attempts", "events", "budgets", "requests",
            "owners", "artifacts", "decisions",
        ):
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            self.assertTrue(columns)
            types = ", ".join(f'typeof("{name}")' for name in columns)
            snapshot[table] = tuple(tuple(row) for row in db.execute(
                f'SELECT rowid, *, {types} FROM "{table}" ORDER BY rowid'
            ))
        return snapshot

    @contextmanager
    def r349_database(self):
        """Give each case a fresh writer and observer; close both before reopen."""
        path = self.path.with_name(f"case-{new_id()}.sqlite3")
        task, owner = " TaSk e\u0301 ", " Владелец Ω "
        with closing(connect(path)) as db, closing(connect(path)) as observer:
            migrate(db)
            create_task(db, task, "journal-case", {}, 10)
            with transaction(db):
                fence = claim(db, task, owner, "chat", "work", 11, 1000)
            with patch.multiple(self, path=path, db=db, task=task, fence=fence):
                yield observer
                self.assertFalse(db.in_transaction)
                expected = self.r349_rows(observer)
                self.assertEqual(self.r349_rows(db), expected)
        with closing(connect(path)) as reopened:
            self.assertEqual(self.r349_rows(reopened), expected)

    def r349_related_rows(self, attempt):
        # Nonempty unrelated tables make a partial rollback observable.
        with transaction(self.db):
            self.db.execute("INSERT INTO budgets VALUES (?, 'tool_calls', 5, 2)", (self.task,))
            self.db.execute(
                "INSERT INTO requests VALUES (?, ?, 'inspect', ?, 'ACKNOWLEDGED', ?, 23, 23)",
                (new_id(), attempt, "a" * 64, "b" * 64),
            )
            self.db.execute(
                "INSERT INTO artifacts VALUES (?, 'result', ?, 'result.json')", (attempt, "b" * 64),
            )
            self.db.execute(
                "INSERT INTO decisions VALUES (?, ?, 'approval', ?, 'approved', 21)",
                (self.task, new_id(), "c" * 64),
            )
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def r349_assert_change(self, observer, before, source, target, version, now):
        after = self.r349_rows(observer)
        for table in before.keys() - {"tasks", "events"}:
            self.assertEqual(after[table], before[table], table)
        self.assertEqual(self.state(), (target.value, version, now))
        self.assertEqual(after["events"][:-1], before["events"])
        self.assertEqual(history(observer, self.task)[-1], Event(
            self.task, len(before["events"]) + 1, "STATE_CHANGED", now,
            {"from": source.value, "to": target.value, "version": version},
        ))

    def r349_next_preparation(self, through_wait, grant):
        self.preparing()
        old, stage = self.open_attempt(self.task, 23)
        self.r349_related_rows(old)
        self.step(State.RUNNING, {"approval_required": False})
        self.step(State.VERIFYING, {"writers_stopped": True, "frozen": True})
        facts = {"approval_required": False, grant: True}
        if through_wait:
            self.step(State.PAUSED)
            self.step(State.RECOVERING)
            self.step(State.NEEDS_INPUT)
            self.step(State.RECOVERING)
            facts.update(reconciled=True, recovery_origin=State.VERIFYING)
        # Entering a new preparation is legal even before its attempt exists.
        version = self.step(State.PREPARING, facts)
        self.assertEqual(self.state()[:2], ("PREPARING", version))
        events = history(self.db, self.task)
        self.assertEqual(events[-1].payload, {
            "from": "RECOVERING" if through_wait else "VERIFYING",
            "to": "PREPARING", "version": version,
        })
        self.assertEqual([e.payload for e in events if e.kind == "ATTEMPT_OPENED"], [
            {"attempt_id": old},
        ])
        return old, stage

    def r349_close(self, attempt, status, now):
        with transaction(self.db):
            finish_attempt(self.db, attempt, status, now)
            append_event(self.db, self.task, "ATTEMPT_CLOSED", {"attempt_id": attempt}, now)

    def test_r349_live_resume_cannot_reuse_an_earlier_preparation_opening(self):
        for wait, grant in product((False, True), ("retry_authorized", "next_stage_ready")):
            with self.subTest(wait=wait, grant=grant), self.r349_database() as observer:
                old, stage = self.r349_next_preparation(wait, grant)
                self.step(State.PAUSED)
                version = self.step(State.RECOVERING)
                [row] = self.committed_attempts()
                self.assertEqual(row[:5], (old, self.task, stage, 1, "OPEN"))
                self.assertEqual(row[6:], (23, None))
                self.assertEqual(json.loads(row[5]), {
                    "attempt_id": old, "task_id": self.task, "stage_id": stage,
                    "preparation": {"revision": 1},
                })
                self.assertIsNone(assert_fence(observer, self.fence, 50))
                before = self.r349_rows(observer)
                with self.assertRaisesRegex(ContractError, "same OPEN attempt"):
                    transition(self.db, self.fence, version, State.PREPARING, self.resume_facts(), 50)
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(self.r349_rows(observer), before)
                self.assertEqual(history(observer, self.task)[-1].payload["to"], "RECOVERING")

    def test_r349b_live_resume_cannot_reuse_a_replayed_opening(self):
        for replay in (False, True):
            with self.subTest(replayed_opening=replay), self.r349_database() as observer:
                old, stage = self.r349_next_preparation(False, "retry_authorized")
                [attempt] = self.committed_attempts()
                self.assertEqual(attempt[:5], (old, self.task, stage, 1, "OPEN"))
                if replay:
                    with transaction(self.db):
                        append_event(self.db, self.task, "ATTEMPT_OPENED", {"attempt_id": old}, 40)
                self.assertEqual(self.committed_attempts(), [attempt])
                self.assertEqual(
                    [e.payload["attempt_id"] for e in history(observer, self.task)
                     if e.kind == "ATTEMPT_OPENED"],
                    [old, old] if replay else [old],
                )
                self.step(State.PAUSED)
                version = self.step(State.RECOVERING)
                self.assertIsNone(assert_fence(observer, self.fence, 50))
                before = self.r349_rows(observer)
                before_history = history(observer, self.task)
                with self.assertRaisesRegex(ContractError, "same OPEN attempt"):
                    transition(self.db, self.fence, version, State.PREPARING, self.resume_facts(), 50)
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(self.state()[:2], (State.RECOVERING.value, version))
                self.assertEqual(self.r349_rows(self.db), before)
                self.assertEqual(self.r349_rows(observer), before)
                self.assertEqual(history(observer, self.task), before_history)

    def test_r349b_replay_cannot_replace_the_genuine_current_opening(self):
        with self.r349_database() as observer:
            old, stage = self.r349_next_preparation(False, "retry_authorized")
            self.r349_close(old, "FAILED", self.state()[2])
            chosen, _ = self.open_attempt(self.task, 23, stage=stage)
            self.assertNotEqual(chosen, old)
            with transaction(self.db):
                append_event(self.db, self.task, "ATTEMPT_OPENED", {"attempt_id": old}, 40)
            self.assertEqual(
                [e.payload["attempt_id"] for e in history(observer, self.task)
                 if e.kind == "ATTEMPT_OPENED"],
                [old, chosen, old],
            )
            self.step(State.PAUSED)
            version = self.step(State.RECOVERING)
            self.assertEqual(
                [row[0] for row in self.committed_attempts() if row[4] == "OPEN"], [chosen],
            )
            before = self.r349_rows(observer)
            self.assertEqual(
                transition(self.db, self.fence, version, State.PREPARING, self.resume_facts(), 50),
                version + 1,
            )
            self.r349_assert_change(observer, before, State.RECOVERING, State.PREPARING, version + 1, 50)

    def test_r349_saved_resume_cannot_reuse_an_earlier_preparation_opening(self):
        for wait, grant, closed in product(
            (False, True), ("retry_authorized", "next_stage_ready"), (False, True),
        ):
            with self.subTest(wait=wait, grant=grant, closed=closed), self.r349_database() as observer:
                old, _ = self.r349_next_preparation(wait, grant)
                self.step(State.PAUSED)
                version = self.step(State.RECOVERING)
                if closed:
                    self.r349_close(old, "SUCCEEDED", 50)
                seq = len(self.raw_history()) + 1
                self.put_state_event(State.RECOVERING, State.PREPARING, version + 1, seq)
                self.assertEqual(self.state(), ("PREPARING", version + 1, 60))
                rows = self.raw_history()
                self.assertEqual([row[0] for row in rows], list(range(1, seq + 1)))
                self.assertEqual(
                    [json.loads(row[3])["version"] for row in rows if row[1] == "STATE_CHANGED"],
                    list(range(1, version + 2)),
                )
                self.assertIsNone(assert_fence(observer, self.fence, 61))
                before = self.r349_rows(observer)
                for operation in ("history", "append_event", "transition"):
                    with self.subTest(operation=operation):
                        with self.assertRaisesRegex(ContractError, "stable prior opening"):
                            if operation == "history":
                                history(self.db, self.task)
                            elif operation == "append_event":
                                with transaction(self.db):
                                    append_event(self.db, self.task, "CHECKPOINT", {}, 61)
                            else:
                                transition(
                                    self.db, self.fence, version + 1, State.RUNNING,
                                    {"approval_required": False}, 61,
                                )
                        self.assertFalse(self.db.in_transaction)
                        self.assertEqual(self.r349_rows(observer), before)

    def test_r349_new_opening_survives_two_interruptions_and_late_close(self):
        for wait, grant in product((False, True), ("retry_authorized", "next_stage_ready")):
            with self.subTest(wait=wait, grant=grant):
                with self.r349_database() as observer:
                    old, stage = self.r349_next_preparation(wait, grant)
                    retry = grant == "retry_authorized"
                    self.r349_close(old, "FAILED" if retry else "SUCCEEDED", self.state()[2])
                    # Equal opening times: event order, not clock order, identifies the phase.
                    chosen, _ = self.open_attempt(self.task, 23, stage=stage if retry else None)
                    self.assertNotEqual(chosen, old)
                    for hold in (State.PAUSED, State.NEEDS_INPUT):
                        self.step(hold)
                        version = self.step(State.RECOVERING)
                        before = self.r349_rows(observer)
                        self.assertEqual(self.step(State.PREPARING, self.resume_facts()), version + 1)
                        self.r349_assert_change(
                            observer, before, State.RECOVERING, State.PREPARING, version + 1, 20 + version,
                        )
                        self.assertEqual(
                            [r[0] for r in self.committed_attempts() if r[4] == "OPEN"], [chosen],
                        )
                    self.r349_close(chosen, "SUCCEEDED", 60)
                    saved = history(observer, self.task)
                    self.assertEqual([e.payload["attempt_id"] for e in saved if e.kind == "ATTEMPT_OPENED"],
                                     [old, chosen])
                    self.assertEqual(saved[-1].payload, {"attempt_id": chosen})
                    path, task = self.path, self.task
                with closing(connect(path)) as reopened:
                    self.assertEqual(history(reopened, task), saved)

    def r349_stage_fixture(self, attempt, stage, include_stage):
        self.preparing()
        binding = {"attempt_id": attempt, "task_id": self.task}
        if include_stage:
            binding["stage_id"] = stage
        encoded = canonical_json(binding)
        # v1's composite FK permits this old row even when A015 would not write it.
        with transaction(self.db):
            self.db.execute("INSERT INTO stages VALUES (?, ?, '{}')", (self.task, stage))
            self.db.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, 1, 'OPEN', ?, 23, NULL)",
                (attempt, self.task, stage, encoded),
            )
            append_event(self.db, self.task, "ATTEMPT_OPENED", {"attempt_id": attempt}, 23)
        self.r349_related_rows(attempt)
        self.step(State.PAUSED)
        version = self.step(State.RECOVERING)
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.committed_attempts(), [
            (attempt, self.task, stage, 1, "OPEN", encoded, 23, None),
        ])
        self.assertEqual(history(self.db, self.task)[-3].payload, {"attempt_id": attempt})
        self.assertIsNone(assert_fence(self.db, self.fence, 30))
        return version

    def test_r349_empty_stage_id_blocks_resume_with_or_without_binding_key(self):
        for included in (False, True):
            with self.subTest(included=included), self.r349_database() as observer:
                attempt = new_id()
                version = self.r349_stage_fixture(attempt, "", included)
                before = self.r349_rows(observer)
                with self.assertRaisesRegex(ContractError, "stage ID must be nonempty") as raised:
                    transition(self.db, self.fence, version, State.PREPARING, self.resume_facts(), 30)
                self.assertIs(type(raised.exception), ContractError)
                self.assertIsNone(raised.exception.__cause__)
                diagnostic = "".join(traceback.format_exception(raised.exception))
                self.assertNotIn(attempt, diagnostic)
                self.assertNotIn(self.task, diagnostic)
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(self.r349_rows(observer), before)

    def test_r349_opaque_stage_id_allows_resume_with_or_without_binding_key(self):
        for included, stage in product((False, True), ("  ", " Étape e\u0301 Ω ")):
            with self.subTest(included=included, stage=stage), self.r349_database() as observer:
                version = self.r349_stage_fixture(new_id(), stage, included)
                before = self.r349_rows(observer)
                self.assertEqual(transition(
                    self.db, self.fence, version, State.PREPARING, self.resume_facts(), 30,
                ), version + 1)
                self.r349_assert_change(observer, before, State.RECOVERING, State.PREPARING, version + 1, 30)

    def r349_fence_consumers(self, scenario):
        class PlainText(str):
            """No custom string behavior."""

        for field, wrapper in product(("task_id", "owner_id"), (str, PlainText, ProjectionKey)):
            initial = None
            for consumer in (assert_fence, transition):
                with self.subTest(
                    scenario=scenario, field=field, wrapper=wrapper.__name__, consumer=consumer.__name__,
                ), self.r349_database() as observer:
                    # Reacquire with the same IDs to isolate stale generation from identity.
                    with transaction(self.db):
                        release(self.db, self.fence, 12)
                        active = claim(self.db, self.task, self.fence.owner_id, "chat", "work", 13, 30)
                    self.assertEqual(active.generation, self.fence.generation + 1)
                    reference = {
                        "current": active,
                        "foreign-task": replace(active, task_id=active.task_id + "!"),
                        "foreign-owner": replace(active, owner_id=active.owner_id + "!"),
                        "stale": self.fence,
                        "deadline": active,
                    }[scenario]
                    supplied = replace(reference, **{field: wrapper(getattr(reference, field))})
                    now = 43 if scenario == "deadline" else 42
                    before = self.r349_rows(observer)
                    if initial is None:
                        initial = before
                    self.assertEqual(before, initial)

                    def consume():
                        if consumer is assert_fence:
                            return assert_fence(self.db, supplied, now)
                        return transition(self.db, supplied, 0, State.ANALYZING, {}, now)

                    if scenario == "current" and consumer is transition:
                        self.assertEqual(consume(), 1)
                        self.r349_assert_change(observer, before, State.CREATED, State.ANALYZING, 1, now)
                    else:
                        if scenario == "current":
                            self.assertIsNone(consume())
                        else:
                            with self.assertRaises(ConflictError):
                                consume()
                        self.assertEqual(self.r349_rows(observer), before)
                    self.assertIs(type(supplied.task_id), str)
                    self.assertIs(type(supplied.owner_id), str)
                    self.assertEqual(supplied, reference)

    def test_f1_equivalent_fence_authorizes_both_consumers_on_separate_databases(self):
        self.r349_fence_consumers("current")

    def test_f1_both_consumers_reject_foreign_stale_and_exactly_expired_fences(self):
        for scenario in ("foreign-task", "foreign-owner", "stale", "deadline"):
            self.r349_fence_consumers(scenario)

    def race(self, operation):
        # Make each connection in its own thread. Never wait on the barrier
        # while holding a write reservation, and use no timing assumptions.
        gate = Barrier(2, timeout=10)

        def worker(n):
            with closing(connect(self.path)) as db:
                gate.wait()
                return operation(db, n)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker, (1, 2)))

    def test_concurrent_transitions_have_one_winner(self):
        def change(db, n):
            try:
                return transition(db, self.fence, 0, State.ANALYZING, {}, 12 + n)
            except ConflictError:
                return "conflict"

        self.assertCountEqual(self.race(change), [1, "conflict"])
        events = history(self.db, self.task)
        self.assertEqual([e.kind for e in events], ["CREATED", "STATE_CHANGED"])
        self.assertEqual(self.state(), (State.ANALYZING.value, 1, events[-1].at_ms))

    def test_concurrent_appends_allocate_distinct_contiguous_sequences(self):
        def add(db, n):
            with transaction(db):
                return append_event(db, self.task, "COUNT", {"n": n}, 12)

        events = self.race(add)
        self.assertCountEqual([e.seq for e in events], [2, 3])
        self.assertEqual(history(self.db, self.task)[1:], sorted(events, key=lambda e: e.seq))


if __name__ == "__main__":
    unittest.main()
