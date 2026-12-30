"""A020 offline integration regressions; exercise real Core and W2 modules."""

from collections.abc import Mapping
from contextlib import closing
import importlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import traceback
from types import MappingProxyType
import unittest
from unittest.mock import patch


NOW = 1_800_000_000_000


class InputViews(Mapping):
    """Fixed fixture projections for rejecting inconsistent offline inputs."""

    def __init__(self, values, *, items=None, iterated=None, keys=None, size=None):
        self._values = dict(values)
        self._items = tuple(self._values.items() if items is None else items)
        self._iterated = tuple(self._values if iterated is None else iterated)
        self._keys = tuple(self._values if keys is None else keys)
        self._size = len(self._values) if size is None else size

    def __getitem__(self, key):
        return self._values[key]

    def __iter__(self):
        return iter(self._iterated)

    def __len__(self):
        return self._size

    def keys(self):
        return self._keys

    def items(self):
        return self._items


class IdentityViews(Mapping):
    """Fixed offline fixture that retains three distinct objects of one key."""

    projections = ("iteration", "keys", "items")

    def __init__(self, values, field, *, origin=None, conflict=None, read_error=False):
        self._values = dict(values)
        self._field = field
        self._origins = tuple(bytearray(field, "utf-8").decode() for _ in self.projections)
        if len({id(key) for key in self._origins}) != len(self.projections):
            raise AssertionError("fixture requires separate objects of the same key text")
        self._fault = origin
        self._conflict = conflict
        self._read_error = read_error

    def _keys_for(self, projection, names):
        return tuple(self._origins[projection] if name == self._field else name for name in names)

    @staticmethod
    def _fresh(value):
        return value.copy() if type(value) in (dict, list) else value

    def __getitem__(self, key):
        for origin, declared in zip(self.projections, self._origins):
            if key is declared:
                if origin == self._fault:
                    if self._read_error:
                        raise OSError("offline fixture could not read the declared key")
                    return self._fresh(self._conflict)
                return self._fresh(self._values[self._field])
        return self._fresh(self._values[key])

    def __iter__(self):
        return iter(self._keys_for(0, self._values))

    def __len__(self):
        return len(self._values)

    def keys(self):
        return self._keys_for(1, reversed(self._values))

    def items(self):
        names = tuple(self._values)
        names = names[1:] + names[:1]
        return tuple(zip(self._keys_for(2, names), (self._fresh(self._values[name]) for name in names)))


class StoredListOrder(list):
    def __iter__(self):
        return iter(list.__getitem__(self, slice(None, None, -1)))


class StoredTupleOrder(tuple):
    def __iter__(self):
        return iter(tuple.__getitem__(self, slice(None, None, -1)))


class MovingValue(Mapping):
    """Fixed fixture with a changed value between two observations."""

    def __init__(self, change):
        self._change = change
        self._sample = [1]

    def __iter__(self):
        return iter(("sample", "marker"))

    def __len__(self):
        return 2

    def __getitem__(self, key):
        if key == "sample":
            if self._change == "indexed":
                self._sample[:] = [2]
            return self._sample
        if key == "marker":
            return True
        raise KeyError(key)

    def items(self):
        self._sample[:] = [1]
        yield "sample", self._sample
        if self._change == "next_pair":
            self._sample[:] = [2]
        yield "marker", True


class NeverAdaptText(str):
    """Harmless hook canary: no hook returns an alternative SQL value."""

    def __new__(cls, value):
        text = super().__new__(cls, value)
        text.hook_calls = []
        return text

    def _unexpected(self, hook):
        self.hook_calls.append(hook)
        raise AssertionError("storage must not call a caller-provided text hook")

    def __conform__(self, protocol):
        self._unexpected("adapt")

    def encode(self, *args, **kwargs):
        self._unexpected("encode")

    def __str__(self):
        self._unexpected("str")

    def __eq__(self, other):
        self._unexpected("equal")

    def __ne__(self, other):
        self._unexpected("not equal")

    def __hash__(self):
        self._unexpected("hash")


class PrivateHome(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        self.home = self.base / "state"
        self.enterContext(patch.dict(os.environ, DOT_HOME=str(self.home)))


class PathTests(PrivateHome):
    def test_import_and_calculation_are_pure(self):
        import autopilot.state_location as paths

        importlib.reload(paths)
        explicit = self.base / "another root"
        self.assertEqual(paths.state_path(explicit), explicit / "autopilot/state.sqlite3")
        self.assertEqual(paths.state_path(self.home), self.home / "autopilot/state.sqlite3")
        self.assertEqual(list(self.base.iterdir()), [])

    def test_relative_root_is_not_resolved_against_cwd(self):
        from autopilot.state_location import state_path

        for root in (Path("."), Path("state"), Path("../state"), Path("~/state")):
            with self.subTest(root=root), self.assertRaises(ValueError):
                state_path(root)
        self.assertEqual(list(self.base.iterdir()), [])


class StorageTests(PrivateHome):
    def setUp(self):
        super().setUp()
        import core
        import sessions

        root = core.state_root()
        self.assertEqual(root, self.home)
        self.assertEqual(root.stat().st_mode & 0o077, 0)
        profile = core.private(root / "projects") / "sample.json"
        core.atomic_json(profile, {"mode": "review", "include": ["app.py"]})
        session = sessions.state_for(root, "sample")
        sessions.journal(session, "run-fixture", session / "run-fixture")
        self.legacy = self.snapshot()

        import autopilot.contracts as vocabulary
        import autopilot.db_schema as schema
        import autopilot.db_migrations as migrations
        import autopilot.task_journal as journal
        import autopilot.stage_attempts as attempts
        import autopilot.action_reservations as requests
        import autopilot.task_ownership as owners
        from autopilot.direct_config import validate_config
        from autopilot.state_location import state_path

        self.v, self.schema, self.migrations = vocabulary, schema, migrations
        self.journal, self.attempts = journal, attempts
        self.requests, self.owners = requests, owners
        self.config = validate_config({"limits": {"tool_calls": 10}})
        self.path = state_path(root)
        self.assertEqual(self.path, root / "autopilot/state.sqlite3")
        self.assertFalse(self.path.parent.exists())
        core.private(self.path.parent)

    def snapshot(self):
        import core

        result = {}
        for path in self.home.rglob("*"):
            rel = path.relative_to(self.home)
            if rel.parts[0] == "autopilot":
                continue
            stat = path.lstat()
            self.assertFalse(path.is_symlink())
            content = None if path.is_dir() else core.bounded_read(
                path, 65536, owner=os.getuid(), private_file=True
            )
            result[rel] = (stat.st_ino, stat.st_mode, stat.st_mtime_ns, content)
        return result

    def tearDown(self):
        self.assertEqual(self.snapshot(), self.legacy)

    def connect(self):
        db = self.enterContext(closing(self.schema.connect(self.path)))
        self.assertEqual(Path(db.execute("PRAGMA database_list").fetchone()[2]), self.path)
        self.assertIsNone(db.isolation_level)
        self.assertIs(db.row_factory, sqlite3.Row)
        for setting, expected in (("foreign_keys", 1), ("busy_timeout", 5000),
                                  ("synchronous", 2)):
            self.assertEqual(db.execute(f"PRAGMA {setting}").fetchone()[0], expected)
        self.assertIn(db.execute("PRAGMA journal_mode").fetchone()[0].lower(),
                      {"delete", "truncate", "persist", "wal"})
        return db

    def ready(self):
        db = self.connect()
        self.migrations.migrate(db)
        self.assertEqual(self.migrations.schema_version(db), 1)
        self.assertFalse(db.in_transaction)
        return db

    def create(self, db, project="sample"):
        task = self.v.new_id()
        self.journal.create_task(db, task, project, self.config, NOW)
        return task

    def acquire(self, db, task, owner, chat, workspace, at=NOW + 1):
        with self.journal.transaction(db):
            return self.owners.claim(db, task, owner, chat, workspace, at, 10_000)

    def persisted(self, db, task):
        row = db.execute("SELECT state, version FROM tasks WHERE task_id=?", (task,)).fetchone()
        events = db.execute("SELECT seq,kind,at_ms,payload_json FROM events "
                            "WHERE task_id=? ORDER BY seq", (task,))
        return tuple(row), [tuple(e) for e in events]

    def facts(self, **overrides):
        facts = dict(
            cancelled=False, approval_required=False, approved=True,
            review_required=False, reviewed=True, writers_stopped=True,
            frozen=True, binding_current=True, source_unchanged=True,
            scope_valid=True, protected_unchanged=True, suite_valid=True,
            replay_passed=True, artifacts_valid=True, all_stages_done=True,
            required_checks=["unit"], results={"unit": self.v.CheckStatus.PASSED},
        )
        return dict(facts, **overrides)

    def advance(self, db, fence, states, *, facts=None):
        version = 0
        for offset, target in enumerate(states, 2):
            version = self.journal.transition(db, fence, version, target,
                                              self.facts() if facts is None else facts, NOW + offset)
            self.assertEqual(version, offset - 1)
        return version

    def test_private_core_state_survives_migration_and_reopen(self):
        import core
        import sessions

        db = self.connect()
        self.assertEqual(self.migrations.schema_version(db), 0)
        self.migrations.migrate(db)
        task = self.create(db)
        db.close()

        reopened = self.ready()
        row = reopened.execute("SELECT config_json FROM tasks WHERE task_id=?", (task,)).fetchone()
        self.assertEqual(json.loads(row[0]), self.config)
        self.assertEqual(self.persisted(reopened, task)[0], ("CREATED", 0))
        self.assertEqual(core.state_root(), self.home)
        self.assertEqual(sessions.state_for(self.home, "sample"), self.home / "sessions/sample")
        self.assertEqual(self.snapshot(), self.legacy)

    def test_persisted_research_mode_does_not_grant_writes(self):
        from autopilot.access_rules import authorize
        from autopilot.direct_config import validate_config

        db = self.ready()
        tasks = {}
        for mode in ("Standard", "Research"):
            task = self.v.new_id()
            config = validate_config({"mode": mode})
            self.journal.create_task(db, task, "sample", config, NOW)
            tasks[mode] = task
        db.close()

        other = self.ready()
        policies = {}
        for expected, task in tasks.items():
            raw = other.execute("SELECT config_json FROM tasks WHERE task_id=?", (task,)).fetchone()
            mode = json.loads(raw[0])["mode"]
            self.assertEqual(mode, expected)
            policies[expected] = dict(mode=mode, readable=["app.py"], editable=["app.py"],
                                      creatable=["new.py"], protected=[], readonly_verified=True)
        for operation, path in (("edit", "app.py"), ("create", "new.py")):
            with self.subTest(operation=operation):
                authorize(operation, path, policies["Standard"])
                with self.assertRaises(self.v.ContractError):
                    authorize(operation, path, policies["Research"])

        authorize("read", "app.py", policies["Research"])
        with self.assertRaises(self.v.ContractError):
            authorize("read", "app.py", dict(policies["Research"], readonly_verified=False))
        without_proof = dict(policies["Research"])
        del without_proof["readonly_verified"]
        with self.assertRaises(self.v.ContractError):
            authorize("read", "app.py", without_proof)

    def test_partial_ddl_failure_rolls_back_version_and_tables(self):
        db = self.connect()
        seen = set()

        def deny_second_table(op, name, unused, schema, source):
            if op == sqlite3.SQLITE_CREATE_TABLE and schema == "main":
                seen.add(name)
                if len(seen) > 1:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_second_table)
        try:
            with self.assertRaises((sqlite3.Error, self.v.ContractError)):
                self.migrations.migrate(db)
        finally:
            db.set_authorizer(None)
        self.assertGreaterEqual(len(seen), 2)
        self.assertFalse(db.in_transaction)
        db.close()

        other = self.connect()
        self.assertEqual(other.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(other.execute("SELECT name FROM sqlite_master").fetchall(), [])
        self.migrations.migrate(other)
        self.assertEqual(self.migrations.schema_version(other), 1)
        self.create(other)

    def test_foreign_unversioned_database_is_left_alone(self):
        db = self.connect()
        db.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO legacy VALUES (73)")
        with self.assertRaises(self.v.ContractError):
            self.migrations.migrate(db)
        self.assertFalse(db.in_transaction)
        db.close()

        other = self.connect()
        self.assertEqual(other.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(other.execute("SELECT id FROM legacy").fetchone()[0], 73)
        self.assertEqual([r[0] for r in other.execute("SELECT name FROM sqlite_master")], ["legacy"])

    def test_existing_v1_rejects_weakened_connection_without_changes(self):
        db = self.ready()
        task = self.create(db)
        expected = tuple(db.iterdump())
        db.close()

        for statement, pragma, value in (
            ("PRAGMA journal_mode=OFF", "journal_mode", "off"),
            ("PRAGMA synchronous=OFF", "synchronous", 0),
            ("PRAGMA foreign_keys=OFF", "foreign_keys", 0),
        ):
            with self.subTest(pragma=pragma):
                weakened = self.connect()
                weakened.execute(statement).fetchall()
                self.assertEqual(weakened.execute(f"PRAGMA {pragma}").fetchone()[0], value)
                self.assertEqual(self.migrations.schema_version(weakened), 1)
                before = self.path.read_bytes()
                with self.assertRaises(self.v.ContractError):
                    self.migrations.migrate(weakened)
                self.assertFalse(weakened.in_transaction)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(tuple(weakened.iterdump()), expected)
                weakened.close()
        reopened = self.ready()
        self.assertEqual(tuple(reopened.iterdump()), expected)
        self.assertEqual(self.persisted(reopened, task)[0], ("CREATED", 0))

    def test_same_project_distinct_tasks_independent_fences_and_history(self):
        db, other = self.ready(), self.connect()
        left, right = self.create(db), self.create(db)
        a = self.acquire(db, left, self.v.new_id(), "Chat-A", "Workspace-A")
        for chat, work in (("Chat-A", "Workspace-B"), ("Chat-B", "Workspace-A")):
            with self.subTest(chat=chat, work=work), self.assertRaises(self.v.ContractError):
                self.acquire(other, right, self.v.new_id(), chat, work)
        b = self.acquire(other, right, self.v.new_id(), "Chat-B", "Workspace-B")
        unchanged = self.persisted(db, right)
        self.assertEqual(self.advance(db, a, [self.v.State.ANALYZING]), 1)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(other, a, 0, self.v.State.PLANNING, self.facts(), NOW + 3)
        self.assertEqual(self.persisted(other, right), unchanged)
        self.assertEqual(self.advance(other, b, [self.v.State.ANALYZING]), 1)
        for task in (left, right):
            self.assertEqual(self.persisted(db, task)[0], ("ANALYZING", 1))
            rows = self.journal.history(db, task)
            self.assertEqual([e.task_id for e in rows], [task, task])
            self.assertEqual([e.seq for e in rows], [1, 2])
            self.assertEqual([e.kind for e in rows], ["CREATED", "STATE_CHANGED"])
            self.assertEqual(rows[-1].payload, {"from": "CREATED", "to": "ANALYZING", "version": 1})

    def test_reacquisition_invalidates_stale_generation_even_for_same_owner(self):
        db, other = self.ready(), self.connect()
        task = self.create(db)
        owner = self.v.new_id()
        stale = self.acquire(db, task, owner, "Chat", "Workspace")
        with self.journal.transaction(db):
            self.owners.release(db, stale, NOW + 2)
        current = self.acquire(other, task, owner, "Chat", "Workspace", NOW + 3)
        self.assertEqual(current.generation, stale.generation + 1)
        before = self.persisted(other, task)
        target = self.v.State.ANALYZING
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, stale, 0, target, self.facts(), NOW + 4)
        self.assertEqual(self.persisted(other, task), before)
        self.assertEqual(self.journal.transition(other, current, 0, target, self.facts(), NOW + 5), 1)

    def test_damaged_journal_blocks_transition_without_changing_persistence(self):
        db, other = self.ready(), self.connect()
        state = self.v.State
        damages = (
            "DELETE FROM events WHERE task_id=? AND seq=2",
            "DELETE FROM events WHERE task_id=? AND seq=1",
            "DELETE FROM events WHERE task_id=?",
            "UPDATE events SET kind='NOT_CREATED' WHERE task_id=? AND seq=1",
        )
        for index, damage in enumerate(damages):
            with self.subTest(damage=damage):
                task = self.create(db)
                fence = self.acquire(db, task, self.v.new_id(), f"chat-{index}", f"work-{index}")
                self.assertEqual(self.advance(db, fence, (state.ANALYZING, state.PLANNING)), 2)
                # Fault injection in this fixture alone, not a supported journal mutation.
                db.execute(damage, (task,))
                before = self.persisted(other, task)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, 2, state.PREPARING, self.facts(), NOW + 4)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.persisted(other, task), before)
                self.assertEqual(before[0], ("PLANNING", 2))

    def test_recovery_cannot_replace_retry_authorization(self):
        db, other = self.ready(), self.connect()
        state = self.v.State
        normal = (state.ANALYZING, state.PLANNING, state.PREPARING, state.RUNNING, state.VERIFYING)
        for index, detour in enumerate(((), (state.PAUSED,), (state.NEEDS_INPUT,))):
            with self.subTest(detour=detour):
                task = self.create(db)
                fence = self.acquire(db, task, self.v.new_id(), f"chat-{index}", f"work-{index}")
                self.assertEqual(self.advance(db, fence, normal), 5)
                before = self.persisted(other, task)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, 5, state.PREPARING,
                                            self.facts(reconciled=True), NOW + 10)
                self.assertEqual(self.persisted(other, task), before)

                # Derive the productive predecessor from real committed journal records.
                version = 5
                first_detour = (*detour, state.RECOVERING)[0]
                for step, target in enumerate((*detour, state.RECOVERING), 10):
                    version = self.journal.transition(db, fence, version, target,
                                                      self.facts(), NOW + step)
                origin = state(next(e.payload["from"] for e in self.journal.history(other, task)
                                    if e.kind == "STATE_CHANGED" and e.payload["to"] == first_detour))
                self.assertIs(origin, state.VERIFYING)
                before = self.persisted(other, task)
                for denied in (
                    self.facts(reconciled=True),
                    self.facts(reconciled=True, recovery_origin=origin),
                    self.facts(reconciled=True, recovery_origin=origin, resume_existing_attempt=True),
                ):
                    with self.assertRaises(self.v.ContractError):
                        self.journal.transition(db, fence, version, state.PREPARING, denied, NOW + 20)
                    self.assertEqual(self.persisted(other, task), before)
                authorized = self.facts(reconciled=True, recovery_origin=origin, retry_authorized=True)
                self.assertEqual(self.journal.transition(db, fence, version, state.PREPARING,
                                                         authorized, NOW + 20), version + 1)
                self.assertEqual(self.persisted(other, task)[0], ("PREPARING", version + 1))

    def test_preparing_recovery_keeps_the_same_open_attempt(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        fence, version, stage, binding, attempt = self.preparation_fixture(db, "prepare-stable")
        task = fence.task_id
        prep = self.attempts.attempt_history(observer, task, stage)
        self.assertEqual(len(prep), 1)
        original = prep[0]
        self.assertEqual((original["attempt_id"], original["status"], original["ended_ms"]),
                         (attempt, "OPEN", None))
        self.assertEqual(json.loads(original["binding_json"]), dict(binding, attempt_id=attempt))
        opening = self.journal.history(observer, task)[-1]
        self.assertEqual((opening.kind, opening.payload), ("ATTEMPT_OPENED", {"attempt_id": attempt}))

        version = self.enter_preparation_recovery(db, fence, version)
        self.assertEqual(self.attempts.attempt_history(observer, task, stage), prep)
        db.close()
        observer.close()

        other, observer = self.ready(), self.connect()
        self.assertEqual(self.attempts.attempt_history(observer, task, stage), prep)
        saved_history = self.journal.history(observer, task)
        self.assertEqual([e for e in saved_history if e.kind == "ATTEMPT_OPENED"], [opening])
        first_wait = next(e for e in saved_history if e.kind == "STATE_CHANGED"
                          and e.payload["to"] == "PAUSED")
        self.assertLess(opening.seq, first_wait.seq)
        origin = state(first_wait.payload["from"])
        self.assertIs(origin, state.PREPARING)
        before = self.proof_checkpoint(observer, task)

        with self.assertRaises(self.v.ContractError):
            self.journal.transition(other, fence, version, state.PREPARING,
                                    self.facts(reconciled=True, recovery_origin=origin), NOW + 20)
        self.assertEqual(self.proof_checkpoint(observer, task), before)

        self.assertEqual(self.journal.transition(
            other, fence, version, state.PREPARING,
            self.facts(reconciled=True, recovery_origin=origin, resume_existing_attempt=True), NOW + 21
        ), version + 1)
        self.assertEqual(self.attempts.attempt_history(observer, task, stage), prep)
        history = self.journal.history(observer, task)
        self.assertEqual(history[:-1], saved_history)
        self.assertEqual(history[-1], self.v.Event(
            task, saved_history[-1].seq + 1, "STATE_CHANGED", NOW + 21,
            {"from": "RECOVERING", "to": "PREPARING", "version": version + 1},
        ))

    def test_committed_or_rolled_back_evidence_cannot_release_an_expired_owner(self):
        db, other = self.ready(), self.connect()
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat", "Workspace")
        expiry = NOW + 10_001
        now = expiry + 1
        proof = dict(owner_id=fence.owner_id, generation=fence.generation, expires_ms=expiry,
                     writers_stopped=True, reconciled=True)
        before = self.persisted(other, task)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(other, fence, 0, self.v.State.ANALYZING, self.facts(), now)
        with self.assertRaises(self.v.ContractError):
            self.acquire(other, task, self.v.new_id(), "Different", "Other", now)
        with self.assertRaisesRegex(RuntimeError, "abort reconciliation"):
            with self.journal.transaction(db):
                self.journal.append_event(db, task, "OWNER_RECONCILED", proof, now)
                self.assertEqual(self.persisted(other, task), before)
                raise RuntimeError("abort reconciliation")
        self.assertEqual(self.persisted(other, task), before)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(other):
            self.owners.release(other, fence, now)
        self.assertEqual(self.persisted(other, task), before)

        with self.journal.transaction(db):
            self.journal.append_event(db, task, "OWNER_RECONCILED", proof, now)
        db.close()
        reopened = self.ready()
        self.assertEqual(self.journal.history(reopened, task)[-1].payload, proof)
        for stale in (self.v.Fence(task, fence.owner_id, fence.generation + 1), fence):
            with self.assertRaises(self.v.ContractError), self.journal.transaction(reopened):
                self.owners.release(reopened, stale, now + 1)
        self.assertEqual(
            tuple(reopened.execute("SELECT generation,expires_ms,chat_key,workspace_key "
                                   "FROM owners WHERE task_id=?", (task,)).fetchone()),
            (fence.generation, expiry, "Chat", "Workspace"),
        )
        with self.assertRaises(self.v.ContractError):
            self.acquire(reopened, task, self.v.new_id(), "Different", "Other", now + 1)

    def test_active_owner_release_is_atomic_with_its_journal_event(self):
        db, other = self.ready(), self.connect()
        task = self.create(db)
        owner = self.v.new_id()
        fence = self.acquire(db, task, owner, "Chat", "Workspace")
        sql = "SELECT owner_id,generation,expires_ms,chat_key,workspace_key FROM owners WHERE task_id=?"
        active = (owner, fence.generation, NOW + 10_001, "Chat", "Workspace")
        before = self.persisted(other, task)
        with self.journal.transaction(db):
            self.owners.release(db, fence, NOW + 2)
            self.journal.append_event(db, task, "RELEASED", {}, NOW + 2)
            self.assertEqual(tuple(other.execute(sql, (task,)).fetchone()), active)
            self.assertEqual(self.persisted(other, task), before)
        self.assertEqual(tuple(other.execute(sql, (task,)).fetchone()),
                         (owner, fence.generation, 0, None, None))
        self.assertEqual(self.journal.history(other, task)[-1].kind, "RELEASED")
        renewed = self.acquire(other, task, owner, "Chat", "Workspace", NOW + 3)
        self.assertEqual(renewed.generation, fence.generation + 1)

    def stage(self, db, task):
        stage = self.v.new_id()
        digest = self.v.digest
        binding = dict(
            task_id=task, stage_id=stage, source_commit="a" * 40,
            baseline=digest("baseline"), image_id="sha256:" + digest("image"),
            plan_digest=digest("plan"), policy_digest=digest("policy"),
            checks_digest=digest("checks"), verifier_digest=digest("verifier"),
            candidate_digest=digest("candidate"), patch_digest=digest("patch"),
        )
        with self.journal.transaction(db):
            db.execute("INSERT INTO stages(task_id, stage_id, spec_json) VALUES (?, ?, ?)",
                       (task, stage, self.v.canonical_json({"goal": "fixture"})))
        return stage, binding

    def start_attempt(self, db, at=NOW + 10):
        task = self.create(db)
        stage, binding = self.stage(db, task)
        with self.journal.transaction(db):
            db.executemany("INSERT INTO budgets(task_id, metric, limit_value, used_value) "
                           "VALUES (?, ?, ?, ?)", [(task, "tool_calls", 10, 4),
                                                   (task, "transfer_bytes", 1024, None)])
            attempt = self.attempts.begin_attempt(db, task, stage, dict(binding), at)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": attempt}, at)
        return task, stage, binding, attempt

    def rejected_event(self, db, operation):
        db.execute("""CREATE TEMP TRIGGER fail_event BEFORE INSERT ON main.events
            BEGIN SELECT RAISE(ABORT, 'A020 injected event refusal'); END""")
        try:
            with self.assertRaises((sqlite3.Error, self.v.ContractError)) as caught:
                operation()
        finally:
            db.execute("DROP TRIGGER fail_event")
        error = caught.exception
        chain = []
        while error is not None and error not in chain:
            chain.append(error)
            error = error.__cause__ or error.__context__
        self.assertIn("A020 injected event refusal", " / ".join(map(str, chain)),
                      "must reach the real event write, not fail a different guard")
        self.assertFalse(db.in_transaction)

    def test_failed_journal_write_cannot_commit_state_or_consume_sequence(self):
        db, other = self.ready(), self.connect()
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat", "Workspace")
        before = self.persisted(other, task)
        target = self.v.State.ANALYZING
        self.rejected_event(db, lambda: self.journal.transition(db, fence, 0, target,
                                                               self.facts(), NOW + 2))
        self.assertEqual(self.persisted(other, task), before)
        self.assertEqual(self.journal.transition(db, fence, 0, target, self.facts(), NOW + 3), 1)
        self.assertEqual([e.seq for e in self.journal.history(other, task)], [1, 2])

    def test_failed_event_rolls_back_owner_and_attempt_in_independent_connection(self):
        db, other = self.ready(), self.connect()
        task = self.create(db)
        stage, binding = self.stage(db, task)
        owner = self.v.new_id()
        before = self.persisted(other, task)

        def claim():
            with self.journal.transaction(db):
                fence = self.owners.claim(db, task, owner, "Chat", "Workspace", NOW + 1, 10_000)
                self.journal.append_event(db, task, "CLAIMED", {"generation": fence.generation}, NOW + 1)

        def begin():
            with self.journal.transaction(db):
                aid = self.attempts.begin_attempt(db, task, stage, dict(binding), NOW + 2)
                self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, NOW + 2)

        self.rejected_event(db, claim)
        self.assertIsNone(other.execute("SELECT generation FROM owners WHERE task_id=?", (task,)).fetchone())
        self.assertEqual(self.persisted(other, task), before)
        claim()
        self.assertEqual(other.execute("SELECT generation FROM owners WHERE task_id=?", (task,)).fetchone()[0],
                         1)
        before = self.persisted(other, task)
        self.rejected_event(db, begin)
        self.assertEqual(self.attempts.attempt_history(other, task, stage), [])
        self.assertEqual(self.persisted(other, task), before)
        begin()
        self.assertEqual([(r["number"], r["status"])
                          for r in self.attempts.attempt_history(other, task, stage)], [(1, "OPEN")])
        self.assertEqual([e.seq for e in self.journal.history(other, task)], [1, 2, 3])

    def test_failed_event_rolls_back_new_intent_and_acknowledgement(self):
        db, other = self.ready(), self.connect()
        task, _, _, attempt = self.start_attempt(db)
        inputs = self.v.digest({"stage": 1})
        result = self.v.digest({"ok": True})

        def reserve():
            with self.journal.transaction(db):
                rid, first = self.requests.reserve(db, attempt, "send", inputs, NOW + 11)
                self.assertIs(first, True)
                self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, NOW + 11)
            return rid

        before = self.persisted(other, task)
        self.rejected_event(db, reserve)
        self.assertEqual(other.execute("SELECT count(*) FROM requests").fetchone()[0], 0)
        self.assertEqual(self.persisted(other, task), before)
        rid = reserve()
        snapshot = self.requests.lookup(other, rid)
        self.assertEqual(snapshot["status"], "INTENT")

        def ack():
            with self.journal.transaction(db):
                self.requests.acknowledge(db, rid, inputs, result, NOW + 12)
                self.journal.append_event(db, task, "ACKNOWLEDGED", {"request_id": rid}, NOW + 12)

        before = self.persisted(other, task)
        self.rejected_event(db, ack)
        self.assertEqual(self.requests.lookup(other, rid), snapshot)
        self.assertEqual(self.persisted(other, task), before)
        ack()
        self.assertEqual(self.requests.lookup(other, rid)["result_digest"], result)
        self.assertEqual([e.seq for e in self.journal.history(other, task)], [1, 2, 3, 4])

    def test_attempt_and_budget_reopen_and_rollback(self):
        db = self.ready()
        task, stage, binding, attempt = self.start_attempt(db)
        db.close()

        other = self.ready()
        self.assertEqual(self.attempts.attempt_history(other, task, stage)[0]["status"], "OPEN")
        with self.assertRaises(self.v.ContractError), self.journal.transaction(other):
            self.attempts.begin_attempt(other, task, stage, dict(binding), NOW + 11)
        before = self.persisted(other, task)
        with self.assertRaisesRegex(RuntimeError, "abort task fixture"):
            with self.journal.transaction(other):
                self.attempts.finish_attempt(other, attempt, "FAILED", NOW + 12)
                other.execute("UPDATE budgets SET used_value=5 WHERE task_id=? "
                              "AND metric='tool_calls'", (task,))
                self.journal.append_event(other, task, "ATTEMPT_FAILED", {}, NOW + 12)
                raise RuntimeError("abort task fixture")
        other.close()
        db = self.ready()
        self.assertEqual(self.persisted(db, task), before)
        self.assertEqual(self.attempts.attempt_history(db, task, stage)[0]["status"], "OPEN")
        sql = "SELECT metric, used_value FROM budgets WHERE task_id=?"
        self.assertEqual(dict(db.execute(sql, (task,))), {"tool_calls": 4, "transfer_bytes": None})
        with self.journal.transaction(db):
            self.attempts.finish_attempt(db, attempt, "FAILED", NOW + 13)
            self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 13)
            next_id = self.attempts.begin_attempt(db, task, stage, dict(binding), NOW + 14)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": next_id}, NOW + 14)
        self.assertNotEqual(next_id, attempt)
        db.close()
        other = self.ready()
        rows = self.attempts.attempt_history(other, task, stage)
        self.assertEqual([(r["attempt_id"], r["number"], r["status"]) for r in rows],
                         [(attempt, 1, "FAILED"), (next_id, 2, "OPEN")])
        stored = other.execute("SELECT binding_json FROM attempts WHERE attempt_id=?", (attempt,))
        self.assertEqual(json.loads(stored.fetchone()[0]), dict(binding, attempt_id=attempt))
        self.assertEqual(dict(other.execute(sql, (task,))), {"tool_calls": 4, "transfer_bytes": None})

    def test_request_and_attempt_causal_history_survives_restart(self):
        db, other = self.ready(), self.connect()
        task, stage, _, attempt = self.start_attempt(db, NOW + 10)
        inputs = self.v.digest({"stage": 1})
        result = self.v.digest({"ok": True})
        changed = self.v.digest({"stage": 2})
        before = self.persisted(other, task)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.requests.reserve(db, attempt, "send", inputs, NOW + 9)
        self.assertEqual(self.persisted(other, task), before)
        self.assertEqual(other.execute("SELECT count(*) FROM requests").fetchone()[0], 0)

        with self.journal.transaction(db):
            rid, first = self.requests.reserve(db, attempt, "send", inputs, NOW + 11)
            self.assertIs(first, True)
            self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, NOW + 11)
            self.assertIsNone(self.requests.lookup(other, rid))
        intent = self.requests.lookup(other, rid)
        self.assertEqual((intent["status"], intent["created_ms"], intent["updated_ms"]),
                         ("INTENT", NOW + 11, NOW + 11))
        db.close()

        db = self.ready()
        with self.journal.transaction(db):
            original, first = self.requests.reserve(db, attempt, "send", inputs, NOW + 12)
            self.assertEqual(original, rid)
            self.assertIs(first, False)
        for violation in (
            lambda: self.requests.reserve(db, attempt, "send", changed, NOW + 12),
            lambda: self.requests.acknowledge(db, rid, changed, result, NOW + 12),
            lambda: self.requests.acknowledge(db, rid, inputs, result, NOW + 10),
        ):
            before = self.persisted(other, task)
            with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                violation()
            self.assertEqual(self.requests.lookup(other, rid), intent)
            self.assertEqual(self.persisted(other, task), before)
        with self.journal.transaction(db):
            self.requests.acknowledge(db, rid, inputs, result, NOW + 13)
            self.journal.append_event(db, task, "ACKNOWLEDGED", {"request_id": rid}, NOW + 13)
            self.attempts.finish_attempt(db, attempt, "SUCCEEDED", NOW + 14)
            self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": attempt}, NOW + 14)
        receipt = self.requests.lookup(other, rid)
        self.assertEqual((receipt["status"], receipt["result_digest"], receipt["updated_ms"]),
                         ("ACKNOWLEDGED", result, NOW + 13))
        db.close()
        other.close()

        db = self.ready()
        with self.journal.transaction(db):
            self.requests.acknowledge(db, rid, inputs, result, NOW + 15)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.requests.acknowledge(db, rid, inputs, changed, NOW + 16)
        self.assertEqual(self.requests.lookup(db, rid), receipt)
        self.assertEqual(db.execute("SELECT count(*) FROM requests").fetchone()[0], 1)
        row = self.attempts.attempt_history(db, task, stage)[0]
        self.assertEqual((row["status"], row["started_ms"], row["ended_ms"]),
                         ("SUCCEEDED", NOW + 10, NOW + 14))
        events = self.journal.history(db, task)
        self.assertEqual([(e.seq, e.kind, e.at_ms - NOW) for e in events],
                         [(1, "CREATED", 0), (2, "ATTEMPT_OPENED", 10), (3, "RESERVED", 11),
                          (4, "ACKNOWLEDGED", 13), (5, "ATTEMPT_SUCCEEDED", 14)])
        self.assertEqual(events[1].payload["attempt_id"], attempt)
        self.assertEqual(events[2].payload["request_id"], rid)
        self.assertEqual(events[3].payload["request_id"], rid)

    def test_cancellation_persists_even_if_later_facts_claim_success(self):
        db = self.ready()
        state = self.v.State
        stopped, successful = self.create(db), self.create(db)
        first = self.acquire(db, stopped, self.v.new_id(), "chat-1", "work-1")
        second = self.acquire(db, successful, self.v.new_id(), "chat-2", "work-2")
        sequence = (state.ANALYZING, state.PLANNING, state.PREPARING, state.RUNNING, state.VERIFYING)
        for fence in (first, second):
            self.assertEqual(self.advance(db, fence, sequence), 5)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, second, 5, state.COMPLETED, self.facts(results={}), NOW + 7)
        facts = self.facts()
        self.assertEqual(self.journal.transition(db, second, 5, state.COMPLETED, facts, NOW + 8), 6)
        self.assertEqual(self.journal.transition(db, first, 5, state.CANCELLED,
                                                 self.facts(cancelled=True), NOW + 8), 6)
        before = self.persisted(db, stopped)
        db.close()
        reopened = self.ready()
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(reopened, first, 6, state.COMPLETED, facts, NOW + 9)
        self.assertEqual(self.persisted(reopened, stopped), before)
        self.assertEqual(before[0], ("CANCELLED", 6))
        self.assertEqual(self.journal.history(reopened, stopped)[-1].payload["to"], "CANCELLED")
        self.assertEqual(self.persisted(reopened, successful)[0], ("COMPLETED", 6))
        self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(reopened.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def expired_owner(self, db):
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-expired", "Workspace-expired")
        row = self.owner_record(db, task)
        self.assertEqual(row, (fence.owner_id, fence.generation, NOW + 10_001,
                               "Chat-expired", "Workspace-expired"))
        return fence, row

    def owner_record(self, db, task):
        row = db.execute("SELECT owner_id,generation,expires_ms,chat_key,workspace_key "
                         "FROM owners WHERE task_id=?", (task,)).fetchone()
        return tuple(row)

    def offline_verifier(self, db, expected_fence, expected_expiry, *, stopped):
        # Independent fixture observation, not evidence about any real writer.
        # The fixture cannot restart a writer while this transaction is running.
        active_writers = set() if stopped else {expected_fence}
        calls = []

        def verify(observed_fence, observed_expiry):
            self.assertTrue(db.in_transaction)
            calls.append((observed_fence, observed_expiry))
            return (observed_fence == expected_fence and observed_expiry == expected_expiry
                    and observed_fence not in active_writers)

        return verify, calls

    def reconciliation_payload(self, fence, expiry):
        return dict(owner_id=fence.owner_id, generation=fence.generation, expires_ms=expiry,
                    writers_stopped=True, reconciled=True)

    def reconcile(self, db, fence, now, observed_expiry, verify):
        return self.owners.release_reconciled(
            db, fence, now, observed_expiry_ms=observed_expiry,
            verify_stopped=verify, append_event=self.journal.append_event,
        )

    def test_expired_owner_reconciled_release_via_public_api(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        previous = self.journal.history(observer, task)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.owners.release(db, fence, expiry)  # Exactly expires_ms, not one tick later.
        self.assertEqual(self.owner_record(observer, task), active)
        self.assertEqual(self.journal.history(observer, task), previous)

        verify, calls = self.offline_verifier(db, fence, expiry, stopped=True)
        with self.journal.transaction(db):
            self.assertIsNone(self.reconcile(db, fence, expiry, expiry, verify))
            self.assertEqual(calls, [(fence, expiry)])
            self.assertEqual(self.owner_record(db, task),
                             (fence.owner_id, fence.generation, 0, None, None))
            self.assertEqual(self.owner_record(observer, task), active)
            self.assertEqual(self.journal.history(observer, task), previous)
        self.assertFalse(db.in_transaction)
        db.close()
        observer.close()

        reopened = self.ready()
        self.assertEqual(self.owner_record(reopened, task),
                         (fence.owner_id, fence.generation, 0, None, None))
        after = self.journal.history(reopened, task)
        self.assertEqual(after[:-1], previous)
        self.assertEqual(len(after), len(previous) + 1)
        self.assertEqual(after[-1], self.v.Event(
            task, previous[-1].seq + 1, "OWNER_RECONCILED", expiry,
            self.reconciliation_payload(fence, expiry),
        ))
        self.assertIs(after[-1].payload["writers_stopped"], True)
        self.assertIs(after[-1].payload["reconciled"], True)
        current = self.acquire(reopened, task, self.v.new_id(), active[3], active[4], expiry + 1)
        self.assertEqual(current.generation, fence.generation + 1)
        self.owners.assert_fence(reopened, current, expiry + 2)
        with self.assertRaises(self.v.ContractError):
            self.owners.assert_fence(reopened, fence, expiry + 2)

    def test_expired_owner_reconciliation_false_preserves_lease(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        before = self.persisted(observer, task)
        verify, calls = self.offline_verifier(db, fence, expiry, stopped=False)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.reconcile(db, fence, expiry, expiry, verify)
        self.assertEqual(calls, [(fence, expiry)])
        self.assertEqual(self.owner_record(observer, task), active)
        self.assertEqual(self.persisted(observer, task), before)
        with self.assertRaises(self.v.ContractError):
            self.acquire(observer, task, self.v.new_id(), "Different", "Other", expiry + 1)

    def test_expired_owner_reconciliation_rollback_preserves_lease(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        before = self.persisted(observer, task)
        verify, calls = self.offline_verifier(db, fence, expiry, stopped=True)
        with self.assertRaisesRegex(RuntimeError, "A020 rollback after reconciliation"):
            with self.journal.transaction(db):
                self.reconcile(db, fence, expiry, expiry, verify)
                self.assertEqual(calls, [(fence, expiry)])
                self.assertEqual(self.journal.history(db, task)[-1].kind, "OWNER_RECONCILED")
                self.assertEqual(self.owner_record(db, task)[2:], (0, None, None))
                self.assertEqual(self.owner_record(observer, task), active)
                self.assertEqual(self.persisted(observer, task), before)
                raise RuntimeError("A020 rollback after reconciliation")
        db.close()
        observer.close()

        reopened = self.ready()
        self.assertEqual(self.owner_record(reopened, task), active)
        self.assertEqual(self.persisted(reopened, task), before)

    def test_expired_owner_reconciliation_event_failure_is_atomic(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        before = self.persisted(observer, task)
        verify, calls = self.offline_verifier(db, fence, expiry, stopped=True)

        def operation():
            with self.journal.transaction(db):
                self.reconcile(db, fence, expiry, expiry, verify)

        self.rejected_event(db, operation)
        self.assertEqual(calls, [(fence, expiry)])
        self.assertEqual(self.owner_record(observer, task), active)
        self.assertEqual(self.persisted(observer, task), before)

    def test_failed_owner_cleanup_does_not_leave_reconciliation_event(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        before = self.persisted(observer, task)
        verify, calls = self.offline_verifier(db, fence, expiry, stopped=True)
        db.execute("""CREATE TEMP TRIGGER fail_owner_cleanup BEFORE UPDATE ON main.owners
            WHEN NEW.expires_ms = 0 AND OLD.expires_ms > 0
            BEGIN SELECT RAISE(ABORT, 'A020 injected owner cleanup refusal'); END""")
        try:
            # Let the failure escape the coordinator-owned transaction.
            with self.assertRaises((sqlite3.Error, self.v.ContractError)):
                with self.journal.transaction(db):
                    self.reconcile(db, fence, expiry, expiry, verify)
        finally:
            db.execute("DROP TRIGGER fail_owner_cleanup")
        self.assertEqual(calls, [(fence, expiry)])
        self.assertEqual(self.owner_record(observer, task), active)
        self.assertEqual(self.persisted(observer, task), before)

    def test_precommitted_reconciliation_cannot_replace_fresh_proof(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        with self.journal.transaction(db):
            old = self.journal.append_event(db, task, "OWNER_RECONCILED",
                                            self.reconciliation_payload(fence, expiry), expiry)
        db.close()
        reopened = self.ready()
        self.assertEqual(self.journal.history(observer, task)[-1], old)
        before = self.persisted(observer, task)
        verify, calls = self.offline_verifier(reopened, fence, expiry, stopped=False)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(reopened):
            self.reconcile(reopened, fence, expiry + 1, expiry, verify)
        self.assertEqual(calls, [(fence, expiry)])
        self.assertEqual(self.persisted(observer, task), before)
        self.assertEqual(self.owner_record(observer, task), active)

    def storage_checkpoint(self, db, task):
        written = db.execute("SELECT updated_ms FROM tasks WHERE task_id=?", (task,)).fetchone()[0]
        return self.persisted(db, task), written

    def test_recovery_rejects_origin_inconsistent_with_journal(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-recovery", "Work-recovery")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING, state.PREPARING))
        stage, binding = self.stage(db, task)
        with self.journal.transaction(db):
            aid = self.attempts.begin_attempt(db, task, stage, binding, NOW + 5)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, NOW + 5)
        for i, target in enumerate((state.RUNNING, state.VERIFYING, state.PAUSED, state.RECOVERING,
                                    state.NEEDS_INPUT, state.RECOVERING), 6):
            version = self.journal.transition(db, fence, version, target, self.facts(), NOW + i)
            if target is state.PAUSED:
                with self.journal.transaction(db):
                    self.journal.append_event(db, task, "RECOVERY_OBSERVED", {}, NOW + i)
        self.assertEqual(self.storage_checkpoint(observer, task)[0][0], ("RECOVERING", version))
        before = self.storage_checkpoint(observer, task)
        for override in (
            dict(recovery_origin=state.PLANNING),
            dict(recovery_origin=state.PREPARING, resume_existing_attempt=True),
        ):
            with self.subTest(origin=override["recovery_origin"]), self.assertRaises(self.v.ContractError):
                self.journal.transition(db, fence, version, state.PREPARING,
                                        self.facts(reconciled=True, **override), NOW + 13)
            self.assertEqual(self.storage_checkpoint(observer, task), before)
        self.assertEqual(self.journal.transition(
            db, fence, version, state.PREPARING,
            self.facts(reconciled=True, recovery_origin=state.VERIFYING, retry_authorized=True),
            NOW + 14,
        ), version + 1)

    def test_missing_last_state_event_blocks_transition(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-hole", "Work-hole")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING))
        sql = "SELECT task_id,seq,kind,at_ms,payload_json FROM events WHERE task_id=? AND seq=?"
        last = tuple(db.execute(sql, (task, 3)).fetchone())
        self.assertEqual(last[2], "STATE_CHANGED")
        db.execute("DELETE FROM events WHERE task_id=? AND seq=?", (task, last[1]))
        before = self.storage_checkpoint(observer, task)
        self.assertEqual([row[0] for row in before[0][1]], [1, 2])  # No gap in retained seq.
        self.assertEqual(before[0][0], ("PLANNING", 2))
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, fence, version, state.PREPARING, self.facts(), NOW + 4)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.storage_checkpoint(observer, task), before)

        # Restore the deliberately altered fixture to test the same healthy edge.
        db.execute("INSERT INTO events(task_id,seq,kind,at_ms,payload_json) VALUES (?,?,?,?,?)", last)
        self.assertEqual(self.journal.transition(db, fence, version, state.PREPARING,
                                                 self.facts(), NOW + 5), version + 1)

    def test_state_chain_rejects_forged_fields_and_task_row_drift(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        cases = (
            {"from": "CREATED", "to": "PLANNING", "version": 2},
            {"from": "ANALYZING", "to": "APPROVAL_REQUIRED", "version": 2},
            {"from": "ANALYZING", "to": "PLANNING", "version": 3},
            None,  # Alter the task row while leaving the history intact.
        )
        for i, payload in enumerate(cases):
            with self.subTest(payload=payload):
                task = self.create(db)
                fence = self.acquire(db, task, self.v.new_id(), f"chat-chain-{i}", f"work-chain-{i}")
                version = self.advance(db, fence, (state.ANALYZING, state.PLANNING))
                if payload is None:
                    db.execute("UPDATE tasks SET state='ANALYZING' WHERE task_id=?", (task,))
                    target = state.PLANNING
                else:
                    db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=3",
                               (self.v.canonical_json(payload), task))
                    target = state.PREPARING
                before = self.storage_checkpoint(observer, task)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version, target, self.facts(), NOW + 4)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.storage_checkpoint(observer, task), before)

    def test_resume_preparing_requires_existing_open_attempt(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        task, unrelated = self.create(db), self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-resume", "Work-resume")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING, state.PREPARING))
        own_stage, own_binding = self.stage(db, task)
        other_stage, other_binding = self.stage(db, unrelated)
        with self.journal.transaction(db):
            aid = self.attempts.begin_attempt(db, task, own_stage, own_binding, NOW + 5)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, NOW + 5)
            self.attempts.finish_attempt(db, aid, "FAILED", NOW + 6)
            self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 6)
            other = self.attempts.begin_attempt(db, unrelated, other_stage, other_binding, NOW + 6)
            self.journal.append_event(db, unrelated, "ATTEMPT_OPENED", {"attempt_id": other}, NOW + 6)
        version = self.journal.transition(db, fence, version, state.RECOVERING, self.facts(), NOW + 7)
        own_rows = self.attempts.attempt_history(observer, task, own_stage)
        other_rows = self.attempts.attempt_history(observer, unrelated, other_stage)
        self.assertEqual([r["status"] for r in own_rows], ["FAILED"])
        self.assertEqual([r["status"] for r in other_rows], ["OPEN"])
        before = self.storage_checkpoint(observer, task)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(
                db, fence, version, state.PREPARING,
                self.facts(reconciled=True, recovery_origin=state.PREPARING, resume_existing_attempt=True),
                NOW + 8,
            )
        self.assertEqual(self.storage_checkpoint(observer, task), before)
        self.assertEqual(self.attempts.attempt_history(observer, task, own_stage), own_rows)
        self.assertEqual(self.attempts.attempt_history(observer, unrelated, other_stage), other_rows)

    def test_existing_v1_foreign_application_id_is_left_unchanged(self):
        db = self.ready()
        task = self.create(db)
        self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], 0)
        db.execute("PRAGMA application_id=1129603907")
        db.close()

        observer = self.connect()
        suspect = self.connect()
        before = self.storage_checkpoint(observer, task)
        catalog = observer.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name").fetchall()
        bytes_before = self.path.read_bytes()
        with self.assertRaises(self.v.ContractError):
            self.migrations.migrate(suspect)
        self.assertFalse(suspect.in_transaction)
        self.assertEqual(self.path.read_bytes(), bytes_before)
        self.assertEqual(self.migrations.schema_version(observer), 1)
        self.assertEqual(observer.execute("PRAGMA application_id").fetchone()[0], 1129603907)
        self.assertEqual(observer.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name").fetchall(), catalog)
        self.assertEqual(self.storage_checkpoint(observer, task), before)

    def test_ambiguous_completion_evidence_is_rejected_without_storage_effects(self):
        from autopilot.state_guards import completion_allowed

        db, observer = self.ready(), self.connect()
        state, check = self.v.State, self.v.CheckStatus
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-evidence", "Work-evidence")
        phases = (state.ANALYZING, state.PLANNING, state.PREPARING, state.RUNNING, state.VERIFYING)
        version = self.advance(db, fence, phases)
        before = self.storage_checkpoint(observer, task)
        original_history = self.journal.history(observer, task)
        original_database = tuple(observer.iterdump())
        self.assertEqual(before[0][0], ("VERIFYING", version))

        def top_views(indexed, paired):
            return InputViews(indexed, items=paired.items())

        good = {"unit": check.PASSED, "lint": check.PASSED}
        cases = (
            ("nested failed/pass", self.facts(results=InputViews(
                {"unit": check.FAILED}, items=(("unit", check.PASSED),)))),
            ("nested pass/failed", self.facts(results=InputViews(
                {"unit": check.PASSED}, items=(("unit", check.FAILED),)))),
            ("nested enum/text", self.facts(results=InputViews(
                {"unit": check.PASSED}, items=(("unit", "PASSED"),)))),
            ("top-level results", top_views(
                self.facts(results={"unit": check.FAILED}),
                self.facts(results={"unit": check.PASSED}))),
            ("top-level required ID", top_views(
                self.facts(required_checks=["unit"], results=good),
                self.facts(required_checks=["lint"], results=good))),
            ("top-level required order", top_views(
                self.facts(required_checks=["unit", "lint"], results=good),
                self.facts(required_checks=["lint", "unit"], results=good))),
        )
        for label, evidence in cases:
            with self.subTest(case=label, boundary="persisted"):
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version, state.COMPLETED, evidence, NOW + 7)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.storage_checkpoint(observer, task), before)
                self.assertEqual(self.journal.history(observer, task), original_history)
                self.assertEqual(tuple(observer.iterdump()), original_database)
            with self.subTest(case=label, boundary="direct"):
                self.assertIs(completion_allowed(evidence), False)
        db.close()
        observer.close()

        resumed, reader = self.ready(), self.connect()
        self.assertEqual(self.storage_checkpoint(reader, task), before)
        self.assertEqual(self.journal.history(reader, task), original_history)
        self.assertEqual(tuple(reader.iterdump()), original_database)

        indexed = self.facts(required_checks=["unit", "lint"],
                             results=MappingProxyType(dict(good)))
        paired = self.facts(required_checks=["unit", "lint"],
                            results=dict(reversed(tuple(good.items()))))
        coherent = InputViews(indexed, items=reversed(tuple(paired.items())),
                              keys=reversed(tuple(indexed)))
        self.assertIs(completion_allowed(coherent), True)
        self.assertEqual(self.journal.transition(resumed, fence, version, state.COMPLETED,
                                                 coherent, NOW + 8), version + 1)
        self.assertEqual(self.storage_checkpoint(reader, task)[0][0], ("COMPLETED", version + 1))
        history = self.journal.history(reader, task)
        self.assertEqual(history[:-1], original_history)
        self.assertEqual(history[-1], self.v.Event(
            task, original_history[-1].seq + 1, "STATE_CHANGED", NOW + 8,
            {"from": "VERIFYING", "to": "COMPLETED", "version": version + 1},
        ))

    def test_persisted_limits_cannot_be_silently_widened(self):
        from autopilot.direct_config import effective_limits, validate_config

        db, observer = self.ready(), self.connect()
        profile = "Standard"
        stricter = {"tool_calls": 7, "time_s": 900}
        consistent = InputViews(stricter, items=reversed(tuple(stricter.items())),
                                keys=reversed(tuple(stricter)))
        config = validate_config({"profile": profile, "limits": consistent})
        task = self.v.new_id()
        self.journal.create_task(db, task, "sample", config, NOW)
        before = self.storage_checkpoint(observer, task)
        before_database = tuple(observer.iterdump())

        # The same omitted limit remains visible through two different contracts.
        hidden_cases = (
            ("keys", InputViews(stricter, iterated=("time_s",), items=(("time_s", 900),),
                                keys=("time_s", "tool_calls"), size=1)),
            ("length", InputViews(stricter, iterated=("time_s",), items=(("time_s", 900),),
                                  keys=("time_s",), size=2)),
        )
        for projection, limits in hidden_cases:
            with self.subTest(projection=projection, boundary="validate_config"):
                with self.assertRaises(self.v.ContractError):
                    self.journal.create_task(
                        db, self.v.new_id(), "sample", validate_config({"profile": profile, "limits": limits}),
                        NOW + 1,
                    )
                self.assertEqual(tuple(observer.iterdump()), before_database)
            with self.subTest(projection=projection, boundary="effective_limits"):
                with self.assertRaises(self.v.ContractError):
                    effective_limits(profile, limits)
        db.close()
        observer.close()

        reopened = self.ready()
        self.assertEqual(self.storage_checkpoint(reopened, task), before)
        self.assertEqual(tuple(reopened.iterdump()), before_database)
        raw = reopened.execute("SELECT config_json FROM tasks WHERE task_id=?", (task,)).fetchone()
        saved = json.loads(raw[0])
        self.assertEqual(saved, config)
        self.assertEqual(saved["limits"], stricter)
        effective = effective_limits(saved["profile"], saved["limits"])
        defaults = effective_limits(profile, {})
        for metric, ceiling in stricter.items():
            self.assertEqual(effective[metric], ceiling)
            self.assertLess(ceiling, defaults[metric])
        self.assertEqual(set(effective), set(defaults))
        self.assertEqual(len(effective), 7)

    def test_inconsistent_nested_metadata_never_reaches_journal(self):
        db, observer = self.ready(), self.connect()
        task = self.create(db)
        before = self.storage_checkpoint(observer, task)
        before_database = tuple(observer.iterdump())
        bad = InputViews({"tool_calls": 7}, items=(("tool_calls", 150),))
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.journal.append_event(db, task, "LIMITS_CONFIRMED", {"limits": bad}, NOW + 1)
        self.assertFalse(db.in_transaction)
        self.assertEqual(tuple(observer.iterdump()), before_database)
        db.close()
        observer.close()

        reopened = self.ready()
        self.assertEqual(self.storage_checkpoint(reopened, task), before)
        self.assertEqual(tuple(reopened.iterdump()), before_database)
        with self.journal.transaction(reopened):
            event = self.journal.append_event(reopened, task, "LIMITS_CONFIRMED",
                                              {"limits": InputViews({"tool_calls": 7})}, NOW + 2)
        self.assertEqual(self.journal.history(reopened, task)[-1], event)
        self.assertEqual(event.seq, 2)
        self.assertEqual(event.payload, {"limits": {"tool_calls": 7}})

    def preparation_fixture(self, db, label):
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), f"Chat-{label}", f"Workspace-{label}")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING, state.PREPARING))
        stage, binding = self.stage(db, task)
        with self.journal.transaction(db):
            attempt = self.attempts.begin_attempt(db, task, stage, binding, NOW + 5)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": attempt}, NOW + 5)
        return fence, version, stage, binding, attempt

    def enter_preparation_recovery(self, db, fence, version):
        state = self.v.State
        for offset, target in enumerate(
            (state.PAUSED, state.RECOVERING, state.NEEDS_INPUT, state.RECOVERING), 6
        ):
            version = self.journal.transition(db, fence, version, target, self.facts(), NOW + offset)
            if target is state.PAUSED:
                with self.journal.transaction(db):
                    self.journal.append_event(db, fence.task_id, "RECOVERY_OBSERVED", {}, NOW + offset)
        return version

    def verifying_fixture(self, db, label):
        state = self.v.State
        fence, version, _, _, attempt = self.preparation_fixture(db, label)
        version = self.journal.transition(db, fence, version, state.RUNNING, self.facts(), NOW + 6)
        with self.journal.transaction(db):
            self.attempts.finish_attempt(db, attempt, "SUCCEEDED", NOW + 7)
            self.journal.append_event(db, fence.task_id, "ATTEMPT_SUCCEEDED",
                                      {"attempt_id": attempt}, NOW + 7)
        version = self.journal.transition(db, fence, version, state.VERIFYING, self.facts(), NOW + 8)
        return fence, version

    def proof_checkpoint(self, db, task):
        rows = db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY stage_id,number,attempt_id",
                          (task,))
        return self.storage_checkpoint(db, task), [tuple(row) for row in rows]

    def assert_proof_rejected(self, db, observer, fence, version, current, target, evidence, before):
        from autopilot.state_guards import completion_allowed, validate_context
        from autopilot.transitions import validate_transition

        with self.subTest(api="A010.validate_context"):
            with self.assertRaises(self.v.ContractError):
                validate_context(target, evidence)
        if target is self.v.State.COMPLETED:
            with self.subTest(api="A010.completion_allowed"):
                self.assertIs(completion_allowed(evidence), False)
        with self.subTest(api="A011.validate_transition"):
            with self.assertRaises(self.v.ContractError):
                validate_transition(current, target, evidence)
        with self.subTest(api="A014.transition"):
            with self.assertRaises(self.v.ContractError):
                self.journal.transition(db, fence, version, target, evidence, NOW + 22)
            self.assertFalse(db.in_transaction)
            self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)

    def commit_coherent_proof(self, db, observer, fence, version, current, target, evidence):
        from autopilot.state_guards import completion_allowed, validate_context
        from autopilot.transitions import validate_transition

        task = fence.task_id
        prior_events = self.journal.history(observer, task)
        _, attempts = self.proof_checkpoint(observer, task)
        validate_context(target, evidence)
        if target is self.v.State.COMPLETED:
            self.assertIs(completion_allowed(evidence), True)
        validate_transition(current, target, evidence)
        self.assertEqual(self.journal.transition(db, fence, version, target, evidence, NOW + 23),
                         version + 1)
        after = self.journal.history(observer, task)
        self.assertEqual(after[:-1], prior_events)
        self.assertEqual(after[-1], self.v.Event(
            task, prior_events[-1].seq + 1, "STATE_CHANGED", NOW + 23,
            {"from": current.value, "to": target.value, "version": version + 1},
        ))
        self.assertEqual(self.proof_checkpoint(observer, task)[1], attempts)

    def test_completion_checks_each_original_key_projection_in_all_public_paths(self):
        db, observer = self.ready(), self.connect()
        state, check = self.v.State, self.v.CheckStatus
        fence, version = self.verifying_fixture(db, "identity-completion")
        before = self.proof_checkpoint(observer, fence.task_id)
        results = {"unit": check.PASSED, "lint": check.PASSED, "optional": check.FAILED}
        base = self.facts(review_required=True, reviewed=True, required_checks=["unit", "lint"],
                          results=results)

        for origin in IdentityViews.projections:
            for read_error in (False, True):
                options = dict(origin=origin, read_error=read_error)
                for field, rejected in (
                    ("reviewed", False),
                    ("required_checks", ["lint", "unit"]),
                ):
                    with self.subTest(field=field, origin=origin, read_error=read_error):
                        evidence = IdentityViews(base, field, conflict=rejected, **options)
                        self.assert_proof_rejected(
                            db, observer, fence, version, state.VERIFYING, state.COMPLETED, evidence, before
                        )
                with self.subTest(field="mandatory result", origin=origin, read_error=read_error):
                    evidence = dict(base, results=IdentityViews(results, "unit", conflict=check.FAILED,
                                                                **options))
                    self.assert_proof_rejected(
                        db, observer, fence, version, state.VERIFYING, state.COMPLETED, evidence, before
                    )
            with self.subTest(field="mandatory result, reverse", origin=origin):
                rejected_results = dict(results, unit=check.FAILED)
                evidence = dict(base, results=IdentityViews(rejected_results, "unit", origin=origin,
                                                            conflict=check.PASSED))
                self.assert_proof_rejected(
                    db, observer, fence, version, state.VERIFYING, state.COMPLETED, evidence, before
                )
        db.close()
        observer.close()

        reopened, observer = self.ready(), self.connect()
        self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)
        coherent = IdentityViews(dict(base, results=IdentityViews(results, "unit")), "required_checks")
        self.commit_coherent_proof(reopened, observer, fence, version,
                                   state.VERIFYING, state.COMPLETED, coherent)

    def test_recovery_checks_each_original_key_projection_in_all_public_paths(self):
        from autopilot.transitions import validate_transition

        db, observer = self.ready(), self.connect()
        state = self.v.State
        fence, version = self.verifying_fixture(db, "identity-recovery")
        version = self.journal.transition(db, fence, version, state.PAUSED, self.facts(), NOW + 9)
        with self.journal.transaction(db):
            self.journal.append_event(db, fence.task_id, "RECOVERY_OBSERVED", {}, NOW + 10)
        version = self.journal.transition(db, fence, version, state.RECOVERING, self.facts(), NOW + 11)
        before = self.proof_checkpoint(observer, fence.task_id)
        base = self.facts(reconciled=True, recovery_origin=state.VERIFYING)
        for origin in IdentityViews.projections:
            for read_error in (False, True):
                with self.subTest(origin=origin, read_error=read_error):
                    evidence = IdentityViews(base, "writers_stopped", origin=origin,
                                             conflict=False, read_error=read_error)
                    self.assert_proof_rejected(
                        db, observer, fence, version, state.RECOVERING, state.VERIFYING, evidence, before
                    )
        for field in ("reconciled", "recovery_origin"):
            bad_value = False if field == "reconciled" else state.PREPARING
            evidence = IdentityViews(base, field, origin="items", conflict=bad_value)
            with self.subTest(field=field):
                with self.assertRaises(self.v.ContractError):
                    validate_transition(state.RECOVERING, state.VERIFYING, evidence)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version, state.VERIFYING, evidence, NOW + 22)
                self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)
        mismatched_resume = dict(base, resume_existing_attempt=True)
        with self.assertRaises(self.v.ContractError):
            validate_transition(state.RECOVERING, state.VERIFYING, mismatched_resume)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, fence, version, state.VERIFYING, mismatched_resume, NOW + 22)
        self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)
        db.close()
        observer.close()

        reopened, observer = self.ready(), self.connect()
        self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)
        self.commit_coherent_proof(reopened, observer, fence, version, state.RECOVERING, state.VERIFYING,
                                   IdentityViews(base, "reconciled"))

    def test_preparing_resume_requires_same_valid_pre_wait_attempt(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        observations = {}
        for damage in ("missing", "closed", "ambiguous", "replaced", "attempt_id", "task_id", "stage_id"):
            with self.subTest(damage=damage):
                fence, version, stage, binding, aid = self.preparation_fixture(db, f"prep-{damage}")
                task = fence.task_id
                version = self.enter_preparation_recovery(db, fence, version)
                if damage == "missing":
                    db.execute("DELETE FROM attempts WHERE attempt_id=?", (aid,))
                elif damage == "closed":
                    with self.journal.transaction(db):
                        self.attempts.finish_attempt(db, aid, "FAILED", NOW + 10)
                        self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 10)
                elif damage == "ambiguous":
                    duplicate = self.v.new_id()
                    db.execute(
                        "INSERT INTO attempts(attempt_id,task_id,stage_id,number,status,binding_json,"
                        "started_ms,ended_ms) VALUES (?,?,?,2,'OPEN',?,?,NULL)",
                        (duplicate, task, stage, self.v.canonical_json(dict(binding, attempt_id=duplicate)),
                         NOW + 10),
                    )
                    self.assertEqual(len([r for r in self.attempts.attempt_history(db, task, stage)
                                          if r["status"] == "OPEN"]), 2)
                elif damage == "replaced":
                    with self.journal.transaction(db):
                        self.attempts.finish_attempt(db, aid, "FAILED", NOW + 10)
                        self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 10)
                        new = self.attempts.begin_attempt(db, task, stage, binding, NOW + 11)
                        self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": new}, NOW + 11)
                    self.assertNotEqual(new, aid)
                    active = [r for r in self.attempts.attempt_history(db, task, stage)
                              if r["status"] == "OPEN"]
                    self.assertEqual([r["attempt_id"] for r in active], [new])
                else:
                    saved = dict(binding, attempt_id=aid)
                    saved[damage] = self.v.new_id()
                    db.execute("UPDATE attempts SET binding_json=? WHERE attempt_id=?",
                               (self.v.canonical_json(saved), aid))
                before = self.proof_checkpoint(observer, task)
                observations[task] = before
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(
                        db, fence, version, state.PREPARING,
                        self.facts(reconciled=True, recovery_origin=state.PREPARING,
                                   resume_existing_attempt=True),
                        NOW + 22,
                    )
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
        db.close()
        observer.close()

        reopened = self.connect()
        for task, expected in observations.items():
            self.assertEqual(self.proof_checkpoint(reopened, task), expected)

    def test_journal_rejects_historical_recovery_exit_incompatible_with_origin(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-historical", "Work-historical")
        version = self.advance(db, fence, (state.ANALYZING, state.PAUSED, state.RECOVERING))
        version = self.journal.transition(
            db, fence, version, state.PLANNING,
            self.facts(reconciled=True, recovery_origin=state.ANALYZING), NOW + 5
        )
        self.assertEqual(self.journal.history(observer, task)[-1].payload["to"], "PLANNING")
        # Fault injection in the private fixture: individual edges and seq/version still fit,
        # but the stored productive exit cannot originate in ANALYZING.
        last = self.journal.history(observer, task)[-1]
        with self.journal.transaction(db):
            db.execute("UPDATE tasks SET state='PREPARING' WHERE task_id=?", (task,))
            db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                       (self.v.canonical_json(dict(last.payload, to="PREPARING")), task, last.seq))
        before = self.proof_checkpoint(observer, task)
        with self.assertRaises(self.v.ContractError):
            self.journal.history(observer, task)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.journal.append_event(db, task, "RECOVERY_OBSERVED", {}, NOW + 6)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, fence, version, state.RUNNING, self.facts(), NOW + 7)
        self.assertEqual(self.proof_checkpoint(observer, task), before)

    def test_corrupted_reconciliation_payload_cannot_extend_the_journal(self):
        db, observer = self.ready(), self.connect()
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        verify, _ = self.offline_verifier(db, fence, expiry, stopped=True)
        with self.journal.transaction(db):
            self.reconcile(db, fence, expiry, expiry, verify)
        current = self.acquire(db, task, self.v.new_id(), active[3], active[4], expiry + 1)
        event = self.journal.history(observer, task)[-1]
        self.assertEqual(event.kind, "OWNER_RECONCILED")
        db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                   (self.v.canonical_json(dict(event.payload, writers_stopped=1)), task, event.seq))
        before = self.proof_checkpoint(observer, task)
        with self.assertRaises(self.v.ContractError):
            self.journal.history(observer, task)
        with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
            self.journal.append_event(db, task, "RECOVERY_OBSERVED", {}, expiry + 2)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, current, 0, self.v.State.ANALYZING, self.facts(), expiry + 3)
        self.assertEqual(self.proof_checkpoint(observer, task), before)

    def test_transition_commit_error_preserves_task_attempts_and_history(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        fence, version, _, _, _ = self.preparation_fixture(db, "commit-failure")
        before = self.proof_checkpoint(observer, fence.task_id)
        refused = []

        def authorizer(op, name, unused, schema, source):
            if op == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
                refused.append(name)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(authorizer)
        try:
            with self.assertRaises((sqlite3.Error, self.v.ContractError)):
                self.journal.transition(db, fence, version, state.RUNNING, self.facts(), NOW + 6)
        finally:
            db.set_authorizer(None)
        self.assertEqual(refused, ["COMMIT"])
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.proof_checkpoint(observer, fence.task_id), before)
        self.assertEqual(self.journal.transition(db, fence, version, state.RUNNING, self.facts(),
                                                 NOW + 7), version + 1)

    def start_binding_case(self, db, label):
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), f"Chat-{label}", f"Workspace-{label}")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING, state.PREPARING))
        stage, binding = self.stage(db, task)
        return fence, version, stage, binding

    def begin_with_opening(self, db, task, stage, binding, now):
        attempt = self.attempts.begin_attempt(db, task, stage, binding, now)
        event = self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": attempt}, now)
        return attempt, event

    def test_preparation_persists_the_canonical_original_document_once(self):
        db, observer = self.ready(), self.connect()
        fence, _, stage, base = self.start_binding_case(db, "canonical-binding")
        task = fence.task_id
        before = self.proof_checkpoint(observer, task)
        history_before = self.journal.history(observer, task)
        cases = (
            ("between items", lambda: MovingValue("next_pair")),
            ("same value at lookup", lambda: MovingValue("indexed")),
            ("boolean versus integer", lambda: InputViews({"flag": True}, items=(("flag", 1),))),
            ("missing pair", lambda: InputViews({"flag": True, "marker": "test"},
                                                items=(("flag", True),))),
            ("nested read failure", lambda: IdentityViews(
                {"array": [1, 2]}, "array", origin="keys", read_error=True)),
        )
        for label, factory in cases:
            for gate, check in (
                ("canonical_json", self.v.canonical_json),
                ("digest", self.v.digest),
                ("Event", lambda document: self.v.Event(task, 1, "PREPARATION_OBSERVED",
                                                        NOW + 5, document)),
            ):
                with self.subTest(case=label, api=gate), self.assertRaises(self.v.ContractError):
                    check({"detail": factory()})
            with self.subTest(case=label, api="begin_attempt"):
                with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                    self.begin_with_opening(db, task, stage, dict(base, detail=factory()), NOW + 5)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
            with self.subTest(case=label, api="append_event"):
                with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                    self.journal.append_event(db, task, "PREPARATION_OBSERVED",
                                              {"detail": factory()}, NOW + 5)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
        db.close()
        observer.close()

        db, observer = self.ready(), self.connect()
        self.assertEqual(self.proof_checkpoint(observer, task), before)
        array = StoredListOrder([1, 2])
        pair = StoredTupleOrder(("left", "right"))
        shared = {"sample": ["marker"]}
        coherent = InputViews({"sample": ["marker"]}, items=(("sample", ["marker"]),))
        document = dict(base, detail={"array": array, "pair": pair, "left": shared,
                                      "right": shared, "observed": coherent})
        canonical = self.v.canonical_json(document)
        expected = json.loads(canonical)
        self.assertEqual(expected["detail"]["array"], [1, 2])
        self.assertEqual(expected["detail"]["pair"], ["left", "right"])
        self.assertEqual(expected["detail"]["left"], expected["detail"]["right"])
        self.assertEqual(expected["detail"]["left"], expected["detail"]["observed"])
        with self.journal.transaction(db):
            attempt, opening = self.begin_with_opening(db, task, stage, document, NOW + 6)
            self.assertEqual(self.proof_checkpoint(observer, task), before)
        rows = self.attempts.attempt_history(observer, task, stage)
        self.assertEqual([(r["attempt_id"], r["number"]) for r in rows], [(attempt, 1)])
        self.assertEqual(self.journal.history(observer, task), [*history_before, opening])
        raw = rows[0]["binding_json"]
        self.assertEqual(raw, self.v.canonical_json(dict(expected, attempt_id=attempt)))
        decoded = json.loads(raw)
        self.assertEqual(decoded.pop("attempt_id"), attempt)
        self.assertEqual(self.v.canonical_json(decoded), canonical)
        self.assertEqual(list.__getitem__(array, slice(None)), [1, 2])
        self.assertEqual(tuple.__getitem__(pair, slice(None)), ("left", "right"))
        self.assertNotIn("attempt_id", document)
        db.close()
        observer.close()

        reopened = self.ready()
        self.assertEqual(self.attempts.attempt_history(reopened, task, stage), rows)
        self.assertEqual(self.journal.history(reopened, task), [*history_before, opening])
        self.assertEqual(reopened.execute(
            "SELECT binding_json FROM attempts WHERE attempt_id=?", (attempt,)
        ).fetchone()[0], raw)

    def test_append_event_snapshots_original_nested_metadata(self):
        db, observer = self.ready(), self.connect()
        task = self.create(db)
        before = self.proof_checkpoint(observer, task)
        values = {"pair": StoredTupleOrder(("left", "right")), "array": StoredListOrder([1, 2])}
        data = {"detail": values}
        expected_raw = self.v.canonical_json(data)
        with self.journal.transaction(db):
            event = self.journal.append_event(db, task, "PREPARATION_OBSERVED", data, NOW + 1)
            self.assertEqual(self.proof_checkpoint(observer, task), before)
        self.assertEqual(self.journal.history(observer, task)[-1], event)
        self.assertEqual(event.payload, json.loads(expected_raw))
        self.assertEqual(event.payload["detail"], {"pair": ["left", "right"], "array": [1, 2]})
        db.close()
        observer.close()

        reopened = self.ready()
        row = reopened.execute("SELECT payload_json FROM events WHERE task_id=? AND seq=?",
                               (task, event.seq)).fetchone()
        self.assertEqual(row[0], expected_raw)
        self.assertEqual([e.kind for e in self.journal.history(reopened, task)],
                         ["CREATED", "PREPARATION_OBSERVED"])

    def test_journal_rejects_noncanonical_values_in_saved_metadata_consistently(self):
        db, observer = self.ready(), self.connect()
        state = self.v.State
        good = {"detail": {"z": chr(0x1F680), "a": ["valid"]}}
        invalid = (
            ("unicode value", json.dumps({"detail": {"nested": [chr(0xD800)]}})),
            ("unicode key", json.dumps({"detail": {chr(0xD800): "sample"}})),
            ("duplicate key", '{"detail":{"repeat":1,"repeat":2}}'),
            ("invalid JSON", '{"detail":['),
        )
        saved = {}
        for i, (label, raw) in enumerate(invalid):
            with self.subTest(payload=label):
                fence, version, _, _, _ = self.preparation_fixture(db, f"saved-metadata-{i}")
                task = fence.task_id
                with self.journal.transaction(db):
                    note = self.journal.append_event(db, task, "PREPARATION_OBSERVED", good, NOW + 6)
                # Same valid tree, different key order, whitespace and Unicode spelling.
                db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                           (json.dumps(good, sort_keys=False, ensure_ascii=True), task, note.seq))
                original = self.journal.history(observer, task)
                self.assertEqual(original[-1].payload, good)
                version = self.journal.transition(db, fence, version, state.RUNNING,
                                                  self.facts(), NOW + 7)
                running = self.journal.history(observer, task)
                self.assertEqual(running[:-1], original)
                self.assertEqual(running[-1], self.v.Event(
                    task, original[-1].seq + 1, "STATE_CHANGED", NOW + 7,
                    {"from": "PREPARING", "to": "RUNNING", "version": version},
                ))
                db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                           (raw, task, note.seq))
                before = self.proof_checkpoint(observer, task)
                saved[task] = before
                with self.assertRaises(self.v.ContractError):
                    self.journal.history(observer, task)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
                with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                    self.journal.append_event(db, task, "PREPARATION_OBSERVED", good, NOW + 8)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version, state.VERIFYING,
                                            self.facts(), NOW + 9)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
        db.close()
        observer.close()

        reopened = self.connect()
        for task, snapshot in saved.items():
            self.assertEqual(self.proof_checkpoint(reopened, task), snapshot)

    def test_preparing_recovery_rejects_invalid_unicode_anywhere_in_the_saved_binding(self):
        state = self.v.State
        for label, bad in (
            ("value", {"nested": [chr(0xD800)]}),
            ("key", {chr(0xD800): ["sample"]}),
        ):
            with self.subTest(payload=label):
                db, observer = self.ready(), self.connect()
                fence, version, stage, template = self.start_binding_case(db, f"binding-unicode-{label}")
                task = fence.task_id
                binding = dict(template, detail={"nested": [chr(0x1F680)]})
                with self.journal.transaction(db):
                    aid, opening = self.begin_with_opening(db, task, stage, binding, NOW + 5)
                version = self.enter_preparation_recovery(db, fence, version)
                original = self.attempts.attempt_history(observer, task, stage)
                raw = original[0]["binding_json"]
                document = json.loads(raw)
                self.assertEqual(document["detail"]["nested"], [chr(0x1F680)])
                document["detail"] = bad
                db.execute("UPDATE attempts SET binding_json=? WHERE attempt_id=?", (json.dumps(document), aid))
                before = self.proof_checkpoint(observer, task)
                facts = self.facts(reconciled=True, recovery_origin=state.PREPARING,
                                   resume_existing_attempt=True)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version, state.PREPARING, facts, NOW + 19)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.proof_checkpoint(observer, task), before)
                db.close()
                observer.close()

                db, observer = self.connect(), self.connect()
                self.assertEqual(self.proof_checkpoint(observer, task), before)
                # Restore precisely the valid fixture bytes, not a normalized copy.
                db.execute("UPDATE attempts SET binding_json=? WHERE attempt_id=?", (raw, aid))
                history = self.journal.history(observer, task)
                self.assertIn(opening, history)
                self.assertEqual(self.journal.transition(db, fence, version, state.PREPARING,
                                                         facts, NOW + 20), version + 1)
                self.assertEqual(self.attempts.attempt_history(observer, task, stage), original)
                after = self.journal.history(observer, task)
                self.assertEqual(after[:-1], history)
                self.assertEqual(after[-1], self.v.Event(
                    task, history[-1].seq + 1, "STATE_CHANGED", NOW + 20,
                    {"from": "RECOVERING", "to": "PREPARING", "version": version + 1},
                ))

    def intent_checkpoint(self, db, task):
        rows = db.execute(
            "SELECT r.* FROM requests AS r JOIN attempts AS a ON a.attempt_id=r.attempt_id "
            "WHERE a.task_id=? ORDER BY r.request_id", (task,),
        )
        return self.proof_checkpoint(db, task), [tuple(row) for row in rows]

    def test_bad_persisted_open_attempt_cannot_create_a_new_intent(self):
        db, observer = self.ready(), self.connect()
        kinds = ("ended OPEN", "negative start", "future start", "closed")
        fixtures = {kind: self.preparation_fixture(db, f"invalid-intent-{i}")
                    for i, kind in enumerate(kinds)}
        inputs = self.v.digest({"fixture": "intent"})
        saved = {}
        for case, (fence, _, _, _, aid) in fixtures.items():
            task = fence.task_id
            with self.subTest(case=case):
                if case == "ended OPEN":
                    db.execute("UPDATE attempts SET ended_ms=? WHERE attempt_id=?", (NOW + 6, aid))
                elif case == "negative start":
                    # Install an already-corrupted row in the disposable fixture, then
                    # restore normal CHECK enforcement before calling the real API.
                    db.execute("PRAGMA ignore_check_constraints=ON")
                    try:
                        db.execute("UPDATE attempts SET started_ms=-1 WHERE attempt_id=?", (aid,))
                    finally:
                        db.execute("PRAGMA ignore_check_constraints=OFF")
                    self.assertEqual(db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0)
                elif case == "future start":
                    db.execute("UPDATE attempts SET started_ms=? WHERE attempt_id=?", (NOW + 20, aid))
                else:
                    with self.journal.transaction(db):
                        self.attempts.finish_attempt(db, aid, "FAILED", NOW + 6)
                        self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 6)
                before = self.intent_checkpoint(observer, task)
                saved[task] = before
                with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
                    self.requests.reserve(db, aid, "send", inputs, NOW + 7)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.intent_checkpoint(observer, task), before)
                self.assertEqual(before[1], [])
        db.close()
        observer.close()

        reopened = self.connect()
        for task, expected in saved.items():
            self.assertEqual(self.intent_checkpoint(reopened, task), expected)

    def test_intent_at_exact_start_commits_once_and_is_not_reissued_after_closure(self):
        db, observer = self.ready(), self.connect()
        fence, _, stage, _, aid = self.preparation_fixture(db, "intent-start-boundary")
        task = fence.task_id
        created = self.attempts.attempt_history(observer, task, stage)[0]["started_ms"]
        self.assertEqual(created, NOW + 5)
        inputs = self.v.digest({"fixture": "intent"})
        before = self.intent_checkpoint(observer, task)
        history = self.journal.history(observer, task)

        with self.journal.transaction(db):
            rid, first = self.requests.reserve(db, aid, "send", inputs, created)
            self.assertIs(first, True)
            event = self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, created)
            self.assertIsNone(self.requests.lookup(observer, rid))
            self.assertEqual(self.intent_checkpoint(observer, task), before)
        intent = self.requests.lookup(observer, rid)
        self.assertEqual((intent["status"], intent["created_ms"]), ("INTENT", created))
        self.assertEqual(self.journal.history(observer, task), [*history, event])
        db.close()
        observer.close()

        db, observer = self.ready(), self.connect()
        restored = self.intent_checkpoint(observer, task)
        self.assertEqual(self.requests.lookup(observer, rid), intent)
        with self.journal.transaction(db):
            self.assertEqual(self.requests.reserve(db, aid, "send", inputs, NOW + 6), (rid, False))
        self.assertEqual(self.intent_checkpoint(observer, task), restored)
        with self.journal.transaction(db):
            self.attempts.finish_attempt(db, aid, "SUCCEEDED", NOW + 7)
            self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": aid}, NOW + 7)
        after_close = self.intent_checkpoint(observer, task)
        with self.journal.transaction(db):
            self.assertEqual(self.requests.reserve(db, aid, "send", inputs, NOW + 8), (rid, False))
        with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
            self.requests.reserve(db, aid, "send", self.v.digest({"changed": True}), NOW + 8)
        with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
            self.requests.reserve(db, aid, "another", inputs, NOW + 8)
        self.assertEqual(self.intent_checkpoint(observer, task), after_close)
        self.assertEqual(self.requests.lookup(observer, rid), intent)
        self.assertEqual(len(after_close[1]), 1)

    def test_explicit_early_required_checks_must_be_nonempty(self):
        from autopilot.state_guards import validate_context
        from autopilot.transitions import validate_transition

        db, observer = self.ready(), self.connect()
        state = self.v.State
        paths = (
            ((state.ANALYZING, state.PLANNING), state.PREPARING),
            ((state.ANALYZING, state.PLANNING, state.PREPARING, state.RUNNING), state.VERIFYING),
        )
        for (phases, target) in paths:
            for with_checks in (False, True):
                with self.subTest(target=target, with_checks=with_checks):
                    task = self.create(db)
                    label = f"{target.value}-{with_checks}"
                    fence = self.acquire(db, task, self.v.new_id(), f"Chat-{label}", f"Workspace-{label}")
                    version = self.advance(db, fence, phases)
                    before = self.proof_checkpoint(observer, task)
                    evidence = self.facts()
                    del evidence["required_checks"]
                    del evidence["results"]
                    self.assert_proof_rejected(
                        db, observer, fence, version, phases[-1], target,
                        dict(evidence, required_checks=[]), before,
                    )
                    if with_checks:
                        evidence["required_checks"] = ["unit"]
                    self.commit_coherent_proof(db, observer, fence, version, phases[-1], target, evidence)
                    validate_context(state.CANCELLED, {})
                    validate_transition(target, state.CANCELLED, {})
                    self.assertEqual(self.journal.transition(db, fence, version + 1, state.CANCELLED,
                                                             {}, NOW + 24), version + 2)

        fence, version = self.verifying_fixture(db, "completion-needs-checks")
        before = self.proof_checkpoint(observer, fence.task_id)
        missing = self.facts()
        del missing["required_checks"]
        for label, rejected in (
            ("missing", missing),
            ("empty", self.facts(required_checks=[])),
            ("failed", self.facts(results={"unit": self.v.CheckStatus.FAILED})),
        ):
            with self.subTest(completion=label):
                self.assert_proof_rejected(
                    db, observer, fence, version, state.VERIFYING, state.COMPLETED, rejected, before,
                )
        self.commit_coherent_proof(db, observer, fence, version, state.VERIFYING,
                                   state.COMPLETED, self.facts())

    def test_all_productive_recovery_targets_apply_the_same_resume_flag_rule(self):
        from autopilot.transitions import validate_transition

        db, observer = self.ready(), self.connect()
        state = self.v.State
        analyzing = (state.ANALYZING,)
        planning = (*analyzing, state.PLANNING)
        verifying = (*planning, state.PREPARING, state.RUNNING, state.VERIFYING)
        routes = (
            (analyzing, state.ANALYZING, {}),
            (analyzing, state.PLANNING, {}),
            (planning, state.PREPARING, {}),
            (verifying, state.VERIFYING, {}),
            (planning, state.APPROVAL_REQUIRED, {"approval_required": True, "approved": False}),
            (verifying, state.REVIEW_REQUIRED, {"review_required": True, "reviewed": False}),
            ((*planning, state.PREPARING), state.PREPARING, {}),
        )
        denied = {}
        for case, (phases, target, overrides) in enumerate(routes):
            origin = phases[-1]
            same_preparation = origin is target is state.PREPARING
            for flag in (None, False, True):
                with self.subTest(origin=origin, target=target, flag=flag):
                    label = f"resume-rule-{case}-{flag}"
                    if same_preparation:
                        fence, version, _, _, _ = self.preparation_fixture(db, label)
                        version = self.enter_preparation_recovery(db, fence, version)
                        self.assertEqual(len(self.proof_checkpoint(observer, fence.task_id)[1]), 1)
                    else:
                        task = self.create(db)
                        fence = self.acquire(db, task, self.v.new_id(),
                                             f"Chat-{label}", f"Workspace-{label}")
                        version = self.advance(db, fence, phases)
                        version = self.journal.transition(db, fence, version, state.RECOVERING,
                                                          self.facts(), NOW + 10)
                    task = fence.task_id
                    facts = self.facts(reconciled=True, recovery_origin=origin, **overrides)
                    if flag is not None:
                        facts["resume_existing_attempt"] = flag
                    before = self.proof_checkpoint(observer, task)
                    is_allowed = (flag is True) if same_preparation else (flag is not True)
                    if is_allowed:
                        self.commit_coherent_proof(db, observer, fence, version, state.RECOVERING,
                                                   target, facts)
                    else:
                        with self.assertRaises(self.v.ContractError):
                            validate_transition(state.RECOVERING, target, facts)
                        with self.assertRaises(self.v.ContractError):
                            self.journal.transition(db, fence, version, target, facts, NOW + 22)
                        self.assertFalse(db.in_transaction)
                        self.assertEqual(self.proof_checkpoint(observer, task), before)
                        denied[task] = before
        db.close()
        observer.close()

        reopened = self.ready()
        for task, unchanged in denied.items():
            self.assertEqual(self.proof_checkpoint(reopened, task), unchanged)

    def r6_connections(self, label):
        self.path = self.home / "autopilot" / f"r6-{label}.sqlite3"
        return self.ready(), self.connect()

    def r6_raw_storage(self, db):
        layout = {
            "tasks": "task_id project state version created_ms updated_ms config_json",
            "stages": "task_id stage_id spec_json",
            "attempts": "attempt_id task_id stage_id number status binding_json started_ms ended_ms",
            "events": "task_id seq kind at_ms payload_json",
            "budgets": "task_id metric limit_value used_value",
            "requests": "request_id attempt_id action input_digest status result_digest created_ms updated_ms",
            "owners": "task_id owner_id generation chat_key workspace_key expires_ms",
            "artifacts": "attempt_id name digest path",
            "decisions": "task_id decision_id kind binding_digest outcome at_ms",
        }
        result = {}
        for table, names in layout.items():
            projection = []
            for name in names.split():
                projection.extend((f"typeof({name})", f"CASE WHEN typeof({name}) IN ('text','blob') "
                                   f"THEN CAST({name} AS BLOB) ELSE {name} END"))
            rows = db.execute(f"SELECT {','.join(projection)} FROM {table}")
            result[table] = sorted((tuple(row) for row in rows), key=repr)
        return result

    def r6_corrupt_fixture(self, db, sql, args, *, relax_check=False):
        if not relax_check:
            db.execute(sql, args)
            return
        self.assertEqual(db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0)
        db.execute("PRAGMA ignore_check_constraints=ON")
        try:
            db.execute(sql, args)
        finally:
            db.execute("PRAGMA ignore_check_constraints=OFF")
        self.assertEqual(db.execute("PRAGMA ignore_check_constraints").fetchone()[0], 0)

    def r6_refusal(self, operation, *, marker=None, error_type=None):
        with self.assertRaises(error_type or self.v.ContractError) as denied:
            operation()
        if marker is not None:
            err = denied.exception
            self.assertFalse(marker in str(err))
            self.assertFalse(marker in "".join(traceback.format_exception(err)))

    def r6_assert_unaffected(self, db, before, changed):
        after = self.r6_raw_storage(db)
        self.assertEqual({k: v for k, v in after.items() if k not in changed},
                         {k: v for k, v in before.items() if k not in changed})
        return after

    def r6_reopen_snapshot(self, db, observer, expected):
        db.close()
        observer.close()
        reopened = self.connect()
        self.assertEqual(self.r6_raw_storage(reopened), expected)
        reopened.close()

    def r6_check_corrupted_journal(self, db, observer, fence, version, now, marker=None):
        task = fence.task_id
        before = self.r6_raw_storage(observer)
        factories = (db.text_factory, observer.text_factory)
        self.r6_refusal(lambda: self.journal.history(observer, task), marker=marker)
        self.assertEqual(self.r6_raw_storage(observer), before)

        def append():
            with self.journal.transaction(db):
                self.journal.append_event(db, task, "CHECKPOINT", {"nested": {"summary": "ok"}}, now)

        self.r6_refusal(append, marker=marker)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.r6_raw_storage(observer), before)
        self.r6_refusal(lambda: self.journal.transition(db, fence, version, self.v.State.RUNNING,
                                                       self.facts(), now), marker=marker)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertEqual((db.text_factory, observer.text_factory), factories)
        self.r6_reopen_snapshot(db, observer, before)

    def test_r6_metadata_policy_is_symmetric_on_append_read_and_transition(self):
        db, observer = self.r6_connections("metadata-policy")
        fence, version, _, _, _ = self.preparation_fixture(db, "r6-meta-policy")
        task = fence.task_id
        snapshot = self.r6_raw_storage(observer)
        marker = "R6_SYNTHETIC_METADATA_DIAGNOSTIC"
        forbidden = {"nested": {"prompt_text": marker}}

        def write_forbidden():
            with self.journal.transaction(db):
                self.journal.append_event(db, task, "CHECKPOINT", forbidden, NOW + 6)

        self.r6_refusal(write_forbidden, marker=marker)
        self.assertEqual(self.r6_raw_storage(observer), snapshot)
        valid = {"nested": {"summary": "sample", "glyph": chr(0x1F680)}}
        with self.journal.transaction(db):
            checkpoint = self.journal.append_event(db, task, "CHECKPOINT", valid, NOW + 6)
            self.assertEqual(self.r6_raw_storage(observer), snapshot)
        self.assertEqual(self.journal.history(observer, task)[-1], checkpoint)
        self.assertEqual(checkpoint.payload, valid)
        db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                   (self.v.canonical_json(forbidden), task, checkpoint.seq))
        self.r6_check_corrupted_journal(db, observer, fence, version, NOW + 7, marker)

    def test_r6_raw_sqlite_text_and_blob_faults_fail_closed_without_diagnostic_content(self):
        good = {"nested": {"summary": "sample", "glyph": chr(0x1F680)}}
        marker = "R6_SYNTHETIC_UNREADABLE_OR_UNKNOWN_STATE"
        invalid_value = b'{"nested":{"summary":"' + marker.encode("ascii") + bytes((255,)) + b'"}}'
        invalid_word = marker.encode("ascii") + bytes((255,))
        for i, (table, field, value, as_text, expected) in enumerate((
            ("events", "payload_json", invalid_value, True, "text"),
            ("events", "payload_json", self.v.canonical_json(good).encode("utf-8"), False, "blob"),
            ("events", "kind", invalid_word, True, "text"),
            ("tasks", "state", invalid_word, True, "text"),
            ("tasks", "state", marker, False, "text"),
        )):
            with self.subTest(table=table, field=field, description=i):
                db, observer = self.r6_connections(f"text-journal-{i}")
                self.assertEqual(db.execute("PRAGMA encoding").fetchone()[0].upper(), "UTF-8")
                fence, version, _, _, _ = self.preparation_fixture(db, f"r6-text-{i}")
                task = fence.task_id
                with self.journal.transaction(db):
                    checkpoint = self.journal.append_event(db, task, "CHECKPOINT", good, NOW + 6)
                self.assertEqual(self.journal.history(observer, task)[-1], checkpoint)
                encoded = "CAST(? AS TEXT)" if as_text else "?"
                where = "task_id=? AND seq=?" if table == "events" else "task_id=?"
                key = (task, checkpoint.seq) if table == "events" else (task,)
                self.r6_corrupt_fixture(db, f"UPDATE {table} SET {field}={encoded} WHERE {where}",
                                        (value, *key), relax_check=(expected == "blob" or field == "state"))
                observed = observer.execute(
                    f"SELECT typeof({field}),CAST({field} AS BLOB) FROM {table} WHERE {where}", key
                ).fetchone()
                self.assertEqual(tuple(observed), (expected, value.encode("ascii") if type(value) is str
                                                   else value))
                self.r6_check_corrupted_journal(db, observer, fence, version, NOW + 7, marker)

    def test_r6_recovery_rejects_bad_raw_binding_or_attempt_identity(self):
        state = self.v.State
        marker = "R6_SYNTHETIC_BAD_ATTEMPT_TEXT"
        broken_text = b'{"extra":"' + marker.encode("ascii") + bytes((255,)) + b'"}'
        broken_id = marker.encode("ascii") + bytes((255,))
        for i, field in enumerate(("binding TEXT", "binding BLOB", "attempt ID TEXT")):
            with self.subTest(field=field):
                db, observer = self.r6_connections(f"text-attempt-{i}")
                self.assertEqual(db.execute("PRAGMA encoding").fetchone()[0].upper(), "UTF-8")
                fence, version, _, binding, aid = self.preparation_fixture(db, f"r6-attempt-{i}")
                version = self.enter_preparation_recovery(db, fence, version)
                if field == "binding TEXT":
                    column, value, slot, kind = "binding_json", broken_text, "CAST(? AS TEXT)", "text"
                elif field == "binding BLOB":
                    column = "binding_json"
                    value = self.v.canonical_json(dict(binding, attempt_id=aid)).encode("utf-8")
                    slot, kind = "?", "blob"
                else:
                    column, value, slot, kind = "attempt_id", broken_id, "CAST(? AS TEXT)", "text"
                self.r6_corrupt_fixture(db, f"UPDATE attempts SET {column}={slot} WHERE attempt_id=?",
                                        (value, aid), relax_check=(kind == "blob"))
                row = observer.execute(
                    f"SELECT typeof({column}),CAST({column} AS BLOB) FROM attempts WHERE task_id=?",
                    (fence.task_id,),
                ).fetchone()
                self.assertEqual(tuple(row), (kind, value))
                before = self.r6_raw_storage(observer)
                facts = self.facts(reconciled=True, recovery_origin=state.PREPARING,
                                   resume_existing_attempt=True)
                self.r6_refusal(lambda: self.journal.transition(db, fence, version, state.PREPARING,
                                                               facts, NOW + 20), marker=marker)
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.r6_raw_storage(observer), before)
                self.r6_reopen_snapshot(db, observer, before)

    def test_r6_bad_saved_metadata_blocks_expired_owner_release_atomically(self):
        db, observer = self.r6_connections("owner-metadata")
        fence, active = self.expired_owner(db)
        task, expiry = fence.task_id, active[2]
        with self.journal.transaction(db):
            checkpoint = self.journal.append_event(db, task, "CHECKPOINT",
                                                   {"nested": {"summary": "sample"}}, expiry - 1)
        marker = "R6_SYNTHETIC_LEASE_DIAGNOSTIC"
        db.execute("UPDATE events SET payload_json=? WHERE task_id=? AND seq=?",
                   (self.v.canonical_json({"nested": {"prompt_text": marker}}), task, checkpoint.seq))
        before = self.r6_raw_storage(observer)
        verifies, _ = self.offline_verifier(db, fence, expiry, stopped=True)

        def release():
            with self.journal.transaction(db):
                self.reconcile(db, fence, expiry, expiry, verifies)

        self.r6_refusal(release, marker=marker)
        self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertEqual(self.owner_record(observer, task), active)
        self.r6_reopen_snapshot(db, observer, before)

    def r6_timing_fixture(self, db, label, now):
        fence, version, stage, binding = self.start_binding_case(db, label)
        task = fence.task_id
        with self.journal.transaction(db):
            aid, _ = self.begin_with_opening(db, task, stage, binding, now)
            db.execute("INSERT INTO budgets(task_id,metric,limit_value,used_value) VALUES (?,?,?,?)",
                       (task, "tool_calls", 10, 4))
        state = self.v.State
        version = self.journal.transition(db, fence, version, state.PAUSED, self.facts(), now)
        version = self.journal.transition(db, fence, version, state.RECOVERING, self.facts(), now)
        return fence, version, stage, binding, aid

    def r6_same_history_plus_one(self, reader, task, history, kind, now, payload):
        expected = self.v.Event(task, history[-1].seq + 1, kind, now, payload)
        self.assertEqual(self.journal.history(reader, task), [*history, expected])

    def test_r6_one_attempt_time_domain_for_resume_finish_and_first_reserve(self):
        now, state = NOW + 20, self.v.State
        cases = (
            (0, None, "OPEN", True),
            (now, None, "OPEN", True),
            (now + 1, None, "OPEN", False),
            (-1, None, "OPEN", False),
            (0.5, None, "OPEN", False),
            (now, now, "OPEN", False),
            (now, now, "FAILED", False),
        )
        digest = self.v.digest({"fixture": "time-domain"})
        facts = self.facts(reconciled=True, recovery_origin=state.PREPARING, resume_existing_attempt=True)
        for operation in ("resume", "finish", "reserve"):
            for i, (start, end, status, valid) in enumerate(cases):
                with self.subTest(operation=operation, start=start, end=end, status=status):
                    db, observer = self.r6_connections(f"attempt-time-{operation}-{i}")
                    fence, version, stage, _, aid = self.r6_timing_fixture(db, f"r6-{operation}-{i}", now)
                    task = fence.task_id
                    if status == "FAILED":
                        with self.journal.transaction(db):
                            self.attempts.finish_attempt(db, aid, "FAILED", now)
                            self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, now)
                    else:
                        self.r6_corrupt_fixture(db, "UPDATE attempts SET started_ms=?,ended_ms=? WHERE attempt_id=?",
                                                (start, end, aid), relax_check=(type(start) is float))
                    row = observer.execute("SELECT typeof(started_ms),started_ms,ended_ms,status "
                                           "FROM attempts WHERE attempt_id=?", (aid,)).fetchone()
                    self.assertEqual(tuple(row), ("real" if type(start) is float else "integer",
                                                  start, end, status))
                    before = self.r6_raw_storage(observer)
                    if not valid:
                        if operation == "resume":
                            self.r6_refusal(lambda: self.journal.transition(db, fence, version,
                                                                           state.PREPARING, facts, now))
                        elif operation == "finish":
                            with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
                                self.attempts.finish_attempt(db, aid, "SUCCEEDED", now)
                        else:
                            with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
                                self.requests.reserve(db, aid, "send", digest, now)
                        self.assertFalse(db.in_transaction)
                        self.assertEqual(self.r6_raw_storage(observer), before)
                        self.r6_reopen_snapshot(db, observer, before)
                        continue

                    history = self.journal.history(observer, task)
                    if operation == "resume":
                        self.assertEqual(self.journal.transition(db, fence, version,
                                                                 state.PREPARING, facts, now), version + 1)
                        self.r6_same_history_plus_one(
                            observer, task, history, "STATE_CHANGED", now,
                            {"from": "RECOVERING", "to": "PREPARING", "version": version + 1},
                        )
                        after = self.r6_assert_unaffected(observer, before, {"tasks", "events"})
                    elif operation == "finish":
                        old = self.attempts.attempt_history(observer, task, stage)[0]
                        with self.journal.transaction(db):
                            self.attempts.finish_attempt(db, aid, "SUCCEEDED", now)
                            self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": aid}, now)
                            self.assertEqual(self.r6_raw_storage(observer), before)
                        self.assertEqual(self.attempts.attempt_history(observer, task, stage),
                                         [dict(old, status="SUCCEEDED", ended_ms=now)])
                        self.r6_same_history_plus_one(observer, task, history, "ATTEMPT_SUCCEEDED", now,
                                                      {"attempt_id": aid})
                        after = self.r6_assert_unaffected(observer, before, {"attempts", "events"})
                    else:
                        with self.journal.transaction(db):
                            rid, first = self.requests.reserve(db, aid, "send", digest, now)
                            self.assertIs(first, True)
                            self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, now)
                            self.assertEqual(self.r6_raw_storage(observer), before)
                        saved = self.requests.lookup(observer, rid)
                        self.assertEqual((saved["status"], saved["input_digest"], saved["created_ms"]),
                                         ("INTENT", digest, now))
                        self.r6_same_history_plus_one(observer, task, history, "RESERVED", now,
                                                      {"request_id": rid})
                        after = self.r6_assert_unaffected(observer, before, {"requests", "events"})
                        self.assertEqual(len(after["requests"]), 1)
                    self.r6_reopen_snapshot(db, observer, after)
                    if operation == "reserve":
                        reopened = self.connect()
                        with self.journal.transaction(reopened):
                            self.assertEqual(self.requests.reserve(reopened, aid, "send", digest, now + 1),
                                             (rid, False))
                        self.assertEqual(self.r6_raw_storage(reopened), after)
                        reopened.close()

    def test_r6_resume_counts_both_open_attempts_before_checking_their_times(self):
        db, observer = self.r6_connections("two-open")
        now, state = NOW + 20, self.v.State
        fence, version, stage, binding, aid = self.r6_timing_fixture(db, "r6-two-open", now)
        task = fence.task_id
        second = self.v.new_id()
        db.execute(
            "INSERT INTO attempts(attempt_id,task_id,stage_id,number,status,binding_json,started_ms,ended_ms) "
            "VALUES (?,?,?,2,'OPEN',?,?,NULL)",
            (second, task, stage, self.v.canonical_json(dict(binding, attempt_id=second)), now + 1),
        )
        self.assertEqual([tuple(r) for r in observer.execute(
            "SELECT attempt_id,started_ms FROM attempts WHERE task_id=? AND status='OPEN' ORDER BY number",
            (task,),
        )], [(aid, now), (second, now + 1)])
        before = self.r6_raw_storage(observer)
        facts = self.facts(reconciled=True, recovery_origin=state.PREPARING, resume_existing_attempt=True)
        with self.assertRaises(self.v.ContractError):
            self.journal.transition(db, fence, version, state.PREPARING, facts, now)
        self.assertEqual(self.r6_raw_storage(observer), before)
        self.r6_reopen_snapshot(db, observer, before)

    def test_r6_first_acknowledgement_uses_the_same_sqlite_time_domain(self):
        now = NOW + 20
        inputs, result = self.v.digest({"fixture": "intent"}), self.v.digest({"fixture": "receipt"})
        for i, (created, valid) in enumerate(((0, True), (now, True), (now + 1, False),
                                             (-1, False), (0.5, False))):
            with self.subTest(created_ms=created):
                db, observer = self.r6_connections(f"ack-time-{i}")
                fence, _, _, _, aid = self.r6_timing_fixture(db, f"r6-ack-time-{i}", now)
                task = fence.task_id
                with self.journal.transaction(db):
                    rid, first = self.requests.reserve(db, aid, "send", inputs, now)
                    self.assertIs(first, True)
                    self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, now)
                self.r6_corrupt_fixture(db, "UPDATE requests SET created_ms=?,updated_ms=? WHERE request_id=?",
                                        (created, max(created, now), rid), relax_check=(type(created) is float))
                row = observer.execute("SELECT typeof(created_ms),created_ms,status,result_digest "
                                       "FROM requests WHERE request_id=?", (rid,)).fetchone()
                self.assertEqual(tuple(row), ("real" if type(created) is float else "integer",
                                              created, "INTENT", None))
                before = self.r6_raw_storage(observer)
                if not valid:
                    with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
                        self.requests.acknowledge(db, rid, inputs, result, now)
                    self.assertFalse(db.in_transaction)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                    self.r6_reopen_snapshot(db, observer, before)
                    continue
                old = self.requests.lookup(observer, rid)
                history = self.journal.history(observer, task)
                with self.journal.transaction(db):
                    self.requests.acknowledge(db, rid, inputs, result, now)
                    self.journal.append_event(db, task, "ACKNOWLEDGED", {"request_id": rid}, now)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                self.assertEqual(self.requests.lookup(observer, rid),
                                 dict(old, status="ACKNOWLEDGED", result_digest=result, updated_ms=now))
                self.r6_same_history_plus_one(observer, task, history, "ACKNOWLEDGED", now,
                                              {"request_id": rid})
                after = self.r6_assert_unaffected(observer, before, {"requests", "events"})
                self.assertEqual(len(after["requests"]), 1)
                self.r6_reopen_snapshot(db, observer, after)
                reopened = self.connect()
                with self.journal.transaction(reopened):
                    self.requests.acknowledge(reopened, rid, inputs, result, now - 1)
                self.assertEqual(self.r6_raw_storage(reopened), after)
                reopened.close()

    def test_r6_attempts_address_exact_text_without_custom_adapter_hooks(self):
        db, observer = self.r6_connections("attempt-identifiers")
        left, _, stage, binding = self.start_binding_case(db, "r6-id-left")
        right, _, other_stage, other_binding = self.start_binding_case(db, "r6-id-right")
        task, neighbor = left.task_id, right.task_id
        now = NOW + 20
        with self.journal.transaction(db):
            other_aid, _ = self.begin_with_opening(db, neighbor, other_stage, other_binding, now)
        left_arg, stage_arg = NeverAdaptText(task), NeverAdaptText(stage)
        other_before = self.proof_checkpoint(observer, neighbor)
        before = self.r6_raw_storage(observer)
        with self.journal.transaction(db):
            aid = self.attempts.begin_attempt(db, left_arg, stage_arg, binding, now)
            self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, now)
            self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertNotEqual(aid, other_aid)
        rows = self.attempts.attempt_history(observer, left_arg, stage_arg)
        self.assertEqual([(r["task_id"], r["stage_id"], r["attempt_id"], r["status"]) for r in rows],
                         [(task, stage, aid, "OPEN")])
        self.assertEqual(self.proof_checkpoint(observer, neighbor), other_before)

        attempt_arg, status_arg = NeverAdaptText(aid), NeverAdaptText("SUCCEEDED")
        history = self.journal.history(observer, task)
        old = self.r6_raw_storage(observer)
        with self.journal.transaction(db):
            self.attempts.finish_attempt(db, attempt_arg, status_arg, now + 1)
            self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": aid}, now + 1)
            self.assertEqual(self.r6_raw_storage(observer), old)
        self.assertEqual(self.attempts.attempt_history(observer, left_arg, stage_arg),
                         [dict(rows[0], status="SUCCEEDED", ended_ms=now + 1)])
        self.r6_same_history_plus_one(observer, task, history, "ATTEMPT_SUCCEEDED", now + 1,
                                      {"attempt_id": aid})
        self.assertEqual(self.proof_checkpoint(observer, neighbor), other_before)
        after = self.r6_assert_unaffected(observer, old, {"attempts", "events"})
        for value in (NeverAdaptText(""), NeverAdaptText(chr(0xD800))):
            with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                self.attempts.begin_attempt(db, left_arg, value, binding, now + 2)
            self.assertEqual(value.hook_calls, [])
            self.assertEqual(self.r6_raw_storage(observer), after)
        for arg in (left_arg, stage_arg, attempt_arg, status_arg):
            self.assertEqual(arg.hook_calls, [])
        self.r6_reopen_snapshot(db, observer, after)

    def test_r6_requests_address_exact_text_without_custom_adapter_hooks(self):
        db, observer = self.r6_connections("request-identifiers")
        left, _, _, _, own_aid = self.preparation_fixture(db, "r6-id-request-left")
        right, _, _, _, neighbor_aid = self.preparation_fixture(db, "r6-id-request-right")
        task, neighbor = left.task_id, right.task_id
        now = NOW + 20
        inputs = self.v.digest({"fixture": "primary"})
        alternative = self.v.digest({"fixture": "separate"})
        result = self.v.digest({"fixture": "receipt"})
        with self.journal.transaction(db):
            same_attempt, first = self.requests.reserve(db, own_aid, "separate", alternative, now)
            self.assertIs(first, True)
            self.journal.append_event(db, task, "RESERVED", {"request_id": same_attempt}, now)
            same_action, first = self.requests.reserve(db, neighbor_aid, "send", alternative, now)
            self.assertIs(first, True)
            self.journal.append_event(db, neighbor, "RESERVED", {"request_id": same_action}, now)
        others = {rid: self.requests.lookup(observer, rid) for rid in (same_attempt, same_action)}
        neighbor_before = self.proof_checkpoint(observer, neighbor)
        attempt_arg = NeverAdaptText(own_aid)
        action_arg = NeverAdaptText("send")
        input_arg = NeverAdaptText(inputs)
        before = self.r6_raw_storage(observer)
        with self.journal.transaction(db):
            rid, first = self.requests.reserve(db, attempt_arg, action_arg, input_arg, now)
            self.assertIs(first, True)
            self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, now)
            self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertNotIn(rid, others)
        request_arg, result_arg = NeverAdaptText(rid), NeverAdaptText(result)
        row = self.requests.lookup(observer, request_arg)
        self.assertEqual((row["attempt_id"], row["action"], row["input_digest"]),
                         (own_aid, "send", inputs))
        history = self.journal.history(observer, task)
        before = self.r6_raw_storage(observer)
        with self.journal.transaction(db):
            self.requests.acknowledge(db, request_arg, input_arg, result_arg, now + 1)
            self.journal.append_event(db, task, "ACKNOWLEDGED", {"request_id": rid}, now + 1)
            self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertEqual(self.requests.lookup(observer, request_arg),
                         dict(row, status="ACKNOWLEDGED", result_digest=result, updated_ms=now + 1))
        self.r6_same_history_plus_one(observer, task, history, "ACKNOWLEDGED", now + 1,
                                      {"request_id": rid})
        self.assertEqual({key: self.requests.lookup(observer, key) for key in others}, others)
        self.assertEqual(self.proof_checkpoint(observer, neighbor), neighbor_before)
        after = self.r6_assert_unaffected(observer, before, {"requests", "events"})
        for arg in (NeverAdaptText(""), NeverAdaptText(chr(0xD800))):
            with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                self.requests.acknowledge(db, arg, input_arg, result_arg, now + 2)
            self.assertEqual(arg.hook_calls, [])
            self.assertEqual(self.r6_raw_storage(observer), after)
        self.r6_reopen_snapshot(db, observer, after)
        reopened = self.connect()
        with self.journal.transaction(reopened):
            self.assertEqual(self.requests.reserve(reopened, attempt_arg, action_arg, input_arg, now + 2),
                             (rid, False))
        self.assertEqual(self.r6_raw_storage(reopened), after)
        reopened.close()
        for arg in (attempt_arg, action_arg, input_arg, request_arg, result_arg):
            self.assertEqual(arg.hook_calls, [])

    def r7_count_changes(self, db, enabled):
        db.execute(f"PRAGMA count_changes={int(enabled)}").fetchall()
        row = db.execute("PRAGMA count_changes").fetchone()
        self.assertIsNotNone(row, f"SQLite {sqlite3.sqlite_version}: count_changes unavailable")
        self.assertEqual(row[0], int(enabled))

    def r7_reserve_with_event(self, db, task, attempt, inputs, now):
        rid, first = self.requests.reserve(db, attempt, "send", inputs, now)
        self.assertIs(type(first), bool)
        if first:
            self.journal.append_event(db, task, "RESERVED", {"request_id": rid}, now)
        return rid, first

    def r7_ack_with_event(self, db, task, rid, inputs, result, now):
        saved = self.requests.lookup(db, rid)
        self.assertIsNotNone(saved)
        self.requests.acknowledge(db, rid, inputs, result, now)
        if saved["status"] == "INTENT":
            self.journal.append_event(db, task, "ACKNOWLEDGED", {"request_id": rid}, now)

    def test_r7_count_changes_preserves_the_full_committed_storage_workflow(self):
        state = self.v.State
        for enabled in (False, True):
            with self.subTest(count_changes=enabled):
                db, observer = self.r6_connections(f"c1-{int(enabled)}")
                self.r7_count_changes(db, enabled)
                now = NOW
                task = self.create(db)
                owner_id = self.v.new_id()
                chat, work = "Chat-c1", "Workspace-c1"
                before = self.r6_raw_storage(observer)
                with self.journal.transaction(db):
                    fence = self.owners.claim(db, task, owner_id, chat, work, now + 1, 40)
                    self.journal.append_event(db, task, "CLAIMED", {"generation": fence.generation}, now + 1)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                self.assertEqual(self.owner_record(observer, task),
                                 (owner_id, fence.generation, now + 41, chat, work))
                with self.journal.transaction(db):
                    self.owners.renew(db, fence, now + 2, 40)
                    self.journal.append_event(db, task, "RENEWED", {"generation": fence.generation}, now + 2)
                self.assertEqual(self.owner_record(observer, task),
                                 (owner_id, fence.generation, now + 42, chat, work))

                version = 0
                for i, target in enumerate((state.ANALYZING, state.PLANNING, state.PREPARING), 3):
                    version = self.journal.transition(db, fence, version, target, self.facts(), now + i)
                stale = self.r6_raw_storage(observer)
                with self.assertRaises(self.v.ContractError):
                    self.journal.transition(db, fence, version - 1, state.RUNNING, self.facts(), now + 5)
                self.assertEqual(self.r6_raw_storage(observer), stale)

                stage = self.v.new_id()
                # Finalize the fixture-only INSERT so this test isolates production DML.
                with self.journal.transaction(db):
                    db.execute("INSERT INTO stages(task_id,stage_id,spec_json) VALUES (?,?,?)",
                               (task, stage, self.v.canonical_json({"goal": "fixture"}))).fetchall()
                dig = self.v.digest
                binding = dict(task_id=task, stage_id=stage, source_commit="a" * 40,
                               baseline=dig("baseline"), image_id="sha256:" + dig("image"),
                               plan_digest=dig("plan"), policy_digest=dig("policy"),
                               checks_digest=dig("checks"), verifier_digest=dig("verifier"),
                               candidate_digest=dig("candidate"), patch_digest=dig("patch"))
                staged = self.r6_raw_storage(observer)

                def open_attempt():
                    with self.journal.transaction(db):
                        return self.begin_with_opening(db, task, stage, binding, now + 6)

                self.rejected_event(db, open_attempt)
                self.assertEqual(self.r6_raw_storage(observer), staged)
                db.execute("""CREATE TEMP TRIGGER c1_ignore_open BEFORE INSERT ON main.events
                    WHEN NEW.kind = 'ATTEMPT_OPENED' BEGIN SELECT RAISE(IGNORE); END""")
                try:
                    with self.assertRaises(self.v.ContractError):
                        open_attempt()
                finally:
                    db.execute("DROP TRIGGER c1_ignore_open")
                self.assertEqual(self.r6_raw_storage(observer), staged)
                with self.journal.transaction(db):
                    aid, opened = self.begin_with_opening(db, task, stage, binding, now + 6)
                    self.assertEqual(self.r6_raw_storage(observer), staged)
                self.assertEqual(opened.payload, {"attempt_id": aid})
                self.assertEqual([(r["attempt_id"], r["number"], r["status"])
                                  for r in self.attempts.attempt_history(observer, task, stage)],
                                 [(aid, 1, "OPEN")])

                inputs = self.v.digest({"fixture": "request"})
                outcome = self.v.digest({"fixture": "receipt"})
                before = self.r6_raw_storage(observer)
                with self.journal.transaction(db):
                    rid, first = self.r7_reserve_with_event(db, task, aid, inputs, now + 7)
                    self.assertIs(first, True)
                    self.assertIsNone(self.requests.lookup(observer, rid))
                    self.assertEqual(self.r6_raw_storage(observer), before)
                intent = self.requests.lookup(observer, rid)
                self.assertEqual((intent["status"], intent["attempt_id"], intent["input_digest"]),
                                 ("INTENT", aid, inputs))
                before = self.r6_raw_storage(observer)
                with self.journal.transaction(db):
                    self.r7_ack_with_event(db, task, rid, inputs, outcome, now + 8)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                receipt = self.requests.lookup(observer, rid)
                self.assertEqual(receipt, dict(intent, status="ACKNOWLEDGED", result_digest=outcome,
                                               updated_ms=now + 8))
                before = self.r6_raw_storage(observer)
                with self.journal.transaction(db):
                    self.assertEqual(self.r7_reserve_with_event(db, task, aid, inputs, now + 9), (rid, False))
                    self.r7_ack_with_event(db, task, rid, inputs, outcome, now + 7)
                with self.assertRaises(self.v.ConflictError), self.journal.transaction(db):
                    self.r7_ack_with_event(db, task, rid, inputs, self.v.digest({"other": True}), now + 9)
                self.assertEqual(self.r6_raw_storage(observer), before)

                before = self.r6_raw_storage(observer)
                with self.journal.transaction(db):
                    self.attempts.finish_attempt(db, aid, "SUCCEEDED", now + 9)
                    self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": aid}, now + 9)
                    self.owners.release(db, fence, now + 10)
                    self.journal.append_event(db, task, "RELEASED", {}, now + 10)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                completed = self.attempts.attempt_history(observer, task, stage)
                self.assertEqual([(r["attempt_id"], r["number"], r["status"], r["ended_ms"])
                                  for r in completed], [(aid, 1, "SUCCEEDED", now + 9)])
                self.assertEqual(self.owner_record(observer, task),
                                 (owner_id, fence.generation, 0, None, None))

                with self.journal.transaction(db):
                    current = self.owners.claim(db, task, owner_id, chat, work, now + 11, 20)
                    self.journal.append_event(db, task, "CLAIMED", {"generation": current.generation},
                                              now + 11)
                self.assertEqual(current.generation, fence.generation + 1)
                expiry = now + 31
                active = (owner_id, current.generation, expiry, chat, work)
                self.assertEqual(self.owner_record(observer, task), active)
                before = self.r6_raw_storage(observer)
                with self.assertRaises(self.v.ContractError), self.journal.transaction(db):
                    self.owners.renew(db, current, expiry, 20)
                self.assertEqual(self.r6_raw_storage(observer), before)

                verify, calls = self.offline_verifier(db, current, expiry, stopped=True)

                def reconcile():
                    with self.journal.transaction(db):
                        self.reconcile(db, current, expiry, expiry, verify)

                self.rejected_event(db, reconcile)
                self.assertEqual(calls, [(current, expiry)])
                self.assertEqual(self.r6_raw_storage(observer), before)
                verify, calls = self.offline_verifier(db, current, expiry, stopped=True)
                with self.journal.transaction(db):
                    self.reconcile(db, current, expiry, expiry, verify)
                    self.assertEqual(self.r6_raw_storage(observer), before)
                self.assertEqual(calls, [(current, expiry)])
                self.assertEqual(self.owner_record(observer, task),
                                 (owner_id, current.generation, 0, None, None))

                history = self.journal.history(observer, task)
                self.assertEqual([e.seq for e in history], list(range(1, len(history) + 1)))
                self.assertEqual([e.kind for e in history], [
                    "CREATED", "CLAIMED", "RENEWED", "STATE_CHANGED", "STATE_CHANGED", "STATE_CHANGED",
                    "ATTEMPT_OPENED", "RESERVED", "ACKNOWLEDGED", "ATTEMPT_SUCCEEDED",
                    "RELEASED", "CLAIMED", "OWNER_RECONCILED",
                ])
                self.assertEqual(history[-1].payload, self.reconciliation_payload(current, expiry))
                self.assertEqual(self.persisted(observer, task)[0], ("PREPARING", 3))
                self.assertEqual(self.requests.lookup(observer, rid), receipt)
                self.assertEqual(db.execute("PRAGMA count_changes").fetchone()[0], int(enabled))
                final = self.r6_raw_storage(observer)
                self.assertEqual(len(final["attempts"]), 1)
                self.assertEqual(len(final["requests"]), 1)
                self.r6_reopen_snapshot(db, observer, final)
                reopened = self.connect()
                self.r7_count_changes(reopened, enabled)
                self.assertEqual(self.journal.history(reopened, task), history)
                self.assertEqual(self.attempts.attempt_history(reopened, task, stage), completed)
                with self.journal.transaction(reopened):
                    self.assertEqual(self.r7_reserve_with_event(reopened, task, aid, inputs, expiry + 1),
                                     (rid, False))
                    self.r7_ack_with_event(reopened, task, rid, inputs, outcome, now + 7)
                self.assertEqual(self.r6_raw_storage(reopened), final)
                reopened.close()

    def r7_v1_wire(self, payload):
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

    def r7_seed_saved_checkpoint(self, db, task, payload, now):
        # Offline fixture: the previously defined v1 wire form, not a call to the current codec.
        old = self.persisted(db, task)[1]
        seq = old[-1][0] + 1
        raw = self.r7_v1_wire(payload)
        with self.journal.transaction(db):
            db.execute("INSERT INTO events(task_id,seq,kind,at_ms,payload_json) VALUES (?,?,?,?,?)",
                       (task, seq, "CHECKPOINT", now, raw)).fetchall()
        return seq, raw

    def r7_wire_rows(self, db, task):
        return [tuple(row) for row in db.execute(
            "SELECT seq,kind,at_ms,typeof(payload_json),CAST(payload_json AS BLOB) "
            "FROM events WHERE task_id=? ORDER BY seq", (task,),
        )]

    def test_r7_wide_current_v1_checkpoint_written_in_exact_wire_format(self):
        from hashlib import sha256

        now = NOW + 20
        payload = {"samples": [0] * 44_000}
        expected = self.r7_v1_wire(payload)
        self.assertEqual(self.v.canonical_json(payload), expected)
        self.assertEqual(self.v.digest(payload), sha256(expected.encode("utf-8")).hexdigest())

        writer, observer = self.r6_connections("c2-current")
        fence, _, _, _, _ = self.preparation_fixture(writer, "c2-current")
        with self.journal.transaction(writer):
            checkpoint = self.journal.append_event(writer, fence.task_id, "CHECKPOINT", payload, now)
        self.assertEqual(self.journal.history(observer, fence.task_id)[-1], checkpoint)
        self.assertEqual(self.r7_wire_rows(observer, fence.task_id)[-1][-1], expected.encode("utf-8"))
        self.r6_reopen_snapshot(writer, observer, self.r6_raw_storage(observer))

    def test_r7_wide_saved_v1_checkpoint_remains_unchanged_and_can_be_continued(self):
        now, state = NOW + 20, self.v.State
        payload = {"samples": [0] * 44_000}
        expected = self.r7_v1_wire(payload)
        db, observer = self.r6_connections("c2-saved")
        old, version, _, _, _ = self.preparation_fixture(db, "c2-saved")
        task = old.task_id
        prefix_history = self.journal.history(observer, task)
        seq, raw = self.r7_seed_saved_checkpoint(db, task, payload, now)
        self.assertEqual(raw, expected)
        prefix_bytes = self.r7_wire_rows(observer, task)
        self.assertEqual(prefix_bytes[-1], (seq, "CHECKPOINT", now, "text", raw.encode("utf-8")))
        before = self.r6_raw_storage(observer)
        db.close()
        observer.close()

        db, reader = self.ready(), self.connect()
        self.assertEqual(self.migrations.schema_version(reader), 1)
        self.assertEqual(self.r6_raw_storage(reader), before)
        history = self.journal.history(reader, task)
        self.assertEqual(history, [*prefix_history, self.v.Event(task, seq, "CHECKPOINT", now, payload)])
        with self.journal.transaction(db):
            next_event = self.journal.append_event(db, task, "CHECKPOINT", {"samples": [1]}, now + 1)
            self.assertEqual(self.r7_wire_rows(reader, task), prefix_bytes)
        self.assertEqual(self.journal.history(reader, task), [*history, next_event])
        self.assertEqual(self.journal.transition(db, old, version, state.RUNNING, self.facts(), now + 2),
                         version + 1)
        self.r6_same_history_plus_one(reader, task, [*history, next_event], "STATE_CHANGED", now + 2,
                                      {"from": "PREPARING", "to": "RUNNING", "version": version + 1})
        self.assertEqual(self.r7_wire_rows(reader, task)[:len(prefix_bytes)], prefix_bytes)
        final = self.r6_assert_unaffected(reader, before, {"tasks", "events"})
        self.r6_reopen_snapshot(db, reader, final)

    def test_r7_exact_builtin_sample_boundary_and_safe_over_limit_refusal(self):
        from hashlib import sha256

        largest = {"samples": [0] * 131_069}
        oversized = {"samples": [0] * 131_070}
        expected = self.r7_v1_wire(largest)
        self.assertEqual(self.v.canonical_json(largest), expected)
        self.assertEqual(self.v.digest(largest), sha256(expected.encode("utf-8")).hexdigest())
        no_bulk_payload_in_diagnostic = "0," * 40
        self.r6_refusal(lambda: self.v.canonical_json(oversized),
                        marker=no_bulk_payload_in_diagnostic)

        db, observer = self.r6_connections("c2-limit")
        fence, version, _, _, _ = self.preparation_fixture(db, "c2-limit")
        task = fence.task_id
        now = NOW + 20
        with self.journal.transaction(db):
            largest_event = self.journal.append_event(db, task, "CHECKPOINT", largest, now)
        self.assertEqual(self.r7_wire_rows(observer, task)[-1][-1], expected.encode("utf-8"))
        self.assertEqual(self.journal.history(observer, task)[-1], largest_event)
        before = self.r6_raw_storage(observer)

        def append_over_limit():
            with self.journal.transaction(db):
                self.journal.append_event(db, task, "CHECKPOINT", oversized, now + 1)

        self.r6_refusal(append_over_limit, marker=no_bulk_payload_in_diagnostic)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.r6_raw_storage(observer), before)
        db.close()
        observer.close()

        db, observer = self.connect(), self.connect()
        self.assertEqual(self.r6_raw_storage(observer), before)
        self.assertEqual(self.journal.history(observer, task)[-1], largest_event)
        raw_before = self.r7_wire_rows(observer, task)
        seq, raw = self.r7_seed_saved_checkpoint(db, task, oversized, now + 1)
        self.assertEqual(self.r7_wire_rows(observer, task),
                         [*raw_before, (seq, "CHECKPOINT", now + 1, "text", raw.encode("utf-8"))])
        self.r6_check_corrupted_journal(db, observer, fence, version, now + 2,
                                        no_bulk_payload_in_diagnostic)

    def r7_saved_preparing_exit(self, db, task, version, now):
        actual, events = self.persisted(db, task)
        self.assertEqual(actual, ("RECOVERING", version))
        seq = events[-1][0] + 1
        payload = {"from": "RECOVERING", "to": "PREPARING", "version": version + 1}
        # Only the historical fixture gets a raw exit, without asking the current gate to permit it.
        with self.journal.transaction(db):
            db.execute("INSERT INTO events(task_id,seq,kind,at_ms,payload_json) VALUES (?,?,?,?,?)",
                       (task, seq, "STATE_CHANGED", now, self.r7_v1_wire(payload))).fetchall()
            db.execute("UPDATE tasks SET state=?,version=?,updated_ms=? WHERE task_id=?",
                       ("PREPARING", version + 1, now, task)).fetchall()
        return version + 1

    def test_r7_saved_resume_without_original_opening_or_with_a_late_opening_is_rejected(self):
        for late in (False, True):
            with self.subTest(late_opening=late):
                db, observer = self.r6_connections(f"c3-invalid-{late}")
                label = f"saved-resume-{late}"
                before_open = None
                if late:
                    fence, version, stage, binding, aid = self.preparation_fixture(db, label)
                    before_open = self.journal.history(observer, fence.task_id)[-1]
                    self.assertEqual(before_open.payload, {"attempt_id": aid})
                else:
                    fence, version, stage, binding = self.start_binding_case(db, label)
                task = fence.task_id
                version = self.enter_preparation_recovery(db, fence, version)
                if late:
                    with self.journal.transaction(db):
                        self.attempts.finish_attempt(db, aid, "FAILED", NOW + 10)
                        self.journal.append_event(db, task, "ATTEMPT_FAILED", {}, NOW + 10)
                        replacement = self.attempts.begin_attempt(db, task, stage, binding, NOW + 11)
                        # Install the historical opening as fixture data, without asking the
                        # current append path to permit an opening while already waiting.
                        previous = self.persisted(db, task)[1]
                        late_open = self.v.Event(task, previous[-1][0] + 1, "ATTEMPT_OPENED",
                                                NOW + 11, {"attempt_id": replacement})
                        db.execute("INSERT INTO events(task_id,seq,kind,at_ms,payload_json) VALUES (?,?,?,?,?)",
                                   (task, late_open.seq, late_open.kind, late_open.at_ms,
                                    self.r7_v1_wire(late_open.payload))).fetchall()
                    self.assertNotEqual(replacement, aid)
                    self.assertLess(before_open.seq, late_open.seq)
                    self.assertEqual([(r["attempt_id"], r["started_ms"])
                                      for r in self.attempts.attempt_history(observer, task, stage)
                                      if r["status"] == "OPEN"], [(replacement, NOW + 11)])
                else:
                    self.assertEqual(self.attempts.attempt_history(observer, task, stage), [])
                version = self.r7_saved_preparing_exit(db, task, version, NOW + 12)
                row, events = self.persisted(observer, task)
                self.assertEqual(row, ("PREPARING", version))
                self.assertEqual([e[0] for e in events], list(range(1, len(events) + 1)))
                states = [json.loads(e[3]) for e in events if e[1] == "STATE_CHANGED"]
                self.assertEqual([s["version"] for s in states], list(range(1, version + 1)))
                self.assertEqual(states[-1], {"from": "RECOVERING", "to": "PREPARING", "version": version})
                changes = self.r7_wire_rows(observer, task)
                opening_seqs = [e[0] for e in changes if e[1] == "ATTEMPT_OPENED"]
                self.assertEqual(opening_seqs, [before_open.seq, late_open.seq] if late else [])
                self.r6_check_corrupted_journal(db, observer, fence, version, NOW + 13)

    def test_r7_valid_historical_resume_stays_readable_after_the_same_attempt_closes(self):
        db, observer = self.r6_connections("c3-valid")
        state = self.v.State
        fence, version, stage, binding, aid = self.preparation_fixture(db, "c3-valid")
        task = fence.task_id
        attempt = self.attempts.attempt_history(observer, task, stage)[0]
        self.assertEqual(json.loads(attempt["binding_json"]), dict(binding, attempt_id=aid))
        version = self.enter_preparation_recovery(db, fence, version)
        evidence = self.facts(reconciled=True, recovery_origin=state.PREPARING, resume_existing_attempt=True)
        version = self.journal.transition(db, fence, version, state.PREPARING, evidence, NOW + 20)
        self.assertEqual(self.attempts.attempt_history(observer, task, stage), [attempt])
        version = self.journal.transition(db, fence, version, state.RUNNING, self.facts(), NOW + 21)
        with self.journal.transaction(db):
            self.attempts.finish_attempt(db, aid, "SUCCEEDED", NOW + 22)
            self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": aid}, NOW + 22)
        known = self.journal.history(observer, task)
        self.assertEqual([e.payload for e in known if e.kind == "ATTEMPT_OPENED"], [{"attempt_id": aid}])
        self.assertEqual(self.attempts.attempt_history(observer, task, stage),
                         [dict(attempt, ended_ms=NOW + 22, status="SUCCEEDED")])
        db.close()
        observer.close()

        db, observer = self.ready(), self.connect()
        self.assertEqual(self.journal.history(observer, task), known)
        with self.journal.transaction(db):
            note = self.journal.append_event(db, task, "CHECKPOINT", {"status": "verified-inputs"}, NOW + 23)
        self.assertEqual(self.journal.transition(db, fence, version, state.VERIFYING,
                                                 self.facts(), NOW + 24), version + 1)
        self.r6_same_history_plus_one(observer, task, [*known, note], "STATE_CHANGED", NOW + 24,
                                      {"from": "RUNNING", "to": "VERIFYING", "version": version + 1})

    def test_r7_historical_retry_from_verifying_does_not_require_a_pre_wait_opening(self):
        db, observer = self.r6_connections("c3-retry")
        state = self.v.State
        task = self.create(db)
        fence = self.acquire(db, task, self.v.new_id(), "Chat-c3-retry", "Workspace-c3-retry")
        version = self.advance(db, fence, (state.ANALYZING, state.PLANNING, state.PREPARING,
                                          state.RUNNING, state.VERIFYING))
        version = self.journal.transition(db, fence, version, state.RECOVERING, self.facts(), NOW + 10)
        before = self.journal.history(observer, task)
        self.assertFalse(any(e.kind == "ATTEMPT_OPENED" for e in before))
        evidence = self.facts(reconciled=True, recovery_origin=state.VERIFYING, retry_authorized=True)
        version = self.journal.transition(db, fence, version, state.PREPARING, evidence, NOW + 11)
        self.r6_same_history_plus_one(observer, task, before, "STATE_CHANGED", NOW + 11,
                                      {"from": "RECOVERING", "to": "PREPARING", "version": version})
        stage, binding = self.stage(db, task)
        with self.journal.transaction(db):
            aid, opening = self.begin_with_opening(db, task, stage, binding, NOW + 12)
        known = self.journal.history(observer, task)
        self.assertEqual([e for e in known if e.kind == "ATTEMPT_OPENED"], [opening])
        db.close()
        observer.close()

        db, observer = self.ready(), self.connect()
        self.assertEqual(self.journal.history(observer, task), known)
        self.assertEqual([(r["attempt_id"], r["status"])
                          for r in self.attempts.attempt_history(observer, task, stage)], [(aid, "OPEN")])
        self.assertEqual(self.journal.transition(db, fence, version, state.RUNNING,
                                                 self.facts(), NOW + 13), version + 1)
        self.r6_same_history_plus_one(observer, task, known, "STATE_CHANGED", NOW + 13,
                                      {"from": "PREPARING", "to": "RUNNING", "version": version + 1})

    def r349_request_and_budget(self, db, task, attempt, now):
        """Keep real request and usage rows in the snapshots; no external action."""
        inputs = self.v.digest({"fixture": "storage"})
        with self.journal.transaction(db):
            db.execute("INSERT INTO budgets(task_id,metric,limit_value,used_value) VALUES (?,?,?,?)",
                       (task, "tool_calls", 10, 4))
            rid, first = self.r7_reserve_with_event(db, task, attempt, inputs, now)
            self.assertTrue(first)
            self.r7_ack_with_event(db, task, rid, inputs, self.v.digest("receipt"), now)
        self.assertEqual(self.requests.lookup(db, rid)["status"], "ACKNOWLEDGED")

    def r349_fence_cases(self, operation):
        state = self.v.State
        task, owner = " Task-e\u0301 ", " Owner-\u03a9 "
        chat, workspace = "Chat-f1", "Workspace-f1"

        class PlainText(str):
            __slots__ = ()

        class DisplayText(str):
            def __str__(self):
                # If used as the owner, even a different identity would look valid.
                return owner

        cases = (
            ("task", PlainText(task), owner),
            ("owner", task, PlainText(owner)),
            ("both", PlainText(task), PlainText(owner)),
            ("hooks", NeverAdaptText(task), NeverAdaptText(owner)),
            ("display", DisplayText(task), PlainText(owner)),
            ("foreign-task", PlainText(" Task-\u00e9 "), PlainText(owner)),
            ("foreign-owner", PlainText(task), DisplayText(owner.strip())),
            ("stale", PlainText(task), PlainText(owner)),
            ("expiry", PlainText(task), PlainText(owner)),
        )
        for name, task_input, owner_input in cases:
            with self.subTest(operation=operation, case=name):
                # Each consumer starts from a separate file and the same live lease.
                db, observer = self.r6_connections(f"f1-{operation}-{name}")
                self.journal.create_task(db, task, "sample", self.config, NOW)
                old = self.acquire(db, task, owner, chat, workspace, at=NOW)
                with self.journal.transaction(db):
                    self.owners.release(db, old, NOW + 1)
                current = self.acquire(db, task, owner, chat, workspace, at=NOW + 2)
                self.assertEqual(current.generation, old.generation + 1)
                expiry = NOW + 2 + 10_000
                lease = (owner, current.generation, expiry, chat, workspace)
                self.assertEqual(self.owner_record(observer, task), lease)
                version = self.advance(db, current, (state.ANALYZING, state.PLANNING, state.PREPARING))
                stage, binding = self.stage(db, task)
                with self.journal.transaction(db):
                    aid, _ = self.begin_with_opening(db, task, stage, binding, NOW + 5)
                self.r349_request_and_budget(db, task, aid, NOW + 6)
                prior = self.journal.history(observer, task)
                before = self.r6_raw_storage(observer)
                generation = old.generation if name == "stale" else current.generation
                given = self.v.Fence(task_input, owner_input, generation)
                now = expiry if name == "expiry" else expiry - 1
                valid = name not in ("foreign-task", "foreign-owner", "stale", "expiry")

                def consume():
                    if operation == "assert":
                        return self.owners.assert_fence(db, given, now)
                    if operation == "transition":
                        return self.journal.transition(db, given, version, state.RUNNING, self.facts(), now)
                    with self.journal.transaction(db):
                        if operation == "renew":
                            return self.owners.renew(db, given, now, 20)
                        self.assertEqual(operation, "release")
                        return self.owners.release(db, given, now)

                expected, history = before, prior
                if not valid:
                    self.r6_refusal(consume, error_type=self.v.ConflictError)
                elif operation == "transition":
                    self.assertEqual(consume(), version + 1)
                    history = [*prior, self.v.Event(
                        task, prior[-1].seq + 1, "STATE_CHANGED", now,
                        {"from": "PREPARING", "to": "RUNNING", "version": version + 1},
                    )]
                    self.assertEqual(self.persisted(observer, task)[0], ("RUNNING", version + 1))
                    self.assertEqual(self.storage_checkpoint(observer, task)[1], now)
                    expected = self.r6_assert_unaffected(observer, before, {"tasks", "events"})
                else:
                    self.assertIsNone(consume())
                    if operation in ("renew", "release"):
                        lease = ((owner, current.generation, now + 20, chat, workspace)
                                 if operation == "renew" else (owner, current.generation, 0, None, None))
                        expected = self.r6_assert_unaffected(observer, before, {"owners"})
                self.assertFalse(db.in_transaction)
                self.assertIs(type(given.task_id), str)
                self.assertIs(type(given.owner_id), str)
                self.assertEqual((given.task_id, given.owner_id, given.generation),
                                 (str.__str__(task_input), str.__str__(owner_input), generation))
                for raw in (task_input, owner_input):
                    if isinstance(raw, NeverAdaptText):
                        self.assertEqual(raw.hook_calls, [])

                def check(reader):
                    self.assertEqual(self.r6_raw_storage(reader), expected)
                    self.assertEqual(self.owner_record(reader, task), lease)
                    self.assertEqual(self.journal.history(reader, task), history)
                    for credential, authorized in ((current, lease[2] > now),
                                                   (given, valid and lease[2] > now)):
                        if authorized:
                            self.assertIsNone(self.owners.assert_fence(reader, credential, now))
                        else:
                            with self.assertRaises(self.v.ConflictError):
                                self.owners.assert_fence(reader, credential, now)
                    self.assertEqual(self.r6_raw_storage(reader), expected)

                check(observer)
                db.close()
                observer.close()
                reopened = self.ready()
                check(reopened)
                reopened.close()

    def test_r349_f1_direct_fence_authority(self):
        self.r349_fence_cases("assert")

    def test_r349_f1_transition_authority_and_single_commit(self):
        self.r349_fence_cases("transition")

    def test_r349_f1_renew_authority_and_keys(self):
        self.r349_fence_cases("renew")

    def test_r349_f1_release_authority_and_keys(self):
        self.r349_fence_cases("release")

    def r349_wait(self, db, fence, version, now):
        state = self.v.State
        # Identical timestamps deliberately leave sequence as the only ordering.
        for target in (state.PAUSED, state.RECOVERING, state.NEEDS_INPUT, state.RECOVERING):
            version = self.journal.transition(db, fence, version, target, self.facts(), now)
            if target is state.PAUSED:
                with self.journal.transaction(db):
                    self.journal.append_event(db, fence.task_id, "RECOVERY_OBSERVED", {}, now)
        return version

    def r349_resume(self, db, observer, fence, version, now, *, allowed, marker=None):
        from autopilot.transitions import validate_transition

        task, state = fence.task_id, self.v.State
        facts = self.facts(reconciled=True, recovery_origin=state.PREPARING, resume_existing_attempt=True)
        validate_transition(state.RECOVERING, state.PREPARING, facts)
        self.owners.assert_fence(observer, fence, now)
        self.assertEqual(self.persisted(observer, task)[0], ("RECOVERING", version))
        prior = self.journal.history(observer, task)
        before = self.r6_raw_storage(observer)

        def resume():
            return self.journal.transition(db, fence, version, state.PREPARING, facts, now)

        if not allowed:
            self.r6_refusal(resume, marker=marker)
            self.assertFalse(db.in_transaction)
            self.assertEqual(self.r6_raw_storage(observer), before)
            self.r6_reopen_snapshot(db, observer, before)
            return
        self.assertEqual(resume(), version + 1)
        self.assertFalse(db.in_transaction)
        self.r6_assert_unaffected(observer, before, {"tasks", "events"})
        self.r6_same_history_plus_one(observer, task, prior, "STATE_CHANGED", now,
                                      {"from": "RECOVERING", "to": "PREPARING", "version": version + 1})
        return version + 1

    r349_routes = (("retry_authorized", False), ("retry_authorized", True),
                   ("next_stage_ready", False), ("next_stage_ready", True))

    def r349_second_preparation(self, db, observer, grant, via_recovery, now, *, close_first):
        state = self.v.State
        fence, version, stage, binding, first = self.preparation_fixture(db, "r349-first")
        task = fence.task_id
        self.r349_request_and_budget(db, task, first, NOW + 5)
        version = self.journal.transition(db, fence, version, state.RUNNING, self.facts(), now)
        status = "FAILED" if grant == "retry_authorized" else "SUCCEEDED"
        if close_first:
            with self.journal.transaction(db):
                self.attempts.finish_attempt(db, first, status, now)
                self.journal.append_event(db, task, f"ATTEMPT_{status}", {"attempt_id": first}, now)
        version = self.journal.transition(db, fence, version, state.VERIFYING, self.facts(), now)
        proof = {grant: True}
        if via_recovery:
            version = self.r349_wait(db, fence, version, now)
            proof.update(reconciled=True, recovery_origin=state.VERIFYING)
        prior = self.journal.history(observer, task)
        # A new preparation itself is legal even before any new attempt opens.
        result = self.journal.transition(db, fence, version, state.PREPARING, self.facts(**proof), now)
        self.assertEqual(result, version + 1)
        self.r6_same_history_plus_one(
            observer, task, prior, "STATE_CHANGED", now,
            {"from": "RECOVERING" if via_recovery else "VERIFYING", "to": "PREPARING", "version": result},
        )
        self.assertEqual([e.payload for e in prior if e.kind == "ATTEMPT_OPENED"], [{"attempt_id": first}])
        rows = self.attempts.attempt_history(observer, task, stage)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["attempt_id"], row["started_ms"]), (first, NOW + 5))
        self.assertEqual(json.loads(row["binding_json"]), dict(binding, attempt_id=first))
        self.assertEqual((row["status"], row["ended_ms"]),
                         (status, now) if close_first else ("OPEN", None))
        return fence, result, stage, binding, first

    def test_r349_new_preparation_cannot_resume_the_previous_open_attempt(self):
        now = NOW + 10
        for grant, via in self.r349_routes:
            with self.subTest(grant=grant, via_recovery=via):
                db, observer = self.r6_connections(f"stale-open-{grant}-{via}")
                fence, version, _, _, first = self.r349_second_preparation(
                    db, observer, grant, via, now, close_first=False,
                )
                version = self.r349_wait(db, fence, version, now)
                opened = observer.execute("SELECT attempt_id FROM attempts WHERE task_id=? AND status='OPEN'",
                                          (fence.task_id,)).fetchall()
                self.assertEqual([row[0] for row in opened], [first])
                self.r349_resume(db, observer, fence, version, now, allowed=False, marker=first)

    def test_r349_saved_resume_with_only_a_previous_preparation_opening_is_invalid(self):
        now = NOW + 10
        for grant, via in self.r349_routes:
            for closed in (False, True):
                with self.subTest(grant=grant, via_recovery=via, first_closed=closed):
                    db, observer = self.r6_connections(f"stale-saved-{grant}-{via}-{closed}")
                    fence, version, _, _, first = self.r349_second_preparation(
                        db, observer, grant, via, now, close_first=closed,
                    )
                    task = fence.task_id
                    version = self.r349_wait(db, fence, version, now)
                    prior = self.journal.history(observer, task)
                    self.assertEqual([e.payload for e in prior if e.kind == "ATTEMPT_OPENED"],
                                     [{"attempt_id": first}])
                    version = self.r7_saved_preparing_exit(db, task, version, now)
                    (row, events), updated = self.storage_checkpoint(observer, task)
                    self.assertEqual((row, updated), (("PREPARING", version), now))
                    self.assertEqual([e[0] for e in events], list(range(1, len(events) + 1)))
                    changes = [json.loads(e[3]) for e in events if e[1] == "STATE_CHANGED"]
                    self.assertEqual([c["version"] for c in changes], list(range(1, version + 1)))
                    self.assertEqual(changes[-1], {"from": "RECOVERING", "to": "PREPARING", "version": version})
                    self.owners.assert_fence(observer, fence, now)
                    # history, a normal checkpoint and PREPARING -> RUNNING must all refuse.
                    self.r6_check_corrupted_journal(db, observer, fence, version, now, marker=first)

    def test_r349_new_attempt_resumes_twice_and_remains_readable_after_close(self):
        now = NOW + 10
        state = self.v.State
        for grant, via in self.r349_routes:
            with self.subTest(grant=grant, via_recovery=via):
                db, observer = self.r6_connections(f"new-attempt-{grant}-{via}")
                fence, version, stage, binding, first = self.r349_second_preparation(
                    db, observer, grant, via, now, close_first=True,
                )
                task = fence.task_id
                if grant == "next_stage_ready":
                    stage, binding = self.stage(db, task)
                with self.journal.transaction(db):
                    second, _ = self.begin_with_opening(db, task, stage, binding, now)
                self.assertNotEqual(first, second)
                for _ in range(2):
                    version = self.r349_wait(db, fence, version, now)
                    version = self.r349_resume(db, observer, fence, version, now, allowed=True)
                    rows = self.attempts.attempt_history(observer, task, stage)
                    self.assertEqual([r["attempt_id"] for r in rows if r["status"] == "OPEN"], [second])
                version = self.journal.transition(db, fence, version, state.RUNNING, self.facts(), now)
                with self.journal.transaction(db):
                    self.attempts.finish_attempt(db, second, "SUCCEEDED", now + 1)
                    self.journal.append_event(db, task, "ATTEMPT_SUCCEEDED", {"attempt_id": second}, now + 1)
                known = self.journal.history(observer, task)
                self.assertEqual([e.payload for e in known if e.kind == "ATTEMPT_OPENED"],
                                 [{"attempt_id": first}, {"attempt_id": second}])
                after = self.r6_raw_storage(observer)
                db.close()
                observer.close()
                reopened = self.ready()
                self.assertEqual(self.r6_raw_storage(reopened), after)
                self.assertEqual(self.journal.history(reopened, task), known)
                last = self.attempts.attempt_history(reopened, task, stage)[-1]
                self.assertEqual((last["attempt_id"], last["status"], last["ended_ms"]),
                                 (second, "SUCCEEDED", now + 1))
                self.assertEqual(self.journal.transition(reopened, fence, version, state.VERIFYING,
                                                         self.facts(), now + 2), version + 1)
                reopened.close()

    def r349_stage_cases(self, *, in_binding):
        now = NOW + 10
        for label, stage in (("empty", ""), ("opaque", " Stage-e\u0301-\u03a9 "), ("space", " ")):
            with self.subTest(stage=label, in_binding=in_binding):
                db, observer = self.r6_connections(f"legacy-stage-{label}-{in_binding}")
                fence, version, original, binding = self.start_binding_case(db, "r349-stage")
                task, aid = fence.task_id, self.v.new_id()
                binding["attempt_id"] = aid
                if in_binding:
                    binding["stage_id"] = stage
                else:
                    del binding["stage_id"]
                wire = self.r7_v1_wire(binding)
                # Model a v1 row, not a call to A015 with an invalid identifier.
                # The parent stage exists before the child is inserted; FKs stay on.
                with self.journal.transaction(db):
                    db.execute("UPDATE stages SET stage_id=? WHERE task_id=? AND stage_id=?",
                               (stage, task, original))
                    db.execute("INSERT INTO attempts(attempt_id,task_id,stage_id,number,status,"
                               "binding_json,started_ms,ended_ms) VALUES (?,?,?,1,'OPEN',?,?,NULL)",
                               (aid, task, stage, wire, NOW + 5))
                    self.journal.append_event(db, task, "ATTEMPT_OPENED", {"attempt_id": aid}, NOW + 5)
                self.r349_request_and_budget(db, task, aid, NOW + 6)
                version = self.r349_wait(db, fence, version, now)
                self.assertEqual(observer.execute("PRAGMA foreign_key_check").fetchall(), [])
                rows = observer.execute("SELECT task_id,attempt_id,typeof(stage_id),stage_id,"
                                        "binding_json,typeof(started_ms),started_ms,ended_ms "
                                        "FROM attempts WHERE status='OPEN'")
                self.assertEqual([tuple(r) for r in rows],
                                 [(task, aid, "text", stage, wire, "integer", NOW + 5, None)])
                prior = self.journal.history(observer, task)
                self.assertEqual([e.payload for e in prior if e.kind == "ATTEMPT_OPENED"],
                                 [{"attempt_id": aid}])
                if not stage:
                    with self.assertRaises(self.v.ContractError):
                        self.attempts.attempt_history(observer, task, stage)
                    self.r349_resume(db, observer, fence, version, now, allowed=False, marker=aid)
                    continue
                self.assertEqual(self.attempts.attempt_history(observer, task, stage)[0]["attempt_id"], aid)
                self.r349_resume(db, observer, fence, version, now, allowed=True)
                self.r6_reopen_snapshot(db, observer, self.r6_raw_storage(observer))

    def test_r349_resume_stage_identity_without_optional_binding_key(self):
        self.r349_stage_cases(in_binding=False)

    def test_r349_resume_stage_identity_with_matching_binding_key(self):
        self.r349_stage_cases(in_binding=True)


if __name__ == "__main__":
    unittest.main()
