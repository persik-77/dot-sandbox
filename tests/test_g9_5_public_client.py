"""Independent text client for a controlled public Bridge fixture.

No listener, SDK, deployment settings or provider. For a separately approved
host, inject a synchronous, already-bound fixture transport into probe(). It
must supply Host/auth locally, make one request without retries or redirects,
and yield (status, response_headers, iterable_of_body_bytes) in a context
manager. Each call needs a fresh test ID. This suite uses only handle_http
in memory. A pass is NOT evidence of a live service or token streaming.
"""
import json
import unittest
from contextlib import contextmanager


PROMPT = "Проверка ⑤"
ANSWER = "Обычный ответ 🌱\n\ndata: [DONE]\n\u2028конец"
MAX_WIRE = 2 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def events(parts):
    """Split bytes before decoding: transport boundaries needn't be UTF-8 boundaries."""
    pending = bytearray()
    data = []
    for part in parts:
        pending.extend(part)
        while (cut := pending.find(b"\n")) != -1:
            line = bytes(pending[:cut]).removesuffix(b"\r")
            del pending[:cut + 1]
            if not line:
                if data:
                    yield b"\n".join(data).decode("utf-8")
                    data.clear()
            elif not line.startswith(b":"):
                require(line.startswith(b"data:"), "unexpected SSE field")
                data.append(line[5:].removeprefix(b" "))
    require(not pending and not data, "unterminated SSE frame")


def choice(row, kind, expected_id, model):
    require(isinstance(row, dict) and "error" not in row and row.get("object") == kind,
            "wrong response type")
    require(row.get("id") == expected_id and row.get("model") == model, "wrong binding")
    require(type(row.get("created")) is int and row["created"] >= 0, "missing timestamp")
    items = row.get("choices")
    require(isinstance(items, list) and len(items) == 1, "expected one choice")
    item = items[0]
    require(isinstance(item, dict) and type(item.get("index")) is int
            and item["index"] == 0 and "finish_reason" in item, "invalid choice")
    return item


def stream_text(parts, expected_id, model):
    state = "role"
    created = None
    content = []
    for event in events(parts):
        if event == "[DONE]":
            require(state == "done", "unexpected DONE")
            state = "end"
            continue
        require(state in ("role", "content"), "data after stop")
        row = json.loads(event)
        item = choice(row, "chat.completion.chunk", expected_id, model)
        if created is None:
            created = row["created"]
        require(created == row["created"], "timestamp changed")
        delta = item.get("delta")
        reason = item["finish_reason"]
        if state == "role":
            require(delta == {"role": "assistant"} and reason is None, "expected role first")
            state = "content"
        elif reason == "stop":
            require(delta == {} and content, "expected content before stop")
            state = "done"
        else:
            require(reason is None and isinstance(delta, dict) and set(delta) == {"content"}
                    and isinstance(delta["content"], str), "expected text delta")
            content.append(delta["content"])
    require(state == "end", "incomplete SSE")
    return "".join(content)


def probe(exchange, *, session, model, request_id, stream, expected=ANSWER):
    """One bounded fixture operation. Do not retry even on a partial response."""
    media = "text/event-stream" if stream else "application/json"
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": PROMPT}],
                       "stream": stream}, ensure_ascii=False).encode("utf-8")
    headers = (("Content-Type", "application/json"), ("Accept", media),
               ("Content-Length", str(len(body))), ("X-Session-ID", session),
               ("X-Request-ID", request_id))
    identifier = "chatcmpl-" + request_id
    with exchange("POST", "/v1/chat/completions", headers, body) as (status, fields, parts):
        require(status == 200, "non-success status")
        fields = {k.lower(): v for k, v in fields.items()}
        require(fields.get("content-type", "").split(";")[0].strip().lower() == media,
                "unexpected media type")
        size = 0

        def bounded():
            nonlocal size
            for block in parts:
                require(isinstance(block, bytes), "expected bytes")
                size += len(block)
                require(size <= MAX_WIRE, "oversize response")
                yield block

        if stream:
            text = stream_text(bounded(), identifier, model)
        else:
            row = json.loads(b"".join(bounded()).decode("utf-8"))
            item = choice(row, "chat.completion", identifier, model)
            message = item.get("message")
            require(item["finish_reason"] == "stop" and isinstance(message, dict)
                    and message.get("role") == "assistant" and not message.get("tool_calls"),
                    "expected ordinary assistant reply")
            text = message.get("content")
        require(fields.get("content-length") == str(size), "bad response length")
        require(text == expected, "wrong fixture text")


class ClientChecks(unittest.TestCase):
    def setUp(self):
        # Only the fixture knows the public package. No private helpers or peer tests.
        from bridge import Reply, Session, create_bridge

        calls = self.calls = []

        class FakeBackend:
            sessions = (Session("fixture", "profile", "chat", "window", "plugin",
                                "https://local.invalid", "https://local.invalid/test", "label"),)

            def reserve(self, request, *, deadline_ms):
                return True

            def ready(self, request, *, deadline_ms):
                return True

            def complete(self, request, messages, *, deadline_ms, cancelled):
                calls.append((request.request_id, messages))
                return Reply(request, ANSWER)

        dummy = "a" * 64  # public test placeholder only, never a deployment credential
        app = create_bridge(token=dummy, backend=FakeBackend())

        @contextmanager
        def exchange(method, path, headers, body):
            pairs = (("Host", "127.0.0.1"), ("Authorization", "Bearer " + dummy)) + headers
            status, fields, raw = app.handle_http(method, path, pairs, body)
            yield status, fields, (raw[i:i + 7] for i in range(0, len(raw), 7))

        self.exchange = exchange

    def test_public_json_and_buffered_sse(self):
        for rid, stream in (("plain-5", False), ("stream-5", True)):
            probe(self.exchange, session="fixture", model="label", request_id=rid, stream=stream)
        self.assertEqual(self.calls, [(rid, (("user", PROMPT),)) for rid in ("plain-5", "stream-5")])

    def test_plain_rejects_mismatched_metadata_or_incomplete_reply(self):
        message = {"role": "assistant", "content": ANSWER}
        row = dict(id="chatcmpl-p", model="label", created=1, object="chat.completion",
                   choices=[dict(index=0, finish_reason="stop", message=message)])
        for bad in ({"id": "chatcmpl-other"}, {"model": "other"},
                    {"choices": [dict(index=0, finish_reason="length", message=message)]}):
            @contextmanager
            def invalid(*args):
                raw = json.dumps(row | bad).encode()
                yield 200, {"Content-Type": "application/json", "Content-Length": str(len(raw))}, [raw]

            with self.subTest(field=next(iter(bad))), self.assertRaises(ValueError):
                probe(invalid, session="fixture", model="label", request_id="p", stream=False)

    def test_fragmented_utf8_and_crlf(self):
        for_role, text, stop, done = self.frames()
        raw = b": comment\r\n\r\n" + for_role + text + stop + done
        self.assertEqual(stream_text((raw[i:i + 1] for i in range(len(raw))),
                                     "chatcmpl-x", "label"), ANSWER)

    @staticmethod
    def frames():
        def frame(delta, reason=None):
            row = dict(id="chatcmpl-x", model="label", created=1, object="chat.completion.chunk",
                       choices=[dict(index=0, finish_reason=reason, delta=delta)])
            return b"data: " + json.dumps(row, ensure_ascii=False).encode() + b"\r\n\r\n"

        return (frame({"role": "assistant"}), frame({"content": ANSWER}),
                frame({}, "stop"), b"data: [DONE]\r\n\r\n")

    def test_incomplete_reordered_or_mixed_stream_fails(self):
        role, text, stop, done = self.frames()
        for case, frames in {
            "content first": [text, role, stop, done],
            "wrong request": [role, text.replace(b"chatcmpl-x", b"chatcmpl-y"), stop, done],
            "missing stop": [role, text, done],
            "missing DONE": [role, text, stop],
            "partial DONE": [role, text, stop, done[:-2]],
            "duplicate DONE": [role, text, stop, done, done],
            "trailing data": [role, text, stop, done, text],
        }.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                stream_text(frames, "chatcmpl-x", "label")

    def test_failure_is_not_retried_or_mistaken_for_stream(self):
        attempts = []

        @contextmanager
        def error(*args):
            attempts.append(1)
            yield 503, {"Content-Type": "application/json"}, [b'{"error":{}}']

        with self.assertRaisesRegex(ValueError, "non-success"):
            probe(error, session="fixture", model="label", request_id="error-5", stream=True)
        self.assertEqual(attempts, [1])


if __name__ == "__main__":
    unittest.main()
