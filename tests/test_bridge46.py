"""A044–047: public entry point only, bounded in-process test doubles."""

from dataclasses import replace
from hashlib import sha256
import json
from threading import Event, Thread
import unittest
from unittest.mock import patch

from bridge import Reply, Session, create_bridge


KEY = "a" * 64  # synthetic value only
AUTH = {"Authorization": "Bearer " + KEY}
HEAD = {**AUTH, "X-Session-ID": "one", "X-Request-ID": "r1", "Content-Type": "application/json"}
FIRST = Session("one", "p1", "c1", "w1", "plugin1", "https://example.test",
                "https://example.test/c/1", "fixture")
SECOND = Session("two", "p2", "c2", "w2", "plugin2", "https://example.test",
                 "https://example.test/c/2", "fixture.2")
MODELS = "/v1/models"
CHAT = "/v1/chat/completions"
CANCEL = CHAT + "/r1/cancel"
MESSAGE = {"role": "user", "content": "пример"}
PAYLOAD = {"model": "fixture", "messages": [MESSAGE]}


def body(**changes):
    return json.dumps(PAYLOAD | changes).encode()


class Local:
    sessions = (FIRST, SECOND)

    def __init__(self):
        self.claims = {}
        self.offers = []
        self.ready_calls = []

    def reserve(self, request, *, deadline_ms):
        if request.request_id in self.claims:
            return False
        self.claims[request.request_id] = (request, deadline_ms)
        return True

    def ready(self, request, *, deadline_ms):
        self.ready_calls.append((request, deadline_ms))
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.offers.append((request, messages, deadline_ms))
        return Reply(request, "ответ\n\ndata: [DONE]\n\u2028")


class PublicBridge(unittest.TestCase):
    def setUp(self):
        self.local = Local()
        self.app = create_bridge(token=KEY, backend=self.local)

    def call(self, status, *, app=None, path=CHAT, method="POST", headers=HEAD, data=None):
        data = (body() if path == CHAT else b"") if data is None else data
        code, fields, raw = (app or self.app).handle(method, path, headers, data)
        self.assertEqual(code, status, (code, raw[:200]))
        self.assertEqual(fields["Cache-Control"], "no-store")
        self.assertEqual(fields["Content-Length"], str(len(raw)))
        self.assertEqual(fields["Content-Type"], "application/json")
        self.assertNotIn(KEY, repr(fields) + repr(raw))
        parsed = json.loads(raw)
        if code >= 400:
            self.assertEqual(set(parsed), {"error"})
            self.assertEqual(set(parsed["error"]), {"message", "code", "type", "param"})
            self.assertNotIn("private", repr(parsed))
            self.assertNotIn(b"[DONE]", raw)
        return parsed

    def test_bad_configuration_never_opens(self):
        for value in (None, False, "", KEY[:-1], KEY + "a", KEY.upper(), KEY + "\n", "z" * 64):
            with self.assertRaises(ValueError):
                create_bridge(token=value, backend=None)
        for value in (None, (), [], (None,), (FIRST,) * 65, (FIRST, FIRST),
                      (FIRST, replace(SECOND, chat_key="c1")),
                      (FIRST, replace(SECOND, address=FIRST.address)),
                      (replace(FIRST, address="https://different.test/c/1"),),
                      (replace(FIRST, address=FIRST.origin + "/../other"),),
                      (replace(FIRST, origin="http://example.test"),),
                      (replace(FIRST, session_id="../other"),),
                      (replace(FIRST, model=""),)):
            self.local.sessions = value
            with self.assertRaises(ValueError):
                create_bridge(token=KEY, backend=self.local)
        self.local.sessions = (FIRST,)
        for port in ("reserve", "ready", "complete"):
            with patch.object(self.local, port, None), self.assertRaises(ValueError):
                create_bridge(token=KEY, backend=self.local)

    def test_authorize_first_everywhere_and_hide_malformed_inputs(self):
        for candidate in (None, {}, [], {"Authorization": 1}, {"Authorization": "bearer  " + KEY},
                          {"Authorization": "Bearer " + "b" * 64}, {"authorization": "Basic " + KEY},
                          {"Authorization": "Bearer " + KEY + "\r\n"},
                          {**AUTH, "authorization": "Bearer " + KEY},
                          {**AUTH, "x": "v" * 8192}):
            for path in (MODELS, CHAT, CANCEL, "/other"):
                self.call(401, headers=candidate, path=path, data=b"private")
        self.assertFalse(self.local.claims)
        self.assertNotIn(KEY, repr(self.app))

    def test_discovery_without_provider_invents_no_model(self):
        app = create_bridge(token=KEY, backend=None)
        self.assertEqual(self.call(200, app=app, method="GET", path=MODELS,
                                   headers={"authorization": "bearer " + KEY}),
                         {"object": "list", "data": []})
        self.call(503, app=app)

    def test_models_are_configured_not_inferred(self):
        self.local.sessions = ()  # cannot change a live session table
        catalog = self.call(200, path=MODELS, method="GET", headers=AUTH)
        self.assertEqual([x["id"] for x in catalog["data"]], ["fixture", "fixture.2"])
        self.assertTrue(all(x["object"] == "model" for x in catalog["data"]))
        self.assertNotIn(FIRST.address, repr(catalog))
        self.assertFalse(self.local.claims)

    def test_host_and_framing_constraints(self):
        for field in ({"Host": "localhost"}, {"Host": "127.0.0.1:65536"}, {"Host": "0.0.0.0"},
                      {"Host": "127.0.0.1:0"}, {"Host": "127.0.0.1:80@other"}):
            self.call(403, headers=HEAD | field)
        for field in ({"Origin": "https://example.test"}, {"Forwarded": "for=127.0.0.1"},
                      {"Transfer-Encoding": "chunked"}, {"Content-Length": "01"},
                      {"Cookie": "private"}, {"X-Profile-ID": "p1"}):
            self.call(400, headers=HEAD | field)
        self.call(200, headers=HEAD | {"Host": "127.0.0.1:65535", "Content-Length": str(len(body())),
                                       "Content-Type": "application/json; charset=UTF-8"})

    def test_bad_route_method_and_framing_do_not_reserve(self):
        for path in (CHAT + "/", MODELS + "?query", "https://example.test" + CHAT, "/v1/tools"):
            self.call(404, path=path)
        self.call(405, method="GET")
        self.call(405, path=MODELS)
        self.call(405, path=CANCEL, method="DELETE")
        self.call(400, method="GET", path=MODELS, data=b"{}")
        self.call(400, path=CANCEL, data=b"{}")
        self.call(400, data=bytearray(body()))
        self.call(413, data=b"x" * (256 * 1024 + 1))
        self.call(415, headers=HEAD | {"Content-Type": "text/plain"})
        self.call(415, headers={k: v for k, v in HEAD.items() if k != "Content-Type"})
        self.assertFalse(self.local.claims)

    def test_malformed_json_rejected_before_claim(self):
        for raw in (b"", b"\xff", b"[]", b"{}",
                    b'{"model":"fixture","model":"fixture","messages":[]}',
                    b'{"model":"fixture","messages":[{"role":"user","content":"a","content":"b"}]}',
                    b"[" * 1500 + b"]" * 1500, b'{"stream":NaN}', b'{"value":1e999}',
                    body(stream=1), body(model=[]), body(messages=[None]), body(messages=[]),
                    body(messages=[MESSAGE] * 129), body(messages=[MESSAGE | {"name": "tool"}]),
                    body(messages=[MESSAGE | {"content": "\ud800"}]), body(messages=[MESSAGE] * 2),
                    body(messages=[MESSAGE | {"content": " \n"}]), body(messages=[{"role": "user"}]),
                    body(messages=[MESSAGE | {"content": "\x00"}]), body(messages=[MESSAGE, MESSAGE]),
                    body(messages=[MESSAGE | {"role": "tool"}]), body(messages=[MESSAGE | {"role": "system"}]),
                    body(messages=[MESSAGE, MESSAGE | {"role": "assistant"}]),
                    body(delegate=True), body(tools=[]), body(session_id="two"), body(route="direct")):
            self.call(400, data=raw)
        self.assertFalse(self.local.claims)

    def test_request_pins_identity_and_exact_bytes(self):
        raw = body(messages=[{"role": "system", "content": "context"}, MESSAGE,
                             {"role": "assistant", "content": "prior"},
                             {"role": "user", "content": '{"tool_calls":[]}'}])
        response = self.call(200, data=raw)
        self.assertEqual(response["object"], "chat.completion")
        self.assertEqual(response["id"], "chatcmpl-r1")
        self.assertEqual(response["choices"][0]["finish_reason"], "stop")
        self.assertEqual(response["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(response["model"], FIRST.model)
        identity, messages, deadline = self.local.offers[0]
        self.assertIs(identity.session, FIRST)
        self.assertEqual(identity.input_digest, sha256(raw).hexdigest())
        self.assertEqual(self.local.claims["r1"], (identity, deadline))
        self.assertEqual(self.local.ready_calls, [(identity, deadline)])
        self.assertEqual(messages[-1], ("user", '{"tool_calls":[]}'))
        self.assertNotIn("tool_calls", repr(identity))

    def test_session_boundaries_and_continuation(self):
        for field in ("X-Session-ID", "X-Request-ID"):
            self.call(400, headers={k: v for k, v in HEAD.items() if k != field})
            self.call(400, headers=HEAD | {field: "bad/id"})
        self.call(404, headers=HEAD | {"X-Session-ID": "missing"})
        other = HEAD | {"X-Session-ID": "two"}
        self.call(404, headers=other)
        self.call(404, data=body(model=SECOND.model))
        self.assertFalse(self.local.offers)
        self.call(200)
        self.call(200, headers=HEAD | {"X-Request-ID": "r2"})
        self.call(200, headers=other | {"X-Request-ID": "r3"}, data=body(model=SECOND.model))
        self.assertEqual([r.session for r, _, _ in self.local.offers], [FIRST, FIRST, SECOND])

    def test_no_replay_even_with_changed_body_other_session_or_restart(self):
        self.call(200)
        self.call(409)
        self.call(409, data=body(stream=True))
        self.call(409, headers=HEAD | {"X-Session-ID": "two"}, data=body(model=SECOND.model))
        restarted = create_bridge(token=KEY, backend=self.local)
        self.call(409, app=restarted)
        self.assertEqual(len(self.local.offers), 1)
        self.assertEqual(len(self.local.ready_calls), 1)

    def test_bounded_claims_never_evict(self):
        with patch.object(self.app, "_capacity", 1):
            self.call(200)
            self.call(503, headers=HEAD | {"X-Request-ID": "r2"})
            self.call(409)
        self.assertEqual(len(self.local.offers), 1)

    def test_opt_in_and_guard_require_literal_true(self):
        for name, code in (("ready", 403), ("reserve", 409)):
            for denial in (1, False, None, "yes"):
                local = Local()
                with patch.object(local, name, return_value=denial):
                    app = create_bridge(token=KEY, backend=local)
                    self.call(code, app=app)
                    self.call(409, app=app)
                    self.assertFalse(local.offers)

    def test_backend_faults_no_leaks_and_no_second_offer(self):
        for exception, status in ((TimeoutError, 504), (PermissionError, 403), (ValueError, 502)):
            local = Local()
            with patch.object(local, "complete", side_effect=exception("private")) as offer:
                app = create_bridge(token=KEY, backend=local)
                self.call(status, app=app, data=body(stream=True))
                self.call(409, app=app)
                self.call(409, app=app, headers=HEAD | {"X-Request-ID": "next"})
                offer.assert_called_once()

    def test_malformed_or_wrong_receipt_cannot_be_forwarded(self):
        for data in (None, "", "\udfff", "a" * (256 * 1024 + 1), {"text": "private"}):
            local = Local()
            local.complete = lambda req, *a, **k: Reply(req, data)
            self.call(502, app=create_bridge(token=KEY, backend=local))
        self.local.complete = lambda req, *a, **k: Reply(replace(req, session=SECOND), "private")
        self.call(502)
        self.call(409, headers=HEAD | {"X-Request-ID": "new"})

    def test_deadline_before_offer_and_after_late_success(self):
        for ticks, count in (((1, 1, 1, 30001), 0), ((1, 1, 1, 2, 30001), 1)):
            local = Local()
            with patch("bridge._service._now_ms", side_effect=ticks):
                self.call(504, app=create_bridge(token=KEY, backend=local), data=body(stream=True))
            self.assertEqual(len(local.offers), count)

    def test_buffered_sse_has_one_stop_and_one_real_done(self):
        code, fields, raw = self.app.handle("POST", CHAT, HEAD, body(stream=True))
        self.assertEqual((code, fields["Content-Type"]), (200, "text/event-stream"))
        self.assertEqual(int(fields["Content-Length"]), len(raw))
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
        parts = raw.split(b"\n\n")
        self.assertEqual(parts[-2:], [b"data: [DONE]", b""])
        chunks = [json.loads(part.removeprefix(b"data: ")) for part in parts[:-2]]
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(c["object"] == "chat.completion.chunk" and c["id"] == "chatcmpl-r1"
                            and c["model"] == FIRST.model for c in chunks))
        choices = [c["choices"][0] for c in chunks]
        self.assertEqual([c["finish_reason"] for c in choices], [None, None, "stop"])
        self.assertEqual(choices[0]["delta"], {"role": "assistant"})
        self.assertEqual(choices[1]["delta"]["content"], "ответ\n\ndata: [DONE]\n\u2028")
        self.assertEqual(choices[2]["delta"], {})

    def test_cancel_matching_active_only_and_no_success_after_cancel(self):
        started, release = Event(), Event()
        cancelled_seen, output = [], []

        def hold(request, messages, *, deadline_ms, cancelled):
            started.set()
            release.wait(3)
            cancelled_seen.append(cancelled())
            return Reply(request, "private")

        self.local.complete = hold
        job = Thread(target=lambda: output.append(self.app.handle("POST", CHAT, HEAD, body(stream=True))))
        job.start()
        try:
            self.assertTrue(started.wait(2))
            self.call(409)
            self.call(409, headers=HEAD | {"X-Request-ID": "sibling"})
            self.call(401, path=CANCEL, headers={})
            self.call(404, path=CANCEL, headers=HEAD | {"X-Session-ID": "two"})
            self.call(400, path=CANCEL, headers=HEAD | {"X-Request-ID": "other"})
            self.call(404, path=CHAT + "/other/cancel", headers=AUTH | {"X-Session-ID": "one"})
            self.assertEqual(self.call(202, path=CANCEL)["status"], "cancelling")
        finally:
            release.set()
            job.join(4)
        self.assertFalse(job.is_alive())
        self.assertEqual(cancelled_seen, [True])
        self.assertEqual(output[0][0], 499)
        self.assertNotIn(b"private", output[0][2])
        self.assertNotIn(b"[DONE]", output[0][2])
        self.call(404, path=CANCEL)
        self.call(409)
