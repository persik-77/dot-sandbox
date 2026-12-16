"""Offline HTTP/1.1 client tests. BytesIO replaces the socket, not the handler."""

from dataclasses import replace
from hashlib import sha256
import http.client
from io import BytesIO
import json
import unittest

from bridge import Reply, Session, create_bridge


FIXTURE = "b" * 64  # public test string only
AUTH = {"Authorization": "Bearer " + FIXTURE}
CATALOG = "/v1/models"
CHAT = "/v1/chat/completions"
FIRST = Session("one", "profile", "chat", "window", "plugin", "https://local.invalid",
                "https://local.invalid/c/1", "fixture")
SECOND = replace(FIRST, session_id="two", chat_key="chat2", address=FIRST.origin + "/c/2")
TEXT = "проверка\n\ndata: [DONE]\n\u2028✓"
TURNS = [{"role": "user", "content": "вопрос"}, {"role": "assistant", "content": "ответ"},
         {"role": "user", "content": "продолжение"}]


def transcript(stream=False, **extra):
    return json.dumps({"model": FIRST.model, "messages": TURNS, "stream": stream, **extra},
                      ensure_ascii=False).encode("utf-8")


class InMemory:
    """Single request/response. HTTPConnection and HTTPResponse own client framing."""

    def __init__(self, handler):
        self.handler = handler
        self.request = BytesIO()
        self.headers = None

    def sendall(self, data):
        self.request.write(data)

    def makefile(self, mode):
        if mode != "rb":
            raise AssertionError("only a response reader is expected")
        self.request.seek(0)
        verb, target, version = self.request.readline().decode("ascii").strip().split(" ")
        if version != "HTTP/1.1":
            raise AssertionError("unexpected client version")
        self.headers = tuple(http.client.parse_headers(self.request).raw_items())
        status, fields, body = self.handler(verb, target, self.headers, self.request.read())
        lines = [f"HTTP/1.1 {status} Response", *(f"{k}: {v}" for k, v in fields.items())]
        return BytesIO(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)

    def close(self):
        self.request.close()


class OfflineClient(http.client.HTTPConnection):
    def __init__(self, handler):
        super().__init__("127.0.0.1", port=8080)
        self.sock = InMemory(handler)

    def connect(self):
        raise AssertionError("networking is forbidden")


def round_trip(handler, method, path, headers, body=None):
    client = OfflineClient(handler)
    try:
        client.request(method, path, body=body, headers=headers)
        with client.getresponse() as response:
            payload = response.read()
            if response.getheader("Content-Length") != str(len(payload)):
                raise AssertionError("bad response framing")
            if response.getheader("Cache-Control") != "no-store":
                raise AssertionError("response must not be cached")
            return response.status, response.getheader("Content-Type"), payload
    finally:
        client.close()


class Record:
    sessions = (FIRST, SECOND)

    def __init__(self):
        self.calls = []
        self.seen = set()
        self.fault = None
        self.on_offer = None

    def reserve(self, request, *, deadline_ms):
        if request.request_id in self.seen:
            return False
        self.seen.add(request.request_id)
        return True

    def ready(self, request, *, deadline_ms):
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.calls.append((request, messages))
        if self.on_offer:
            self.on_offer()
        if self.fault:
            raise self.fault
        return Reply(request, TEXT)


def fields(rid="first", sid="one"):
    return AUTH | {"X-Session-ID": sid, "X-Request-ID": rid, "Content-Type": "application/json"}


class HTTPContract(unittest.TestCase):
    def setUp(self):
        self.backend = Record()
        self.app = create_bridge(token=FIXTURE, backend=self.backend)

    def post(self, rid="first", sid="one", extra=None, body=None):
        return round_trip(self.app.handle_http, "POST", CHAT, fields(rid, sid) | (extra or {}),
                          transcript() if body is None else body)

    def problem(self, response, status, code):
        got, mime, body = response
        self.assertEqual((got, mime), (status, "application/json"))
        self.assertEqual(json.loads(body)["error"]["code"], code)
        self.assertNotIn(b"[DONE]", body)
        self.assertNotIn(FIXTURE.encode(), body)
        self.assertNotIn(b"private", body)

    def test_default_http_headers_work_without_changing_raw_contract(self):
        # HTTPConnection sets Host, Content-Length and Accept-Encoding: identity.
        status, mime, body = round_trip(self.app.handle_http, "GET", CATALOG, AUTH)
        self.assertEqual((status, mime), (200, "application/json"))
        self.assertEqual([x["id"] for x in json.loads(body)["data"]], [FIRST.model])
        self.assertFalse(self.backend.seen)
        status, mime, body = self.post()
        self.assertEqual((status, mime), (200, "application/json"))
        data = json.loads(body)
        self.assertEqual((data["object"], data["id"]), ("chat.completion", "chatcmpl-first"))
        self.assertEqual(data["choices"], [{"index": 0, "finish_reason": "stop",
                                           "message": {"role": "assistant", "content": TEXT}}])
        req, messages = self.backend.calls[0]
        self.assertIs(req.session, FIRST)
        self.assertEqual(req.input_digest, sha256(transcript()).hexdigest())
        self.assertEqual(messages, tuple((m["role"], m["content"]) for m in TURNS))
        strict = self.app.handle("POST", CHAT, fields("raw") | {"Accept-Encoding": "identity"},
                                 transcript())
        self.assertEqual(strict[0], 400)
        self.assertEqual(json.loads(strict[2])["error"]["code"], "headers")

    def test_client_metadata_and_sse_consumer(self):
        metadata = {"Accept-Encoding": "gzip, deflate, br, zstd", "Accept": "text/event-stream",
                    "User-Agent": "fixture/1.0", "Connection": "keep-alive",
                    "X-Stainless-Lang": "python", "X-Stainless-Package-Version": "fixture",
                    "X-Stainless-OS": "Other", "X-Stainless-Arch": "Other",
                    "X-Stainless-Runtime": "Python", "X-Stainless-Runtime-Version": "fixture",
                    "X-Stainless-Async": "false", "X-Stainless-Retry-Count": "0",
                    "X-Stainless-Read-Timeout": "30"}
        status, mime, raw = self.post(extra=metadata, body=transcript(True))
        self.assertEqual((status, mime), (200, "text/event-stream"))
        packets = raw.split(b"\n\n")
        self.assertEqual(packets[-2:], [b"data: [DONE]", b""])
        self.assertEqual(len(packets), 5)
        chunks = [json.loads(p.removeprefix(b"data: ")) for p in packets[:-2]]
        self.assertEqual({(p["id"], p["model"], p["object"]) for p in chunks},
                         {("chatcmpl-first", "fixture", "chat.completion.chunk")})
        self.assertEqual(len({p["created"] for p in chunks}), 1)
        choices = [p["choices"][0] for p in chunks]
        self.assertEqual([c["finish_reason"] for c in choices], [None, None, "stop"])
        self.assertEqual([c["delta"] for c in choices],
                         [{"role": "assistant"}, {"content": TEXT}, {}])

    def test_consent_identity_and_non_replay(self):
        self.problem(round_trip(self.app.handle_http, "GET", CATALOG, {}), 401, "unauthorized")
        self.problem(self.post(extra={"Host": "localhost"}), 403, "host")
        self.problem(self.post(extra={"X-Session-ID": ""}), 400, "identity")
        self.problem(self.post(extra={"X-Request-ID": ""}), 400, "identity")
        self.problem(self.post(extra={"X-Stainless-Retry-Count": "1"}), 409, "retry")
        self.assertFalse(self.backend.seen)
        self.assertEqual(self.post()[0], 200)
        self.problem(self.post(sid="two"), 409, "replay")
        self.problem(self.post(body=transcript(True)), 409, "replay")
        self.app = create_bridge(token=FIXTURE, backend=self.backend)
        self.problem(self.post(), 409, "reservation")
        self.assertEqual(self.post("next", "two")[0], 200)
        self.assertEqual([r.session for r, _ in self.backend.calls], [FIRST, SECOND])

    def test_closed_headers_and_uncompressed_json_only(self):
        for name, value in (("X-Stainless-Profile", "other"), ("Cookie", "private"),
                            ("Forwarded", "for=127.0.0.1"), ("Origin", "https://local.invalid"),
                            ("Content-Encoding", "gzip"), ("Transfer-Encoding", "chunked")):
            with self.subTest(name=name):
                self.problem(self.post(extra={name: value}), 400, "headers")
        for value in ("identity;q=0", "gzip, *;q=0", "weird", "br,,zstd", ""):
            with self.subTest(value=value):
                self.problem(self.post(extra={"Accept-Encoding": value}), 400, "encoding")
        self.problem(self.post(extra={"Content-Type": "text/plain"}), 415, "media_type")
        self.problem(self.post(body=transcript(tools=[])), 400, "messages")
        self.problem(self.post(body=b"x" * (256 * 1024 + 1)), 413, "body_size")
        self.assertFalse(self.backend.seen)

    def test_no_flattening_or_budget_bypass(self):
        body = transcript()
        pairs = tuple(fields().items()) + (("Host", "127.0.0.1"), ("Content-Length", str(len(body))))

        def check(headers, status, error):
            result = self.app.handle_http("POST", CHAT, headers, body)
            self.problem((result[0], result[1]["Content-Type"], result[2]), status, error)

        check(dict(pairs), 401, "unauthorized")
        check(pairs + (("broken",),), 401, "unauthorized")
        check(pairs[:-2] + pairs[-1:], 400, "host")
        check(pairs[:-1], 400, "length")
        for extra in ((("hOST", "127.0.0.1"),), (("Authorization", AUTH["Authorization"]),),
                      (("Content-Length", "0"),), (("X-Stainless-Lang", "x" * 8192),),
                      (("X-Stainless-OS", "a\r\nb"),),
                      (("ACCEPT-ENCODING", "gzip"), ("Accept-Encoding", "identity")),
                      tuple(("X-" + str(i), "x") for i in range(27))):
            with self.subTest(extra_count=len(extra)):
                check(pairs + extra, 401, "unauthorized")
        self.assertFalse(self.backend.seen)

    def test_timeout_and_cancel_never_leak_success(self):
        self.backend.fault = TimeoutError("private")
        self.problem(self.post(body=transcript(True)), 504, "timeout")
        self.problem(self.post("other"), 409, "reconcile")
        self.backend.fault = None
        cancels = []
        self.backend.on_offer = lambda: cancels.append(round_trip(
            self.app.handle_http, "POST", CHAT + "/next/cancel", AUTH | {"X-Session-ID": "two"}))
        self.problem(self.post("next", "two", body=transcript(True)), 499, "cancelled")
        self.assertEqual(cancels[0][0], 202)
        self.assertEqual(json.loads(cancels[0][2])["status"], "cancelling")
        self.problem(self.post("follow", "two"), 409, "reconcile")
        self.assertEqual(len(self.backend.calls), 2)
