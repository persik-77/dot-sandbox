"""J9/2: in-memory HTTP boundary, buffered events, deadlines and cancellation.

No transport, browser, secrets or ambient configuration. The public handler
is real. Its callback provider is a fixture; only the monotonic tick source
is replaced for deadline tests.
"""

import json
from threading import Event, Thread
import unittest
from unittest.mock import patch

from bridge import Reply, Session, create_bridge


CHAT = "/v1/chat/completions"
FIXTURE = "0" * 64  # public, inert format fixture
TEXT = "RÉPONSE 🐈\r\n\n[chapitre]\u2028fin\u2029\n"
PHASES = ("reserve", "ready", "complete")


class Provider:
    sessions = tuple(
        Session(s, "profile" + s, "chat" + s, "window" + s, "plugin",
                "https://example.test", "https://example.test/" + s, "label")
        for s in ("a", "b")
    )

    def __init__(self):
        self.text = TEXT
        self.calls = []
        self.hook = None

    def observe(self, stage, request, deadline, cancelled=None):
        self.calls.append((stage, request.request_id, deadline))
        if self.hook:
            self.hook(stage, request.request_id, deadline, cancelled)

    def reserve(self, request, *, deadline_ms):
        self.observe("reserve", request, deadline_ms)
        return True

    def ready(self, request, *, deadline_ms):
        self.observe("ready", request, deadline_ms)
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.observe("complete", request, deadline_ms, cancelled)
        return Reply(request, self.text)


class BufferedHTTP(unittest.TestCase):
    def setUp(self):
        self.start_case()

    def start_case(self):
        self.provider = Provider()
        self.bridge = create_bridge(token=FIXTURE, backend=self.provider)

    def post(self, rid="first", sid="a", *, cancel=False, stream=True):
        body = b"" if cancel else json.dumps(
            {"model": "label", "stream": stream,
             "messages": [{"role": "user", "content": "Bonjour"}]}
        ).encode("utf-8")
        headers = (
            ("Host", "127.0.0.1"), ("Authorization", "Bearer " + FIXTURE),
            ("Content-Type", "application/json"), ("Content-Length", str(len(body))),
            ("X-Session-ID", sid), ("X-Request-ID", rid),
            ("Accept", "text/event-stream" if stream else "application/json"),
        )
        path = CHAT + "/" + rid + "/cancel" if cancel else CHAT
        return self.bridge.handle_http("POST", path, headers, body)

    def frame(self, response, status, content_type="application/json"):
        actual, headers, body = response
        self.assertEqual((actual, headers["Content-Type"]), (status, content_type))
        self.assertIs(type(body), bytes)
        self.assertEqual(headers["Content-Length"], str(len(body)))
        self.assertEqual(headers["Cache-Control"], "no-store")
        return body

    def error(self, response, status, code):
        body = self.frame(response, status)
        self.assertNotIn(b"data:", body)
        self.assertNotIn(b"[DONE]", body)
        decoded = json.loads(body)
        self.assertEqual(set(decoded), {"error"})
        error = decoded["error"]
        self.assertEqual(set(error), {"message", "code", "type", "param"})
        self.assertEqual(error["code"], code)
        self.assertIsNone(error["param"])
        self.assertIsInstance(error["message"], str)
        self.assertTrue(error["message"].strip())
        self.assertNotIn("fixture failure", error["message"])
        self.assertNotIn("RÉPONSE", error["message"])
        expected = "server_error" if status >= 500 else "invalid_request_error"
        self.assertEqual(error["type"], expected)

    def sse(self, response, rid="first"):
        body = self.frame(response, 200, "text/event-stream")
        rows = body.decode("utf-8").split("\n\n")
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[-2:], ["data: [DONE]", ""])
        self.assertEqual(rows.count("data: [DONE]"), 1)
        choices = []
        created = set()
        for row in rows[:3]:
            self.assertTrue(row.startswith("data: "))
            self.assertNotIn("\n", row)
            self.assertNotIn("\r", row)
            event = json.loads(row[6:])
            self.assertEqual(event["object"], "chat.completion.chunk")
            self.assertEqual(event["id"], "chatcmpl-" + rid)
            self.assertEqual(event["model"], "label")
            self.assertIs(type(event["created"]), int)
            created.add(event["created"])
            self.assertEqual(len(event["choices"]), 1)
            choice = event["choices"][0]
            self.assertEqual(choice["index"], 0)
            choices.append(choice)
        self.assertEqual(len(created), 1)
        self.assertEqual([x["finish_reason"] for x in choices], [None, None, "stop"])
        self.assertEqual(choices[0]["delta"], {"role": "assistant"})
        self.assertEqual(choices[-1]["delta"], {})
        self.assertEqual(set(choices[1]["delta"]), {"content"})
        return choices[1]["delta"]["content"]

    def after_failure(self, stage):
        self.provider.hook = None
        self.provider.text = TEXT
        before = list(self.provider.calls)
        self.assertEqual([c[0] for c in before], list(PHASES[:PHASES.index(stage) + 1]))
        self.error(self.post(cancel=True), 404, "not_active")
        self.error(self.post(), 409, "replay")
        if stage == "complete":
            self.error(self.post("next"), 409, "reconcile")
        self.assertEqual(self.provider.calls, before)
        sid = "b" if stage == "complete" else "a"
        self.assertEqual(self.sse(self.post("next", sid), "next"), TEXT)

    def test_sse_matches_json_for_multiline_unicode_and_literal_done_text(self):
        self.provider.text = TEXT + "\ndata: [DONE]\n\n"
        value = self.sse(self.post())
        self.assertEqual(value, self.provider.text)
        self.error(self.post(cancel=True), 404, "not_active")
        regular = json.loads(self.frame(self.post("plain", stream=False), 200))
        self.assertEqual(regular["choices"][0]["message"],
                         {"role": "assistant", "content": value})

    def test_utf8_reply_limit_counts_bytes_before_framing(self):
        self.provider.text = "🐈" * 65536
        self.assertEqual(self.sse(self.post()), self.provider.text)
        self.provider.text += "!"
        self.error(self.post("extra"), 502, "invalid_reply")
        self.error(self.post("later"), 409, "reconcile")
        self.assertEqual([r for s, r, _ in self.provider.calls if s == "complete"],
                         ["first", "extra"])

    def test_invalid_stream_option_precedes_claim(self):
        self.error(self.post(stream="true"), 400, "messages")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.sse(self.post()), TEXT)

    def test_timely_provider_errors_stay_json_and_obey_offer_boundary(self):
        for stage in PHASES:
            for exc, status, code in ((PermissionError, 403, "refused"),
                                      (RuntimeError, 502, "backend_error"),
                                      (TimeoutError, 504, "timeout")):
                with self.subTest(stage=stage, exc=exc.__name__):
                    self.start_case()

                    def fail(phase, rid, deadline, cancelled):
                        if phase == stage:
                            raise exc("fixture failure")

                    self.provider.hook = fail
                    self.error(self.post(), status, code)
                    self.after_failure(stage)

    def test_one_absolute_budget_last_valid_millisecond(self):
        ticks = [1200]

        def advance(stage, rid, deadline, cancelled):
            ticks[0] += 9999 if stage == "complete" else 10000

        self.provider.hook = advance
        with patch("bridge._service._now_ms", lambda: ticks[0]):
            self.assertEqual(self.sse(self.post()), TEXT)
        self.assertEqual(self.provider.calls, [(s, "first", 31200) for s in PHASES])
        self.assertEqual(ticks[0], 31199)

    def test_exclusive_deadline_overrides_success_or_refusal_at_every_phase(self):
        for stage in PHASES:
            for refuse in (False, True):
                with self.subTest(stage=stage, refuse=refuse):
                    self.start_case()
                    ticks = [1200]

                    def expire(phase, rid, deadline, cancelled):
                        if phase == stage:
                            ticks[0] = 31200
                            if refuse:
                                raise PermissionError("fixture failure")
                        else:
                            ticks[0] += 1

                    self.provider.hook = expire
                    with patch("bridge._service._now_ms", lambda: ticks[0]):
                        self.error(self.post(), 504, "timeout")
                        self.after_failure(stage)

    def test_acknowledged_cancel_wins_even_with_late_exception(self):
        for stage in PHASES:
            with self.subTest(stage=stage):
                self.start_case()
                ticks = [1200]
                acks = []

                def stop(phase, rid, deadline, cancelled):
                    if phase == stage:
                        acks.append(self.post(cancel=True))
                        ticks[0] = deadline
                        raise TimeoutError("fixture failure")

                self.provider.hook = stop
                with patch("bridge._service._now_ms", lambda: ticks[0]):
                    self.error(self.post(), 499, "cancelled")
                    self.assertEqual(len(acks), 1)
                    self.assertEqual(json.loads(self.frame(acks[0], 202)),
                                     {"id": "first", "status": "cancelling"})
                    self.after_failure(stage)

    def test_parallel_cancel_targets_only_active_pair_and_suppresses_success(self):
        entered, release = Event(), Event()
        polled, replies = [], []

        def hold(stage, rid, deadline, cancelled):
            if stage == "complete" and rid == "first":
                polled.append(cancelled())
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("fixture failure")
                polled.append(cancelled())

        self.provider.hook = hold
        job = Thread(target=lambda: replies.append(self.post()), daemon=True)
        job.start()
        try:
            self.assertTrue(entered.wait(5))
            self.error(self.post("wrong", cancel=True), 404, "not_active")
            self.error(self.post(sid="b", cancel=True), 404, "not_active")
            self.error(self.post("busy"), 409, "busy")
            self.assertEqual(self.sse(self.post("other", "b"), "other"), TEXT)
            self.assertEqual(replies, [])
            self.assertEqual(json.loads(self.frame(self.post(cancel=True), 202)),
                             {"id": "first", "status": "cancelling"})
            self.assertEqual(replies, [])
        finally:
            release.set()
            job.join(5)
        self.assertFalse(job.is_alive())
        self.assertEqual(polled, [False, True])
        self.assertEqual(len(replies), 1)
        self.error(replies[0], 499, "cancelled")
        self.error(self.post(cancel=True), 404, "not_active")
        self.error(self.post("busy"), 409, "reconcile")
        self.assertEqual([r for s, r, _ in self.provider.calls if s == "complete"],
                         ["first", "other"])
