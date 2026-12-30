"""finish15y: complete source inventory and a single, fenced release review.

Use only inert data in a disposable checkout. No dispatcher or live driver.
"""
import ast
from contextlib import closing, contextmanager
from pathlib import Path
import stat
import unittest
from unittest.mock import patch

from autopilot import db_schema, task_journal, release
from autopilot.contracts import ConflictError, canonical_json, digest
import release_pack
import test_workflow_cycle as cycle
import test_desktop_imports as pilot


ROOT = Path(__file__).resolve().parents[1]
# The original independent 68-module pilot contract is necessary but does
# not cover the rest of Core, the packaging tool or standalone preflights.
EXTRA = {name + ".py" for name in """
    build_env checkpoints cli compare connect_guide dashboard
    deploy/dotthird_preflight docs/record_demo dot environments handoff
    init_wizard integrations lifecycle projects release_pack remote/connect
    results review sessions setup_cli smoke storage updater verify
    watcher/atspi_preflight wire_meter
""".split()}


class CheckoutComposition(unittest.TestCase):
    def test_complete_source_and_core_asset_inventory(self):
        sources = pilot.SOURCES | EXTRA
        self.assertEqual(len(sources), 95)
        self.assertEqual(len(release_pack.FILES), 50)
        self.assertTrue({"watcher/coordinator/__init__.py", "autopilot/release.py"} <= sources)
        for name in sorted(sources | release_pack.FILES):
            with self.subTest(path=name):
                path = ROOT / name
                self.assertTrue(path.is_relative_to(ROOT))
                self.assertNotIn("..", path.parts)
                self.assertEqual(path.resolve(strict=True), path)
                info = path.lstat()
                self.assertTrue(stat.S_ISREG(info.st_mode))
                self.assertEqual(info.st_nlink, 1)
                self.assertGreater(info.st_size, 0)
                if name.endswith(".py"):
                    tree = ast.parse(path.read_bytes(), filename=name)
                    self.assertTrue(any(not isinstance(node, (ast.Expr, ast.Pass))
                                        for node in tree.body), "empty source")
        # No Core ZIP change or dispatch implied by this source checkout.
        self.assertFalse(any(name.startswith(("autopilot/", "watcher/", "bridge/"))
                             for name in release_pack.FILES))


class FinalReview(unittest.TestCase):
    def setUp(self):
        # Reuse the real two-job composition, not a mocked Supervisor or
        # validator. A015 permits this legacy preparation without a goal pin.
        self.case = case = cycle.LocalCycle()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.deliver(legacy=True)
        self.assertEqual(case.review()["status"], "PASSED")

    def rejected(self):
        case = self.case
        before = task_journal.history(case.db, case.tid)
        changes = case.db.total_changes
        with self.assertRaises(release.ReleaseError) as err:
            case.review()
        self.assertEqual(err.exception.code, "conflict")
        self.assertNotIn(str(case.home), str(err.exception))
        self.assertFalse(case.db.in_transaction)
        self.assertEqual(case.db.total_changes, changes)
        self.assertEqual(task_journal.history(case.db, case.tid), before)
        self.assertIsNone(cycle.task_queue.select_next(case.queue))

    def before_final_lock(self, mutation):
        # A concurrent writer makes one change just before BEGIN IMMEDIATE.
        # Neither the audit nor the writer runs inside the other transaction.
        original = task_journal.transaction
        calls = []

        @contextmanager
        def interpose(db):
            self.assertFalse(db.in_transaction)
            calls.append(1)
            mutation()
            with original(db) as locked:
                yield locked

        with patch.object(task_journal, "transaction", interpose):
            self.rejected()
        self.assertEqual(calls, [1])

    def test_changed_goal_at_final_lock_is_not_a_pass(self):
        self.before_final_lock(lambda: self.case.goal_file.write_text(
            "Set a different synthetic color in color.txt.", encoding="utf-8"))

    def test_revoked_budget_at_final_lock_is_not_a_pass(self):
        def revoke():
            with closing(db_schema.connect(self.case.path)) as writer:
                changed = writer.execute("UPDATE budgets SET used_value=NULL "
                                         "WHERE task_id=? AND metric='tool_calls'",
                                         (self.case.tid,))
                self.assertEqual(changed.rowcount, 1)

        self.before_final_lock(revoke)

    def test_registration_cannot_be_substituted_during_export_read(self):
        case = self.case
        validate = release._report_evidence
        changed = []

        def replace(directory, binding):
            report = validate(directory, binding)
            goal = "Set the synthetic color in color.txt to violet."
            case.goal_file.write_text(goal, encoding="utf-8")
            with closing(db_schema.connect(case.path)) as writer:
                pin = next(e for e in task_journal.history(writer, case.tid)
                           if e.kind == "LOCAL_GOAL_PINNED")
                body = canonical_json(dict(pin.payload, goal_digest=digest(goal)))
                updated = writer.execute("UPDATE events SET payload_json=? "
                                         "WHERE task_id=? AND seq=?", (body, case.tid, pin.seq))
                changed.append(updated.rowcount)
            return report

        with patch.object(release, "_report_evidence", replace):
            with self.assertRaises(release.ReleaseError) as err:
                case.review()
        self.assertEqual(err.exception.code, "conflict")
        self.assertEqual(changed, [1])
        self.assertFalse(case.db.in_transaction)
        self.assertIsNone(cycle.task_queue.select_next(case.queue))

    def test_lost_local_markers_do_not_convert_a_task_to_a_nonlocal_one(self):
        changed = self.case.db.execute(
            "UPDATE events SET kind='UNKNOWN' WHERE task_id=? AND kind IN "
            "('LOCAL_GOAL_PINNED','LOCAL_CONTROL_CLAIMED','LOCAL_CONTROL_RELEASED')",
            (self.case.tid,))
        self.assertEqual(changed.rowcount, 3)
        self.rejected()

    def test_review_rechecks_the_private_state_directories(self):
        for path in (self.case.state, self.case.path.parent):
            with self.subTest(directory=path.name):
                path.chmod(0o750)
                try:
                    self.rejected()
                finally:
                    path.chmod(0o700)

    def test_partial_runtime_is_not_reviewable(self):
        # A mixed checkout must not silently use two unlocked observations.
        with patch.object(type(self.case.sup), "inspect_locked", None, create=True):
            with self.assertRaises(release.ReleaseError) as err:
                self.case.review()
        self.assertEqual(err.exception.code, "unavailable")
        self.assertFalse(self.case.db.in_transaction)
        self.assertIsNone(cycle.task_queue.select_next(self.case.queue))

    def test_locked_inspection_neither_starts_nor_ends_a_transaction(self):
        sup = self.case.sup
        self.assertTrue(callable(getattr(sup, "inspect_locked", None)))
        now = cycle.now()
        with self.assertRaises(ConflictError):
            sup.inspect_locked(now_ms=now)
        detached = sup.inspect(now_ms=now)
        with task_journal.transaction(sup.db):
            self.assertEqual(sup.inspect_locked(now_ms=now), detached)
            self.assertTrue(sup.db.in_transaction)
        self.assertFalse(sup.db.in_transaction)
