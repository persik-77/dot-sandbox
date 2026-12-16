"""Independent urllib consumer of the public, non-streaming Bridge contract.

No SDK, listener or provider. The sole transport forwards prepared urllib
requests to handle_http in memory. Only the fixture imports the product.
"""
from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
import unittest
from urllib.error import HTTPError
from urllib.request import (AbstractHTTPHandler, HTTPDefaultErrorHandler,
                            HTTPErrorProcessor, OpenerDirector, Request)
from urllib.response import addinfourl


ROOT = "http://127.0.0.1:8081/v1/"
DUMMY = "a" * 64  # public test placeholder, no real credentials


class MemoryOnly(AbstractHTTPHandler):
    """Use urllib's own Host, content length and UA generation, never a socket."""

    http_request = AbstractHTTPHandler.do_request_

    def __init__(self, dispatch):
        super().__init__()
        self.dispatch = dispatch
        self.calls = []

    def http_open(self, request):
        if request.host != "127.0.0.1:8081":
            raise AssertionError("unexpected fixture destination")
        body = request.data or b""
        self.calls.append((request.get_method(), request.selector, body))
        status, fields, raw = self.dispatch(
            request.get_method(), request.selector, tuple(request.header_items()), body)
        headers = Message()
        for name, value in fields.items():
            headers[name] = value
        wrapped = addinfourl(BytesIO(raw), headers, request.full_url, status)
        wrapped.msg = "In memory"
        return wrapped


class TextClient:
    def __init__(self, transport):
        # No default opener, proxy, redirects, cookies, or network fallback.
        self.opener = OpenerDirector()
        for handler in (transport, HTTPDefaultErrorHandler(), HTTPErrorProcessor()):
            self.opener.add_handler(handler)

    def fetch(self, path, payload=None, **headers):
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = 'application/json; charset="UTF-8"'
        headers.update({"Accept": "application/json", "Authorization": "Bearer " + DUMMY})
        with self.opener.open(Request(ROOT + path, data=data, headers=headers)) as response:
            if response.status != 200:
                raise ValueError("unexpected success status")
            return self.decode(response)

    @staticmethod
    def decode(response):
        raw = response.read()
        if response.headers.get_content_type() != "application/json":
            raise ValueError("expected JSON")
        if response.headers.get("Content-Length") != str(len(raw)):
            raise ValueError("invalid byte length")
        if response.headers.get("Cache-Control") != "no-store":
            raise ValueError("missing no-store")
        return json.loads(raw.decode("utf-8"))

    def chat(self, sid, rid, model, turns, **options):
        return self.fetch("chat/completions",
                          {"model": model, "messages": turns, **options},
                          **{"X-Session-ID": sid, "X-Request-ID": rid})


def user(content):
    return {"role": "user", "content": content}


class LocalAPI(unittest.TestCase):
    def setUp(self):
        from bridge import Reply, Session, create_bridge

        def session(sid, model):
            origin = "https://fixture.invalid"
            return Session(sid, "fixture", "chat-" + sid, "window", "plugin",
                           origin, origin + "/" + sid, model)

        events = self.events = []

        class Fixture:
            sessions = (session("one", "zeta"), session("two", "alpha"),
                        session("three", "alpha"))

            def reserve(self, request, *, deadline_ms):
                events.append(("reserve", request.request_id, request.input_digest))
                return True

            def ready(self, request, *, deadline_ms):
                events.append(("ready", request.request_id))
                return True

            def complete(self, request, messages, *, deadline_ms, cancelled):
                sid = request.session.session_id
                events.append(("complete", sid, messages))
                return Reply(request, sid + ": " + messages[-1][1])

        self.transport = MemoryOnly(create_bridge(token=DUMMY, backend=Fixture()).handle_http)
        self.client = TextClient(self.transport)

    def check_reply(self, value, rid, model, answer):
        self.assertNotIn("error", value)
        self.assertEqual(value["object"], "chat.completion")
        self.assertEqual(value["id"], "chatcmpl-" + rid)
        self.assertEqual(value["model"], model)
        self.assertIs(type(value["created"]), int)
        self.assertGreaterEqual(value["created"], 0)
        self.assertEqual(len(value["choices"]), 1)
        choice = value["choices"][0]
        self.assertIs(type(choice["index"]), int)
        self.assertEqual((choice["index"], choice["finish_reason"]), (0, "stop"))
        self.assertEqual(choice["message"], {"role": "assistant", "content": answer})

    def check_error(self, client, status, code, *args):
        with self.assertRaises(HTTPError) as caught:
            client.chat(*args)
        with caught.exception as response:
            self.assertEqual(response.code, status)
            data = client.decode(response)
            self.assertNotIn("choices", data)
            self.assertEqual(data["error"]["code"], code)
            self.assertTrue(data["error"]["message"])

    def test_discovered_labels_round_trip_with_distinct_session_bindings(self):
        catalog = self.client.fetch("models")
        self.assertEqual(catalog["object"], "list")
        rows = catalog["data"]
        self.assertEqual([row["id"] for row in rows], ["alpha", "zeta"])
        for row in rows:
            self.assertEqual((row["object"], row["owned_by"]), ("model", "local"))
            self.assertIs(type(row["created"]), int)
        self.assertEqual(self.transport.calls, [("GET", "/v1/models", b"")])
        self.assertEqual(self.events, [])
        for sid, row in (("two", rows[0]), ("three", rows[0]), ("one", rows[1])):
            rid = "check-" + sid
            result = self.client.chat(sid, rid, row["id"], [user("Привет 🌿")])
            self.check_reply(result, rid, row["id"], sid + ": Привет 🌿")
            method, path, raw = self.transport.calls[-1]
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(self.events[-3:], [
                ("reserve", rid, sha256(raw).hexdigest()), ("ready", rid),
                ("complete", sid, (("user", "Привет 🌿"),))])
        self.assertEqual((len(self.transport.calls), len(self.events)), (4, 9))

    def test_consumer_reuses_returned_message_in_followup(self):
        first = [user("Счёт: 1")]
        response = self.client.chat("one", "first", "zeta", first)
        self.check_reply(response, "first", "zeta", "one: Счёт: 1")
        text = 'Tiếp theo\n"2" 🌍'
        turns = [{"role": "system", "content": "Text only"}, *first,
                 response["choices"][0]["message"], user(text)]
        result = self.client.chat("one", "second", "zeta", turns, stream=False)
        self.check_reply(result, "second", "zeta", "one: " + text)
        self.assertEqual(self.events[-1], (
            "complete", "one", tuple((item["role"], item["content"]) for item in turns)))
        self.assertEqual((len(self.transport.calls), len(self.events)), (2, 6))

    def test_catalog_does_not_override_session_model(self):
        other = self.client.fetch("models")["data"][0]["id"]
        self.check_error(self.client, 404, "model", "one", "wrong", other, [user("Hi")])
        self.assertEqual(self.events, [])
        self.assertEqual(len(self.transport.calls), 2)

    def test_text_history_limit(self):
        pair = [user("Q"), {"role": "assistant", "content": "A"}]
        turns = [{"role": "system", "content": "Text"}] + pair * 63 + [user("Last")]
        self.assertEqual(len(turns), 128)
        result = self.client.chat("two", "limit", "alpha", turns)
        self.check_reply(result, "limit", "alpha", "two: Last")
        self.assertEqual(len(self.events[-1][-1]), 128)
        self.check_error(self.client, 400, "messages", "two", "over", "alpha",
                         pair * 64 + [user("Last")])
        self.assertEqual((len(self.transport.calls), len(self.events)), (2, 3))

    def test_empty_discovery_and_unavailable_completion(self):
        from bridge import create_bridge

        endpoint = MemoryOnly(create_bridge(token=DUMMY, backend=None).handle_http)
        client = TextClient(endpoint)
        self.assertEqual(client.fetch("models"), {"object": "list", "data": []})
        self.check_error(client, 503, "not_configured", "one", "none", "zeta", [user("Hi")])
        self.assertEqual(len(endpoint.calls), 2)
