"""A044–047: exercise the in-memory handler with synthetic local ports only."""

from dataclasses import replace
import json
import unittest
from unittest.mock import PropertyMock, patch

from bridge import Reply, Session, create_bridge
from bridge._protocol import Problem


FIXTURE = "0123456789abcdef" * 4
CHAT = "/v1/chat/completions"
PRIMARY = Session("one", "profile1", "chat1", "window1", "plugin",
                  "https://example.test", "https://example.test/c/1", "fixture")
OTHER = replace(PRIMARY, session_id="two", profile_id="profile2", chat_key="chat2",
                window_id="window2", address="https://example.test/c/2")
HEADERS = {"Authorization": "Bearer " + FIXTURE, "Content-Type": "application/json",
           "X-Session-ID": "one", "X-Request-ID": "first"}


def payload(content="hello", stream=False):
    return json.dumps({"model": "fixture", "stream": stream,
                       "messages": [{"role": "user", "content": content}]}).encode()


class Local:
    sessions = (PRIMARY, OTHER)

    def __init__(self):
        self.claims = set()
        self.offers = []
        self.answer = "fixture-answer-marker"

    def reserve(self, request, *, deadline_ms):
        if request.request_id in self.claims:
            return False
        self.claims.add(request.request_id)
        return True

    def ready(self, request, *, deadline_ms):
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.offers.append(request.request_id)
        return Reply(request, self.answer)


class FinalLock:
    """Schedule an action just before the response commit, without sleeps."""

    def __init__(self, lock, action):
        self.lock = lock
        self.action = action
        self.acquisitions = 0

    def __enter__(self):
        self.acquisitions += 1
        if self.acquisitions == 2:  # first acquisition was the request claim
            self.action()
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


class BridgeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.local = Local()
        self.app = create_bridge(token=FIXTURE, backend=self.local)

    def chat(self, rid="first", *, session="one", extra=None, body=None):
        headers = HEADERS | {"X-Session-ID": session, "X-Request-ID": rid} | (extra or {})
        return self.app.handle("POST", CHAT, headers, payload() if body is None else body)

    def cancel(self):
        return self.app.handle("POST", CHAT + "/first/cancel", HEADERS, b"")[0]

    def error(self, reply, status):
        code, headers, raw = reply
        self.assertEqual(code, status)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Content-Length"], str(len(raw)))
        self.assertNotIn(FIXTURE, repr(headers) + repr(raw))
        self.assertNotIn("sensitive", repr(headers) + repr(raw))
        self.assertNotIn(b"[DONE]", raw)
        self.assertNotIn(b"fixture-answer-marker", raw)
        return json.loads(raw)["error"]["code"]

    def quarantined(self):
        self.assertEqual(self.cancel(), 404)  # not left in the active table
        self.assertEqual(self.error(self.chat(), 409), "replay")
        self.assertEqual(self.error(self.chat("next"), 409), "reconcile")
        self.assertEqual(self.local.offers, ["first"])
        self.assertEqual(self.chat("next", session="two")[0], 200)

    def test_bearer_is_not_public_configuration(self):
        for changed in (dict(model="label-" + FIXTURE), dict(chat_key=FIXTURE),
                        dict(address=PRIMARY.origin + "/c/" + FIXTURE)):
            with self.subTest(field=next(iter(changed))):
                self.local.sessions = (replace(PRIMARY, **changed),)
                with self.assertRaises(ValueError) as caught:
                    create_bridge(token=FIXTURE, backend=self.local)
                self.assertNotIn(FIXTURE, str(caught.exception))

    def test_bearer_not_forwarded_via_id(self):
        self.error(self.chat("req-" + FIXTURE), 400)
        self.assertFalse(self.local.claims)

    def test_bearer_not_forwarded_via_decoded_transcript(self):
        raw = payload("sensitive " + FIXTURE).replace(b"0123", b"\\u0030123")
        self.error(self.chat(body=raw), 400)
        self.assertEqual(self.local.claims, set())
        self.assertEqual(self.chat()[0], 200)

    def check_reflection(self, stream):
        self.local.answer = "sensitive " + FIXTURE
        self.error(self.chat(body=payload(stream=stream)), 502)
        self.local.answer = "fixture-answer-marker"
        self.quarantined()

    def test_bearer_never_reflected_in_json_reply(self):
        self.check_reflection(False)

    def test_bearer_never_reflected_in_sse_reply(self):
        self.check_reflection(True)

    def test_connection_may_not_nominate_control_fields(self):
        for i, value in enumerate(("Authorization", "keep-alive, X-Request-ID", "Upgrade", "")):
            with self.subTest(value=value):
                self.error(self.chat(f"case{i}", extra={"Connection": value}), 400)
        self.assertFalse(self.local.claims)
        self.assertEqual(self.chat(extra={"Connection": "Keep-Alive"})[0], 200)
        self.assertEqual(self.chat("another", extra={"Connection": "close"})[0], 200)

    def test_backend_lookup_errors_have_no_authority_over_http(self):
        for port, fault, status in (
            ("reserve", Problem(200, "sensitive", "sensitive", marker="sensitive"), 502),
            ("ready", PermissionError("sensitive"), 403),
            ("complete", TimeoutError("sensitive"), 504),
        ):
            with self.subTest(port=port):
                with patch.object(Local, port, new=PropertyMock(side_effect=fault)):
                    self.error(self.chat(port), status)
                self.error(self.chat(port), 409)
        self.assertFalse(self.local.offers)
        self.assertEqual(self.chat("fresh")[0], 200)

    def test_cancel_during_port_resolution_never_offers(self):
        original = self.local.complete
        statuses = []

        def resolve():
            statuses.append(self.cancel())
            return original

        with patch.object(Local, "complete", new=PropertyMock(side_effect=resolve)):
            self.error(self.chat(), 499)
        self.assertEqual(statuses, [202])
        self.assertFalse(self.local.offers)
        self.assertEqual(self.cancel(), 404)
        self.error(self.chat(), 409)
        self.assertEqual(self.chat("fresh")[0], 200)

    def test_expired_during_port_resolution_never_offers(self):
        original = self.local.complete

        def resolve():
            ticks.return_value = 30_001
            return original

        with patch("bridge._service._now_ms", return_value=1) as ticks:
            with patch.object(Local, "complete", new=PropertyMock(side_effect=resolve)):
                self.error(self.chat(), 504)
        self.assertFalse(self.local.offers)
        self.assertEqual(self.chat("fresh")[0], 200)

    def test_cancel_winning_commit_fences_the_session(self):
        statuses = []
        gate = FinalLock(self.app._lock, lambda: statuses.append(self.cancel()))
        with patch.object(self.app, "_lock", gate):
            self.error(self.chat(body=payload(stream=True)), 499)
        self.assertEqual(statuses, [202])
        self.quarantined()

    def test_deadline_includes_wait_for_response_commit(self):
        with patch("bridge._service._now_ms", return_value=1) as ticks:
            gate = FinalLock(self.app._lock, lambda: setattr(ticks, "return_value", 30_001))
            with patch.object(self.app, "_lock", gate):
                self.error(self.chat(body=payload(stream=True)), 504)
        self.quarantined()

    def test_clock_fault_at_commit_cannot_release_an_ambiguous_chat(self):
        with patch("bridge._service._now_ms", return_value=1) as ticks:
            gate = FinalLock(self.app._lock, lambda: setattr(ticks, "side_effect", OSError("sensitive")))
            with patch.object(self.app, "_lock", gate):
                self.error(self.chat(), 500)
        self.quarantined()

    def test_valid_completion_commits_once_and_releases_session(self):
        self.local.answer = "я" * (128 * 1024)
        code, headers, raw = self.chat(body=payload(stream=True))
        self.assertEqual((code, headers["Content-Type"]), (200, "text/event-stream"))
        self.assertEqual(int(headers["Content-Length"]), len(raw))
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
        self.assertEqual(self.cancel(), 404)
        self.assertEqual(self.chat("fresh")[0], 200)
        self.assertEqual(self.local.offers, ["first", "fresh"])
