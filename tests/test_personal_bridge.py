"""Personal adapter contract only: no browser, network, files, service or credentials."""

from dataclasses import replace
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from autopilot import browser_calibration
from autopilot.personal_bridge import Acceptance, create_personal_bridge
from bridge import Session


S = Session("s", "p", "chat", "win", "plugin", "https://local.invalid",
            "https://local.invalid/session", "configured-label")
TARGET = browser_calibration.BrowserTarget(S.profile_id, S.origin, S.window_id, S.chat_key,
                            S.plugin_id, S.address, "browser", "tab")
CHAT = "/v1/chat/completions"
FIXTURE = "c" * 64
AUTH = (("Authorization", "Bearer " + FIXTURE), ("Host", "127.0.0.1"),
        ("X-Session-ID", S.session_id), ("Accept-Encoding", "identity"))
ANSWER = "результат\n\ndata: [DONE]\n"
BODY = json.dumps({
    "model": S.model, "messages": [
        {"role": "user", "content": "first"}, {"role": "assistant", "content": "prior"},
        {"role": "user", "content": '{"delegate":true}'},
    ], "stream": True,
}).encode()


class LocalEvidence:
    """Synthetic direct coordinator; this memory fence is not durable storage."""

    def __init__(self):
        self.now = 12
        self.approved = True
        self.claims = set()
        self.pending = False
        self.offers = []
        self.reads = []
        self.commits = []
        self.views = []
        self.changes = {}
        self.reply_changes = {}
        self.accept = lambda a: a
        self.observe_hook = self.read_hook = self.verify_hook = None
        self.missing = False
        self.commit_ok = True
        self.deadlines = []
        self.body = ANSWER.encode()
        self.claim_observation = browser_calibration.CalibrationClaims()

    def create(self, **overrides):
        config = dict(token=FIXTURE, session=S, target=TARGET, coordinator=self, observer=self,
                      claim_observation=self.claim_observation,
                      verify_observation=self.verify_observation, verify_response=self.verify)
        return create_personal_bridge(**(config | overrides))

    def guard(self, request, target, *, deadline_ms):
        self.deadlines.append(deadline_ms)
        return self.approved if target == TARGET and request.session is S else False

    def reserve(self, request, *, deadline_ms):
        self.deadlines.append(deadline_ms)
        if self.pending or request.request_id in self.claims:
            return False
        self.claims.add(request.request_id)
        return True

    def observe(self, *, request_id, input_digest, deadline_ms):
        self.deadlines.append(deadline_ms)
        if self.observe_hook:
            self.observe_hook()
        sample = browser_calibration.BrowserObservation(TARGET, request_id, input_digest, self.now, True,
                                         True, True, True, 1, True, False, b"view")
        self.views.append(replace(sample, **self.changes))
        return self.views[-1]

    def verify_observation(self, payload, marker):
        return marker == b"view" and payload == browser_calibration.observation_payload(self.views[-1])

    def offer_once(self, request, target, messages, *, deadline_ms, cancelled):
        self.deadlines.append(deadline_ms)
        self.pending = True
        self.offers.append((request, target, messages))
        return self.accept(Acceptance(request, "task", "stage", "attempt", "sent"))

    def read_reply(self, accepted, *, deadline_ms, cancelled):
        self.deadlines.append(deadline_ms)
        self.reads.append(accepted)
        if self.read_hook:
            self.read_hook()
        if self.missing:
            return None, None
        req = accepted.request
        data = dict(task_id="task", stage_id="stage", attempt_id="attempt",
                    request_id=req.request_id, input_digest=req.input_digest, profile_id=S.profile_id,
                    chat_key=S.chat_key, window_id=S.window_id, plugin_id=S.plugin_id,
                    session_id=S.session_id, address=S.address, reply_to="sent", message_id="answer",
                    role="assistant", final=True, status="SUCCEEDED",
                    body_digest=sha256(self.body).hexdigest())
        data.update(self.reply_changes)
        signature = data.pop("signature", b"reply")
        self.canonical = b"autopilot.a041.response.v1\0" + json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {"signature": signature, **data}, self.body

    def verify(self, payload, marker):
        if self.verify_hook:
            self.verify_hook()
        return marker == b"reply" and payload == self.canonical

    def commit_receipt(self, accepted, receipt, *, deadline_ms, cancelled):
        self.deadlines.append(deadline_ms)
        if self.commit_ok is True and not cancelled():
            self.commits.append((accepted, receipt))
            self.pending = False
        return self.commit_ok


def post(app, rid="r1", body=BODY):
    pairs = AUTH + (("X-Request-ID", rid), ("Content-Length", str(len(body))),
                    ("Content-Type", "application/json"))
    return app.handle_http("POST", CHAT, pairs, body)


class PersonalContract(unittest.TestCase):
    def setUp(self):
        self.fx = LocalEvidence()
        for name in ("bridge._service._now_ms", "autopilot.personal_bridge._now"):
            self.enterContext(patch(name, side_effect=lambda: self.fx.now))

    def blocked(self, app, status, rid="r1"):
        code, head, raw = post(app, rid)
        self.assertEqual((code, head["Content-Type"]), (status, "application/json"))
        self.assertIn("error", json.loads(raw))
        self.assertNotIn(b"[DONE]", raw)
        self.assertNotIn(b"private", raw)
        self.assertFalse(self.fx.commits)

    def test_exact_snapshot_and_signed_final_then_continue(self):
        app = self.fx.create()
        code, head, raw = post(app)
        self.assertEqual((code, head["Content-Type"]), (200, "text/event-stream"))
        self.assertEqual(raw.count(b"data: [DONE]\n\n"), 1)
        frame = json.loads(raw.split(b"\n\n")[1].removeprefix(b"data: "))
        self.assertEqual(frame["choices"][0]["delta"]["content"], ANSWER)
        request, view, messages = self.fx.offers[0]
        self.assertEqual(view, TARGET)
        self.assertEqual(messages[-1], ("user", '{"delegate":true}'))
        self.assertEqual(request.input_digest, sha256(BODY).hexdigest())
        self.assertEqual(self.fx.views[0].input_digest, request.input_digest)
        accepted, receipt = self.fx.commits[0]
        self.assertIs(accepted.request, request)
        self.assertEqual(receipt.receipt_digest, sha256(self.fx.canonical).hexdigest())
        self.assertEqual(set(self.fx.deadlines), {30_012})
        self.assertEqual(post(app)[0], 409)
        self.assertEqual(post(self.fx.create())[0], 409)
        self.assertEqual(post(app, "r2")[0], 200)
        self.assertEqual(len(self.fx.commits), 2)

    def test_inconsistent_target_and_route_refused_before_offer(self):
        for key in ("profile_id", "origin", "window_id", "chat_key", "plugin_id", "address"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fx.create(target=replace(TARGET, **{key: "other"}))
        for key in ("tab_id", "browser_id"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.fx.create(target=replace(TARGET, **{key: FIXTURE}))
        for key in ("route", "delegate", "model_override", "tools"):
            data = json.dumps(json.loads(BODY) | {key: "untrusted"}).encode()
            self.assertEqual(post(self.fx.create(), body=data)[0], 400)
        self.assertFalse(self.fx.claims)

    def test_consent_exact_plugin_active_view_and_empty_draft(self):
        self.fx.approved = 1  # truthiness is not consent
        self.blocked(self.fx.create(), 403)
        self.assertFalse(self.fx.views)
        for changes in (dict(chat_busy=True), dict(draft_empty=False), dict(authenticated=False),
                        dict(window_active=False), dict(tab_active=False), dict(plugin_enabled=False),
                        dict(target=replace(TARGET, plugin_id="wrong")), dict(selected_plugin_count=2),
                        dict(observed_ms=11), dict(signature=b"wrong")):
            with self.subTest(changes=changes):
                self.fx = LocalEvidence()
                self.fx.changes = changes
                self.blocked(self.fx.create(), 403)
                self.assertFalse(self.fx.offers)

    def test_revocation_after_calibration_and_after_reply(self):
        for hook, count in (("observe_hook", 0), ("read_hook", 1), ("verify_hook", 1)):
            with self.subTest(hook=hook):
                self.fx = LocalEvidence()
                setattr(self.fx, hook, lambda: setattr(self.fx, "approved", False))
                self.blocked(self.fx.create(), 403)
                self.assertEqual(len(self.fx.offers), count)

    def test_wrong_acceptance_never_read(self):
        for change in (lambda a: replace(a, request=replace(a.request)),
                       lambda a: replace(a, sent_message_id=a.request.request_id),
                       lambda a: replace(a, task_id="")):
            self.fx = LocalEvidence()
            self.fx.accept = change
            self.blocked(self.fx.create(), 502)
            self.assertFalse(self.fx.reads)

    def test_bad_reply_or_uncertain_commit_fences_original_chat(self):
        for changes in (dict(reply_to="other"), dict(session_id="foreign"),
                        dict(input_digest="0" * 64), dict(final=False), dict(status="FAILED"),
                        dict(status="REFUSED"), dict(status="CANCELLED"), dict(signature=b"wrong"),
                        dict(body_digest="0" * 64), {}):
            with self.subTest(changes=changes):
                self.fx = LocalEvidence()
                self.fx.reply_changes = changes
                self.fx.commit_ok = bool(changes)
                app = self.fx.create()
                self.blocked(app, 502)
                self.blocked(app, 409, "follow")
                self.blocked(self.fx.create(), 409, "fresh")
                self.assertEqual(len(self.fx.offers), 1)

    def test_missing_reply_and_late_verification_never_retry(self):
        for hook in ("observe_hook", "verify_hook", "missing"):
            with self.subTest(hook=hook):
                self.fx = LocalEvidence()
                if hook == "missing":
                    self.fx.missing = True
                else:
                    setattr(self.fx, hook, lambda: setattr(self.fx, "now", 30_012))
                app = self.fx.create()
                self.blocked(app, 504)
                self.blocked(app, 409)
                self.assertEqual(len(self.fx.offers), 0 if hook == "observe_hook" else 1)

    def test_cancellation_during_verification_suppresses_commit_and_sse(self):
        app = self.fx.create()
        codes = []
        self.fx.verify_hook = lambda: codes.append(
            app.handle_http("POST", CHAT + "/r1/cancel", AUTH, b"")[0])
        self.blocked(app, 499)
        self.assertEqual(codes, [202])
        self.blocked(app, 409, "follow")
        self.assertEqual(len(self.fx.offers), 1)

    def test_bad_text_is_not_committed(self):
        for body in (b"\x00", b" ", b"\xff", b"x" * (256 * 1024 + 1)):
            with self.subTest(length=len(body)):
                self.fx = LocalEvidence()
                self.fx.body = body
                self.blocked(self.fx.create(), 502)
                self.assertEqual(len(self.fx.reads), 1)
