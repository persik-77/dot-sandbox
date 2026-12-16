"""Local deterministic Bridge deadline, cancellation and buffered SSE checks."""

import json
import unittest
from unittest.mock import patch

from bridge import Reply, Session, create_bridge


CHAT = "/v1/chat/completions"
FIXTURE = "a" * 64  # public test string; no external configuration
HEAD = {"Authorization": "Bearer " + FIXTURE, "Content-Type": "application/json",
        "X-Session-ID": "one"}
BODY = b'{"model":"fixture","stream":true,"messages":[{"role":"user","content":"Hi"}]}'
TEXT = "reply-marker\n\ndata: [DONE]\n✓"


class Local:
    sessions = (Session("one", "profile", "chat", "window", "plugin",
                        "https://example.test", "https://example.test/c/1", "fixture"),)

    def __init__(self):
        self.offers = []
        self.now = 700
        self.on_offer = None

    def reserve(self, request, *, deadline_ms):
        return True

    def ready(self, request, *, deadline_ms):
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.offers.append(request.request_id)
        if self.on_offer:
            self.on_offer(deadline_ms, cancelled)
        return Reply(request, TEXT)


class BridgeDeadline(unittest.TestCase):
    def setUp(self):
        self.local = Local()
        self.app = create_bridge(token=FIXTURE, backend=self.local)
        self.enterContext(patch("bridge._service._now_ms", lambda: self.local.now))

    def post(self, rid="first"):
        return self.app.handle("POST", CHAT, HEAD | {"X-Request-ID": rid}, BODY)

    def error(self, reply, status, code):
        actual, headers, raw = reply
        self.assertEqual((actual, headers["Content-Type"]), (status, "application/json"))
        self.assertEqual(headers["Content-Length"], str(len(raw)))
        self.assertEqual(json.loads(raw)["error"]["code"], code)
        for marker in (b"data:", b"[DONE]", b"reply-marker", b"fault-marker"):
            self.assertNotIn(marker, raw)

    def fenced(self):
        self.error(self.post(), 409, "replay")
        self.error(self.post("next"), 409, "reconcile")
        self.assertEqual(self.local.offers, ["first"])

    def test_expired_lookup_failure_is_timeout_before_offer(self):
        def resolve(_):
            self.local.now += 30_000
            raise PermissionError("fault-marker")

        with patch.object(Local, "complete", property(resolve)):
            self.error(self.post(), 504, "timeout")
        self.assertFalse(self.local.offers)
        self.error(self.post(), 409, "replay")
        self.assertEqual(self.post("next")[0], 200)

    def test_expired_completion_failure_is_timeout_after_offer(self):
        def fail(deadline, cancelled):
            self.local.now = deadline + 1
            raise RuntimeError("fault-marker")

        self.local.on_offer = fail
        self.error(self.post(), 504, "timeout")
        self.fenced()

    def test_timely_failure_remains_backend_error(self):
        def fail(deadline, cancelled):
            self.local.now = deadline - 1
            raise RuntimeError("fault-marker")

        self.local.on_offer = fail
        self.error(self.post(), 502, "backend_error")
        self.fenced()

    def test_acknowledged_cancel_beats_late_failure(self):
        observed = []

        def cancel(deadline, cancelled):
            self.local.now = deadline
            observed.append(self.app.handle("POST", CHAT + "/first/cancel", HEAD, b"")[0])
            observed.append(cancelled())
            raise RuntimeError("fault-marker")

        self.local.on_offer = cancel
        self.error(self.post(), 499, "cancelled")
        self.assertEqual(observed, [202, True])
        self.fenced()

    def test_last_valid_millisecond_has_one_real_done(self):
        def finish(deadline, cancelled):
            self.local.now = deadline - 1

        self.local.on_offer = finish
        status, headers, raw = self.post()
        self.assertEqual((status, headers["Content-Type"]), (200, "text/event-stream"))
        self.assertEqual(headers["Content-Length"], str(len(raw)))
        frames = raw.split(b"\n\n")
        self.assertEqual(frames[-2:], [b"data: [DONE]", b""])
        choices = [json.loads(f.removeprefix(b"data: "))["choices"][0] for f in frames[:-2]]
        self.assertEqual([c["finish_reason"] for c in choices], [None, None, "stop"])
        self.assertEqual(choices[1]["delta"]["content"], TEXT)
