"""Cold-boundary regressions. Local state only, no live receiver or actual UI."""
from contextlib import closing, nullcontext, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from watcher import atspi_preflight, config_live, controller, launch, live, pilot15h, runner
from tests import test_finish15y_watcher as fixture


class ColdBoundary(unittest.TestCase):
    """Exercise order and refusal semantics, not the underlying policy or isolation."""

    def setUp(self):
        self.plan = Path("/synthetic/controls/live.json")
        self.cfg = SimpleNamespace(receiver_config=self.plan.with_name("receiver.json"))
        self.db = self.enterContext(closing(sqlite3.connect(":memory:", isolation_level=None)))
        self.db.execute("CREATE TABLE tasks(state, version)")
        self.db.execute("INSERT INTO tasks VALUES('CREATED', 0)")
        for name in ("attempts", "requests", "artifacts", "decisions", "owners"):
            self.db.execute(f"CREATE TABLE {name}(item)")

        def connect(_cfg):
            self.db.rollback()
            return nullcontext(self.db)

        self.enterContext(patch.object(config_live, "load_config", return_value=self.cfg))
        self.identity = self.enterContext(patch.object(live.receiver_host, "_identity",
                                                       return_value=(7,)))
        self.enterContext(patch.object(live, "_connect", side_effect=connect))
        self.enterContext(patch.object(live, "_validate", return_value="task"))
        self.enterContext(patch.object(live.task_journal, "history", return_value=("CREATED",)))
        self.cold = self.enterContext(patch.object(live, "_cold"))
        self.check = self.enterContext(patch.object(runner, "_check",
                                                    return_value=controller.Review("PASS")))

    def invoke_hold(self, command):
        with redirect_stdout(StringIO()) as out:
            result = launch.main([command, str(self.plan)])
        self.assertEqual((result, json.loads(out.getvalue())),
                         (2, {"status": "HOLD", "code": "ACCESS_ERROR"}))

    def observe_ports(self):
        self.cfg.project = config_live.PILOT
        self.cfg.lock_dir = self.plan.parent
        self.cfg.gate = self.plan.with_name("RUN.state")
        self.cfg.lane, self.cfg.pin, self.cfg.timeout_ms = object(), "synthetic", 500
        self.enterContext(patch.object(live, "_lane_lock", return_value=nullcontext((None, -1))))
        self.enterContext(patch.object(live, "_check_lock"))
        self.enterContext(patch.object(pilot15h, "_absent"))
        self.enterContext(patch.object(pilot15h, "_check"))
        return self.enterContext(patch.object(atspi_preflight, "preflight"))

    def test_checker_denial_before_observation_means_zero_reads(self):
        port = self.observe_ports()
        self.check.return_value = controller.Review("HOLD", "NO_ISOLATION")
        self.invoke_hold("--observe")
        self.check.assert_called_once()
        port.assert_not_called()

    def test_checker_denial_at_cli_is_redacted_access_error(self):
        self.check.return_value = controller.Review("HOLD", "NO_ISOLATION")
        self.invoke_hold("--preflight")
        self.check.assert_called_once()

    def test_owner_appearing_during_observation_discards_result(self):
        def changed(*args, **kwargs):
            self.db.commit()
            self.db.execute("INSERT INTO owners VALUES('synthetic')")
            return atspi_preflight.Probe("CHECKED", "SNAPSHOT", "OBSERVATION_ONLY")

        port = self.observe_ports()
        port.side_effect = changed
        self.invoke_hold("--observe")
        self.check.assert_called_once()
        port.assert_called_once()

    def test_denial_after_worker_must_not_return_ready(self):
        self.cold.side_effect = (None, ValueError("revoked"))
        self.assertIs(live.preflight(self.plan), False)
        self.check.assert_called_once()

    def test_non_pristine_state_after_worker_must_not_return_ready(self):
        def changed(*_):
            self.db.commit()
            self.db.execute("INSERT INTO owners VALUES('synthetic')")
            return controller.Review("PASS")

        self.check.side_effect = changed
        self.assertIs(live.preflight(self.plan), False)
        self.check.assert_called_once()

    def test_identical_replacement_of_controls_must_not_return_ready(self):
        self.identity.side_effect = ((1,), (2,), (1,), (3,))
        self.assertIs(live.preflight(self.plan), False)
        self.check.assert_called_once()

    def test_hold_is_never_permission_and_never_retried(self):
        self.check.return_value = controller.Review("HOLD", "NO_ISOLATION")
        self.assertIs(live.preflight(self.plan), False)
        self.check.assert_called_once()

    def test_denied_on_entry_never_starts_checker(self):
        self.cold.side_effect = ValueError("unavailable")
        self.assertIs(live.preflight(self.plan), False)
        self.check.assert_not_called()

    def test_unchanged_boundary_checks_worker_once(self):
        self.assertIs(live.preflight(self.plan), True)
        self.check.assert_called_once()


class ColdIntegration(unittest.TestCase):
    """Run on a disposable neutral checkout with the unmodified isolated worker."""

    def setUp(self):
        self.p = fixture.WatcherEntry()
        self.addCleanup(self.close_fixture)
        self.p.setUp()

    def close_fixture(self):
        self.assertTrue(self.p.doCleanups())

    def test_revoked_during_checker_blocks_observation_before_ui(self):
        original = runner._check
        observed = []

        def revoke(payload, budget):
            result = original(payload, budget)
            with closing(sqlite3.connect(self.p.queue)) as db, db:
                changed = db.execute("DELETE FROM approvals WHERE next_id IS NULL")
            observed.append((result, changed.rowcount))
            return result

        with patch.object(runner, "_check", side_effect=revoke):
            outcome = self.p.observe(2)
        self.assertEqual(observed, [(controller.Review("PASS"), 1)])
        self.assertEqual(outcome, {"status": "HOLD", "code": "ACCESS_ERROR"})
        self.assertEqual(self.p.ui.opens, 0)

    def test_nonmatching_grant_expiry_fails_preflight_before_checker(self):
        with closing(sqlite3.connect(self.p.queue)) as db, db:
            changed = db.execute("UPDATE approvals SET expires=expires-1 WHERE next_id IS NULL")
            self.assertEqual(changed.rowcount, 1)
        with patch.object(runner, "_check", wraps=runner._check) as check:
            self.p.invoke(launch.main, ["--preflight", str(self.p.plan)], 2)
        check.assert_not_called()
        self.assertEqual(self.p.ui.opens, 0)

    def test_owner_acquired_during_observation_invalidates_snapshot(self):
        def changed():
            with closing(sqlite3.connect(self.p.auto)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                task, = db.execute("SELECT task_id FROM tasks").fetchone()
                live.task_ownership.claim(db, task, "fixture", "dot3", "pilot15h", live._millis(), 30000)
            return 1

        self.p.ui.log.get_child_count = changed
        self.assertEqual(self.p.observe(2), {"status": "HOLD", "code": "ACCESS_ERROR"})
        self.assertEqual(self.p.ui.opens, 2)
        self.assertEqual(fixture.rows(self.p.auto, "SELECT COUNT(*) FROM owners"), [(1,)])
