"""Only synthetic local callbacks; rebuilding a handler does not restart a process."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from tests.test_personal_bridge import ANSWER, BODY, CHAT, FIXTURE, LocalEvidence, S, TARGET, post


class PersonalRecovery(unittest.TestCase):
    def setUp(self):
        for clock in ("bridge._service._now_ms", "autopilot.personal_bridge._now"):
            self.enterContext(patch(clock, return_value=12))

    def test_unreleasable_reply_cannot_clear_the_pending_dialog(self):
        # The second value starts a hex run *before* the synthetic marker.
        # The final case places the marker entirely inside a longer hex run.
        for value in (FIXTURE, "тест a" + FIXTURE + "!", "fa" + FIXTURE + "0a"):
            with self.subTest(length=len(value)):
                fx = LocalEvidence()
                fx.body = value.encode()
                handler = fx.create()
                code, headers, raw = post(handler, "initial")
                self.assertEqual((code, headers["Content-Type"]), (502, "application/json"))
                self.assertIn("error", json.loads(raw))
                self.assertNotIn(FIXTURE.encode(), raw)
                self.assertNotIn(b"[DONE]", raw)
                self.assertEqual(post(handler, "same-handler")[0], 409)

                # Reuse the coordinator, not the handler's local set of seen IDs.
                fx.body = ANSWER.encode()
                restored = fx.create()
                self.assertEqual(post(restored, "initial")[0], 409)
                follow = post(restored, "after-rebuild")[0]
                self.assertEqual((follow, len(fx.offers), len(fx.reads), len(fx.commits)),
                                 (409, 1, 1, 0))
                self.assertTrue(fx.pending)

    def test_other_hex_text_can_commit_once_and_continue_after_rebuild(self):
        fx = LocalEvidence()
        fx.body = ("a" + FIXTURE[:-1] + "b" + "0" * 64).encode()
        self.assertEqual(post(fx.create(), "first")[0], 200)
        restored = fx.create()
        self.assertEqual(post(restored, "first", BODY + b" ")[0], 409)
        self.assertEqual(post(restored, "next")[0], 200)
        self.assertEqual((len(fx.offers), len(fx.commits)), (2, 2))

    def test_foreign_reply_fences_only_its_requesting_dialog(self):
        other = replace(S, session_id="s2", chat_key="chat2", address=S.origin + "/two")
        target = replace(TARGET, chat_key=other.chat_key, address=other.address, tab_id="tab2")
        route = dict(session_id=other.session_id, chat_key=other.chat_key, address=other.address)
        first = LocalEvidence()
        first.reply_changes = route.copy()
        self.assertEqual(post(first.create(), "one")[0], 502)
        self.assertEqual(post(first.create(), "again")[0], 409)
        self.assertEqual((len(first.offers), len(first.commits)), (1, 0))

        second = LocalEvidence()
        second.changes = {"target": target}
        second.reply_changes = route.copy()
        second.guard = lambda req, view, *, deadline_ms: (
            second.approved and req.session is other and view == target)
        fixture = "b" * 64
        app = second.create(session=other, target=target, token=fixture)
        headers = {"Authorization": "Bearer " + fixture, "Content-Type": "application/json",
                   "X-Request-ID": "two", "X-Session-ID": S.session_id}
        self.assertEqual(app.handle("POST", CHAT, headers, BODY)[0], 404)
        self.assertFalse(second.claims)
        headers["X-Session-ID"] = other.session_id
        self.assertEqual(app.handle("POST", CHAT, headers, BODY)[0], 200)
        self.assertEqual((len(second.offers), len(second.commits)), (1, 1))
        self.assertIs(second.commits[0][0].request.session, other)
        self.assertTrue(first.pending)
