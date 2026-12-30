"""Progressive public Bridge contract. No SDK, listener or real delivery."""
from dataclasses import replace
import hashlib
import json
import unittest
from unittest.mock import patch

from bridge import Reply, Session, create_bridge


PATH = "/v1/chat/completions"
FIXTURE = "0123456789abcdef" * 4  # inert local test vector only
DONE = b"data: [DONE]\n\n"
CHUNKS = ("Hello", " ", "🌱\r\n\n", "data: [DONE]", "\u2028Русский")
FIRST = Session("one", "profile", "c1", "win", "plugin", "https://example.test",
                "https://example.test/c1", "local")
SECOND = replace(FIRST, session_id="two", chat_key="c2", address=FIRST.origin + "/c2")


def post(rid="first", sid="one", **options):
    payload = {"model": "local", "stream": True,
               "messages": [{"role": "user", "content": "Добрый день"}]}
    raw = json.dumps(payload | options, ensure_ascii=False).encode()
    pairs = (("Host", "127.0.0.1:8080"), ("Authorization", "Bearer " + FIXTURE),
             ("X-Session-ID", sid), ("X-Request-ID", rid), ("Content-Length", str(len(raw))),
             ("Content-Type", "application/json"), ("X-Stainless-Retry-Count", "0"))
    return "POST", PATH, pairs, raw


class Local:
    sessions = (FIRST, SECOND)

    def __init__(self):
        self.parts = CHUNKS
        self.closes = 0
        self.calls = []
        self.after = None
        self.receipt = lambda req, text: Reply(req, text)

    def reserve(self, req, *, deadline_ms):
        self.calls.append(("reserve", req, deadline_ms))
        return True

    def ready(self, req, *, deadline_ms):
        self.calls.append(("ready", req, deadline_ms))
        return True

    def complete(self, req, messages, *, deadline_ms, cancelled):
        self.calls.append(("buffered", req, deadline_ms))
        return Reply(req, "".join(self.parts))

    def stream(self, req, messages, *, deadline_ms, cancelled):
        self.calls.append(("stream", req, deadline_ms))
        self.messages = messages
        try:
            for part in self.parts:
                yield Reply(req, part)
                if self.after:
                    self.after(req, cancelled)
            return self.receipt(req, "".join(self.parts))
        finally:
            self.closes += 1


class Progressive(unittest.TestCase):
    def setUp(self):
        self.local = Local()
        self.app = create_bridge(token=FIXTURE, backend=self.local)
        self.writes = []
        self.hook = None

    def send(self, status, headers, raw):
        self.writes.append((status, headers, raw))
        if self.hook:
            return self.hook(len(self.writes))
        return True

    def perform(self, *args):
        self.assertTrue(callable(getattr(self.app, "stream_http", None)),
                        "no progressive HTTP output boundary")
        return self.app.stream_http(*(args or post()), send=self.send)

    def cancel(self, sid="one"):
        pairs = tuple(pair for pair in post(sid=sid)[2] if pair[0] != "Content-Length")
        return self.app.handle_http("POST", PATH + "/first/cancel", pairs, b"")[0]

    def error(self, code):
        self.assertEqual(len(self.writes), 1)
        actual, headers, raw = self.writes[0]
        self.assertEqual(actual, code)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(int(headers["Content-Length"]), len(raw))
        self.assertIn("error", json.loads(raw))
        self.assertNotIn(DONE, raw)

    def incomplete(self):
        self.assertGreater(len(self.writes), 0)
        self.assertEqual(self.writes[0][0], 200)
        data = b"".join(w[2] for w in self.writes)
        for marker in (DONE, b'"finish_reason":"stop"', b'"error":', b"private-marker"):
            self.assertNotIn(marker, data)
        self.assertTrue(all(w[:2] == (None, None) for w in self.writes[1:]))
        self.assertEqual(self.local.closes, 1)
        self.assertEqual(self.cancel(), 404)
        for rid, code in (("first", "replay"), ("fresh", "reconcile")):
            status, _, raw = self.app.handle_http(*post(rid))
            self.assertEqual((status, json.loads(raw)["error"]["code"]), (409, code))
        self.local.parts = CHUNKS  # independent session gets a valid reply
        self.assertEqual(self.app.handle_http(*post("fresh", "two"))[0], 200)

    def test_interleaving_and_correlated_final_receipt(self):
        positions = []
        self.local.after = lambda req, cancel: positions.append(len(self.writes))
        self.assertEqual(self.perform(), 200)
        self.assertEqual(positions, [2, 3, 4, 5, 6])
        self.assertEqual(self.local.closes, 1)
        self.assertEqual([x[0] for x in self.local.calls], ["reserve", "ready", "stream"])
        self.assertEqual(len({x[2] for x in self.local.calls}), 1)
        req = self.local.calls[0][1]
        self.assertTrue(all(x[1] is req for x in self.local.calls))
        self.assertIs(req.session, FIRST)
        self.assertEqual(req.input_digest, hashlib.sha256(post()[-1]).hexdigest())
        self.assertEqual(self.local.messages, (("user", "Добрый день"),))
        status, headers, _ = self.writes[0]
        self.assertEqual((status, headers["Content-Type"]), (200, "text/event-stream"))
        self.assertNotIn("Content-Length", headers)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertTrue(all(w[:2] == (None, None) for w in self.writes[1:]))
        raw = b"".join(w[2] for w in self.writes)
        self.assertTrue(raw.endswith(DONE))
        self.assertEqual(raw.count(DONE), 1)
        rows = raw[:-len(DONE)].split(b"\n\n")[:-1]
        self.assertTrue(all(row.startswith(b"data: ") for row in rows))
        events = [json.loads(row[6:]) for row in rows]
        self.assertEqual({e["id"] for e in events}, {"chatcmpl-first"})
        self.assertEqual(len({e["created"] for e in events}), 1)
        self.assertEqual({e["object"] for e in events}, {"chat.completion.chunk"})
        self.assertEqual({e["model"] for e in events}, {"local"})
        choices = [e["choices"][0] for e in events]
        self.assertEqual([x["finish_reason"] for x in choices], [None] * 6 + ["stop"])
        self.assertEqual([x["delta"] for x in choices],
                         [{"role": "assistant"}] + [{"content": c} for c in CHUNKS] + [{}])
        self.assertEqual(self.cancel(), 404)
        self.assertEqual(self.app.handle_http(*post())[0], 409)
        self.assertEqual(self.app.handle_http(*post("next"))[0], 200)

    def test_http_errors_before_reservation(self):
        pairs = post()[2]
        for request, status in (
            (post(model="another"), 404), (post(tools=[]), 400),
            (("POST", PATH, pairs[1:], post()[-1]), 400),
            (("POST", PATH, pairs[:1] + pairs[2:], post()[-1]), 401),
            (("POST", PATH, pairs + (pairs[0],), post()[-1]), 401),
        ):
            self.writes.clear()
            self.assertEqual(self.perform(*request), status)
            self.error(status)
        self.assertEqual(self.local.calls, [])

    def test_stream_requires_capable_provider_without_fallback(self):
        self.local.stream = None
        self.assertEqual(self.perform(), 503)
        self.error(503)
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.app.handle_http(*post("legacy"))[0], 200)
        self.assertEqual(self.local.calls[-1][0], "buffered")

    def test_json_stays_a_single_write(self):
        self.assertEqual(self.perform(*post(stream=False)), 200)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(json.loads(self.writes[0][2])["object"], "chat.completion")
        self.assertEqual(self.local.calls[-1][0], "buffered")

    def test_ambiguous_json_handoff_blocks_next_chat(self):
        self.hook = lambda n: False
        self.assertEqual(self.perform(*post(stream=False)), 499)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.app.handle_http(*post("next"))[0], 409)

    def test_late_terminal_ack_is_uncertain_not_local_success(self):
        with patch("bridge._service._now_ms", return_value=7) as clock:
            def slow_ack(n):
                if self.writes[-1][2].endswith(DONE):
                    clock.return_value += self.app._timeout_ms
                return True
            self.hook = slow_ack
            self.assertEqual(self.perform(), 504)
        self.assertEqual(len(self.writes), 7)
        self.assertEqual(self.app.handle_http(*post("next"))[0], 409)

    def test_cancel_from_role_before_first_content(self):
        seen = []

        def observe(n):
            seen.extend((self.cancel("two"), self.cancel()))
            return True

        self.hook = observe
        self.assertEqual(self.perform(), 499)
        self.assertEqual(seen, [404, 202])
        self.assertEqual(len(self.writes), 1)
        self.incomplete()

    def test_disconnect_closes_before_next_pull(self):
        self.hook = lambda n: n < 2
        self.assertEqual(self.perform(), 499)
        self.assertEqual(len(self.writes), 2)
        self.incomplete()

    def test_ambiguous_terminal_write_holds_fence(self):
        seen = []

        def disconnect(n):
            if self.writes[-1][2].endswith(DONE):
                seen.append(self.cancel())
                raise OSError("private-marker")
            return True

        self.hook = disconnect
        self.assertEqual(self.perform(), 499)
        self.assertEqual(seen, [404])
        self.assertEqual(self.app.handle_http(*post("next"))[0], 409)
        self.assertEqual(len(self.writes), 7)

    def test_wrong_chat_receipt(self):
        self.local.receipt = lambda r, t: Reply(replace(r, session=SECOND), t)
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_equal_but_different_request_for_delta(self):
        def wrong(req, messages, **kwargs):
            yield Reply(replace(req), "not this request")
        self.local.stream = wrong
        self.assertEqual(self.perform(), 502)
        self.error(502)
        self.assertEqual(self.app.handle_http(*post("next"))[0], 409)

    def test_missing_receipt_is_not_success(self):
        self.local.receipt = lambda r, t: None
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_mismatched_final_text_is_not_success(self):
        self.local.receipt = lambda r, t: Reply(r, t + "!")
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_provider_failure_never_injects_second_http_response(self):
        def interrupt(req, cancelled):
            raise RuntimeError("private-marker")
        self.local.after = interrupt
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_deadline_includes_sink_backpressure(self):
        with patch("bridge._service._now_ms", return_value=7) as clock:
            def slow(n):
                if n == 2:
                    clock.return_value += self.app._timeout_ms
                return True
            self.hook = slow
            self.assertEqual(self.perform(), 504)
        self.incomplete()

    def test_combined_utf8_limit(self):
        self.local.parts = ("猫" * 87381, "é")
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_delta_count_is_bounded(self):
        self.local.parts = ("x",) * 4097
        self.assertEqual(self.perform(), 502)
        self.incomplete()

    def test_split_synthetic_marker_is_withheld(self):
        self.local.parts = ("hello!", FIXTURE[:8], FIXTURE[8:21], FIXTURE[21:])
        self.assertEqual(self.perform(), 502)
        self.incomplete()
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(json.loads(self.writes[-1][2][6:])["choices"][0]["delta"],
                         {"content": "hello!"})

    def test_safe_partial_prefix_flushed_only_at_confirmed_end(self):
        self.local.parts = ("OK!", FIXTURE[:19])
        self.assertEqual(self.perform(), 200)
        self.assertEqual(json.loads(self.writes[-2][2][6:])["choices"][0]["delta"],
                         {"content": FIXTURE[:19]})
        self.assertTrue(self.writes[-1][2].endswith(DONE))

    def test_unavailable_or_malformed_provider_data_before_stream(self):
        for i, chunks in enumerate(((), ("",), ("\0",), ("\ud800",), (None,))):
            self.local = Local()
            self.local.parts = chunks
            self.app = create_bridge(token=FIXTURE, backend=self.local)
            self.writes.clear()
            self.assertEqual(self.perform(*post("invalid" + str(i))), 502)
            self.error(502)
            self.assertEqual(self.local.closes, 1)
