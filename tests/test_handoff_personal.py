"""Personal completion boundary; no actual browser, transport or credentials."""
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests.test_personal_bridge import (
    ANSWER, AUTH, BODY, CHAT, FIXTURE, LocalEvidence, S, TARGET, post,
)


class PersonalChecks(unittest.TestCase):
    def setUp(self):
        self.fx = LocalEvidence()
        for clock in ("bridge._service._now_ms", "autopilot.personal_bridge._now"):
            self.enterContext(patch(clock, side_effect=lambda: self.fx.now))

    def during_commit(self, action):
        commit = self.fx.commit_receipt

        def changed(*args, **kwargs):
            result = commit(*args, **kwargs)
            action()
            return result
        self.fx.commit_receipt = changed


class ReleaseBoundary(PersonalChecks):
    def assert_revoked(self, stream):
        self.during_commit(lambda: setattr(self.fx, "approved", False))
        app = self.fx.create()
        body = json.dumps(dict(json.loads(BODY), stream=stream)).encode()
        code, headers, raw = post(app, body=body)
        self.assertEqual((len(self.fx.offers), len(self.fx.commits)), (1, 1))
        self.assertEqual(code, 403)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertIn("error", json.loads(raw))
        self.assertNotIn(ANSWER.encode(), raw)
        self.assertNotIn(b"[DONE]", raw)
        self.assertEqual(post(app, "next")[0], 409)
        self.assertEqual(len(self.fx.offers), 1)

    def test_chat_no_longer_approved_after_commit_json(self):
        self.assert_revoked(False)

    def test_chat_no_longer_approved_after_commit_sse(self):
        self.assert_revoked(True)

    def test_recheck_uses_original_target(self):
        observations = []
        guard = self.fx.guard

        def trace(request, target, *, deadline_ms):
            if self.fx.commits:
                observations.append((request, target, deadline_ms))
            return guard(request, target, deadline_ms=deadline_ms)
        self.fx.guard = trace
        self.assertEqual(post(self.fx.create())[0], 200)
        self.assertEqual(observations, [(self.fx.offers[0][0], TARGET, 30012)])
        self.assertIs(observations[0][0].session, S)

    def test_commit_expiry_still_504(self):
        self.during_commit(lambda: setattr(self.fx, "now", 30012))
        self.assertEqual(post(self.fx.create())[0], 504)
        self.assertEqual(len(self.fx.commits), 1)

    def test_cancel_during_commit_not_rollback(self):
        codes = []
        self.during_commit(lambda: codes.append(
            app.handle_http("POST", CHAT + "/r1/cancel", AUTH, b"")[0]))
        app = self.fx.create()
        self.assertEqual(post(app)[0], 499)
        self.assertEqual((codes, len(self.fx.commits)), ([202], 1))
        self.assertEqual(post(app, "again")[0], 409)


class JournalChecks(PersonalChecks):
    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd()))
        self.file = Path(folder) / "personal.db"
        self.db = self.connection()

    def connection(self):
        db = sqlite3.connect(self.file, timeout=0, isolation_level=None)
        self.addCleanup(db.close)
        return db

    def restart(self):
        self.db.close()
        self.db = self.connection()
        self.fx = LocalEvidence()
        return self.fx.create(journal=self.db)

    def test_reopen_success_retains_reservation_and_accepts_new_turn(self):
        app = self.fx.create(journal=self.db)
        self.assertEqual(post(app, "one")[0], 200)
        receipt = self.fx.commits[0][1].receipt_digest
        app = self.restart()
        self.assertEqual(self.db.execute(
            "SELECT state,receipt FROM personal_requests_v1").fetchall(),
            [("confirmed", receipt)])
        self.assertEqual(post(app, "one", BODY + b" ")[0], 409)
        self.assertFalse(self.fx.claims)
        self.assertEqual(post(app, "two")[0], 200)
        self.assertEqual(len(self.fx.offers), 1)

    def test_unresolved_delivery_stays_blocked_after_reopen(self):
        self.fx.missing = True
        self.assertEqual(post(self.fx.create(journal=self.db))[0], 504)
        self.assertEqual(len(self.fx.offers), 1)
        self.assertEqual(post(self.restart(), "new")[0], 409)
        self.assertFalse(self.fx.claims)
        self.assertFalse(self.fx.offers)

    def test_at_commit_consent_loss_retains_pending_after_reopen(self):
        self.during_commit(lambda: setattr(self.fx, "approved", False))
        self.assertEqual(post(self.fx.create(journal=self.db))[0], 403)
        self.assertEqual(len(self.fx.commits), 1)
        self.assertEqual(post(self.restart(), "next")[0], 409)
        self.assertFalse(self.fx.offers)

    def test_two_connections_compete_at_offer(self):
        second = LocalEvidence()
        other = second.create(journal=self.connection())
        codes = []
        self.fx.observe_hook = lambda: codes.append(post(other, "two")[0])
        second.missing = True
        self.assertEqual(post(self.fx.create(journal=self.db))[0], 403)
        self.assertEqual((codes, len(second.offers), len(self.fx.offers)), ([504], 1, 0))

    def test_denial_consumes_id_but_no_offer_means_no_pending(self):
        self.fx.approved = False
        self.assertEqual(post(self.fx.create(journal=self.db))[0], 403)
        other = self.restart()
        self.assertEqual(post(other)[0], 409)
        self.assertEqual(post(other, "other")[0], 200)

    def test_consent_change_from_another_handler_does_not_redirect(self):
        self.fx.create(journal=self.db)
        for key in ("chat_key", "window_id", "plugin_id", "profile_id"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.fx.create(journal=self.db, session=replace(S, **{key: "changed"}),
                               target=replace(TARGET, **{key: "changed"}))
        for key in ("browser_id", "tab_id"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.fx.create(journal=self.db, target=replace(TARGET, **{key: "changed"}))
        for key in ("model", "session_id"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.fx.create(journal=self.db, session=replace(S, **{key: "changed"}))
        self.assertFalse(self.fx.offers)

    def test_no_cleartext_in_journal_rows(self):
        self.assertEqual(post(self.fx.create(journal=self.db), "opaque-fixture-turn")[0], 200)
        rows = "\n".join(self.db.iterdump())
        for value in (S.address, S.model, "opaque-fixture-turn", "first", ANSWER, FIXTURE):
            self.assertNotIn(value, rows)

    def test_guard_does_not_clear_a_conflicting_commit(self):
        self.fx.commit_ok = False
        self.assertEqual(post(self.fx.create(journal=self.db))[0], 502)
        self.assertEqual(post(self.restart(), "fresh")[0], 409)
        self.assertFalse(self.fx.offers)

    def test_busy_database_never_offers(self):
        app = self.fx.create(journal=self.db)
        other = self.connection()
        other.execute("BEGIN IMMEDIATE")
        self.assertEqual(post(app)[0], 502)
        self.assertFalse(self.fx.offers)
        other.rollback()

    def test_no_in_memory_or_transacted_backup(self):
        db = sqlite3.connect(":memory:", timeout=0, isolation_level=None)
        self.addCleanup(db.close)
        with self.assertRaises(ValueError):
            self.fx.create(journal=db)
        self.db.execute("BEGIN")
        with self.assertRaises(ValueError):
            self.fx.create(journal=self.db)
        self.db.rollback()

    def test_closed_journal_never_falls_back_to_memory(self):
        app = self.fx.create(journal=self.db)
        self.db.close()
        self.assertEqual(post(app)[0], 502)
        self.assertFalse(self.fx.offers)
