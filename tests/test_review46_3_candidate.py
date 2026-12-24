"""Independent offline consumer probes against the R2 bridge implementation.

No listener, real credential, browser, installation, SDK or live client. The
backend is a recording fixture; this file never authorizes or sends a reply.
Run from an isolated project copy with the two original test_review46_3_*.py files:
    python3 -B -S -m unittest discover -s tests -p 'test_review46_3*.py' -v
"""
import hashlib
import json
import unittest

from bridge import Reply, Session, create_bridge
import test_review46_3_public as consumer


CHAT = "/v1/chat/completions"
CATALOGUE = "/v1/models"
# Deliberately public, synthetic fixture marker; not an account credential.
FIXTURE = "a" * 64
AUTH = {"Authorization": "Bearer " + FIXTURE}
TEXT = "Проверка 42.\nВторая строка ✓"
MODEL = "fixture.local"
MESSAGES = (("system", "Тест"), ("user", "Первый"),
            ("assistant", "Ответ"), ("user", "Продолжение"))


def transcript(stream=False, turns=MESSAGES):
    data = {"model": MODEL, "messages": [
        {"role": role, "content": text} for role, text in turns
    ]}
    if stream:
        data["stream"] = True
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


class RecordOnly:
    """Synthetic callbacks. No network, external service, real user or data."""
    sessions = tuple(Session(s, "profile-" + s, "chat-" + s, "window-" + s,
                             "plugin-" + s, "https://review.invalid",
                             "https://review.invalid/" + s, MODEL)
                     for s in ("first", "second"))

    def __init__(self):
        self.claims = {}
        self.offers = []
        self.timeout = False
        self.ready_now = True
        self.on_offer = None

    def reserve(self, request, *, deadline_ms):
        if request.request_id in self.claims:
            return False
        self.claims[request.request_id] = (request, deadline_ms)
        return True

    def ready(self, request, *, deadline_ms):
        return self.ready_now and self.claims[request.request_id] == (request, deadline_ms)

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.offers.append((request, messages, deadline_ms))
        if self.timeout:
            raise TimeoutError
        if self.on_offer:
            self.on_offer()
        return Reply(request, TEXT)


class NewBuildWireConsumer(unittest.TestCase):
    def setUp(self):
        self.record = RecordOnly()
        self.app = create_bridge(token=FIXTURE, backend=self.record)

    def post(self, rid, *, sid="first", stream=False, extra=None, turns=MESSAGES):
        body = transcript(stream, turns)
        headers = AUTH | {"X-Session-ID": sid, "X-Request-ID": rid,
                          "Content-Type": "application/json; charset=utf-8",
                          "Content-Length": str(len(body))}
        status, fields, raw = self.app.handle("POST", CHAT, headers | (extra or {}), body)
        self.assertEqual(len(raw), int(fields["Content-Length"]))
        return status, fields, raw

    def assert_problem(self, result, status, code):
        got, fields, raw = result
        self.assertEqual(got, status)
        self.assertEqual(fields["Content-Type"], "application/json")
        problem = json.loads(raw)["error"]
        self.assertEqual(problem["code"], code)
        self.assertIsInstance(problem["message"], str)
        self.assertIsInstance(problem["type"], str)
        self.assertIsNone(problem["param"])
        self.assertNotIn(b"[DONE]", raw)

    def test_discovery_shared_label_is_one_model(self):
        status, headers, raw = self.app.handle("GET", CATALOGUE, AUTH, b"")
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        data = json.loads(raw)
        self.assertEqual(consumer.check_catalogue(data), (MODEL,))
        self.assertEqual(data["data"][0]["object"], "model")
        self.assertFalse(self.record.claims)

    def test_json_consumer_reads_one_correlated_utf8_choice(self):
        status, headers, raw = self.post("plain")
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        data = json.loads(raw)
        consumer.check_plain(data, MODEL, TEXT)
        self.assertEqual(data["id"], "chatcmpl-plain")
        self.assertIs(type(data["created"]), int)
        req, messages, deadline = self.record.offers[0]
        self.assertEqual(messages, MESSAGES)
        self.assertEqual(req.input_digest, hashlib.sha256(transcript()).hexdigest())
        self.assertEqual(self.record.claims["plain"], (req, deadline))

    def test_buffered_sse_consumed_by_original_independent_oracle(self):
        status, headers, raw = self.post("buffered", stream=True)
        self.assertEqual((status, headers["Content-Type"]), (200, "text/event-stream"))
        consumer.check_sse(raw, MODEL, TEXT)
        self.assertEqual(raw.count(b"data: [DONE]\n\n"), 1)
        frames = [json.loads(e[6:]) for e in raw.split(b"\n\n")[:-2]]
        self.assertEqual({e["id"] for e in frames}, {"chatcmpl-buffered"})
        self.assertEqual(len({e["created"] for e in frames}), 1)
        self.assertEqual(len(self.record.offers), 1)

    def test_session_choice_and_transcript_preserved(self):
        one = (("user", "Первый"),)
        self.assertEqual(self.post("one", turns=one)[0], 200)
        self.assertEqual(self.post("two")[0], 200)
        self.assertEqual(self.post("three", sid="second", turns=one)[0], 200)
        self.assertEqual([(r.session.chat_key, m) for r, m, _ in self.record.offers],
                         [("chat-first", one), ("chat-first", MESSAGES), ("chat-second", one)])

    def test_missing_authorization_returns_structured_error(self):
        self.assert_problem(self.app.handle("GET", CATALOGUE, {}, b""), 401, "unauthorized")
        self.assertFalse(self.record.claims)

    def test_followup_requires_explicit_session_and_request_ids(self):
        headers = AUTH | {"Content-Type": "application/json"}
        self.assert_problem(self.app.handle("POST", CHAT, headers, transcript()), 400, "identity")
        self.assertFalse(self.record.claims)

    def test_documented_header_subset_is_not_general_http_support(self):
        # A plain client preference is outside the documented subset.
        self.assert_problem(self.post("pref", extra={"Accept-Encoding": "identity"}),
                            400, "headers")
        self.assertFalse(self.record.claims)

    def test_existing_request_is_not_offered_twice(self):
        self.assertEqual(self.post("once")[0], 200)
        self.assert_problem(self.post("once"), 409, "replay")
        self.assertEqual(len(self.record.offers), 1)

    def test_unavailable_session_stops_before_content(self):
        self.record.ready_now = False
        self.assert_problem(self.post("busy", stream=True), 403, "not_ready")
        self.assertFalse(self.record.offers)

    def test_timeout_remains_json_and_next_turn_requires_reconciliation(self):
        self.record.timeout = True
        self.assert_problem(self.post("timeout", stream=True), 504, "timeout")
        self.record.timeout = False
        self.assert_problem(self.post("follow"), 409, "reconcile")
        self.assertEqual(self.post("independent", sid="second")[0], 200)
        self.assertEqual([x.request_id for x, _, _ in self.record.offers],
                         ["timeout", "independent"])

    def test_cooperative_cancel_suppresses_buffered_success(self):
        replies = []
        def cancel():
            replies.append(self.app.handle("POST", CHAT + "/cancelled/cancel",
                                           AUTH | {"X-Session-ID": "first"}, b""))
        self.record.on_offer = cancel
        self.assert_problem(self.post("cancelled", stream=True), 499, "cancelled")
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0][0], 202)
        self.assertEqual(json.loads(replies[0][2])["status"], "cancelling")
        self.assertEqual(len(self.record.offers), 1)


if __name__ == "__main__":
    unittest.main()
