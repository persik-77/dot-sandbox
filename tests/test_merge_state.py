"""In-memory SSE cleanup/consumer outcomes. No listener or provider."""
import json
import unittest

from bridge import Reply, Session, create_bridge


PATH = "/v1/chat/completions"
MARKER = "b" * 64  # inert offline protocol fixture, no real authority


def request(rid):
    body = json.dumps({"model": "fixture", "stream": True,
                       "messages": [{"role": "user", "content": "Example"}]}).encode()
    pairs = (("Host", "127.0.0.1"), ("Authorization", "Bearer " + MARKER),
             ("X-Session-ID", "sample"), ("X-Request-ID", rid),
             ("Content-Length", str(len(body))), ("Content-Type", "application/json"))
    return "POST", PATH, pairs, body


class Producer:
    sessions = (Session("sample", "profile", "chat", "window", "plugin",
                        "https://example.test", "https://example.test/chat", "fixture"),)

    def __init__(self, cleanup):
        self.cleanup = cleanup
        self.reserved = self.closed = self.buffered = self.advanced = 0

    def reserve(self, req, *, deadline_ms):
        self.reserved += 1
        return True

    def ready(self, req, *, deadline_ms):
        return True

    def complete(self, req, messages, *, deadline_ms, cancelled):
        self.buffered += 1
        return Reply(req, "sample")

    def stream(self, req, messages, *, deadline_ms, cancelled):
        try:
            yield Reply(req, "sample")
            self.advanced += 1
            return Reply(req, "sample")
        finally:
            self.closed += 1
            if self.cleanup is not None:
                raise self.cleanup("local cleanup fixture")


class StreamOutcome(unittest.TestCase):
    def exchange(self, cleanup, disconnect_at=None, raises=False):
        producer = Producer(cleanup)
        app = create_bridge(token=MARKER, backend=producer)
        writes = []

        def sink(status, headers, raw):
            writes.append((status, raw))
            if len(writes) == disconnect_at:
                if raises:
                    raise OSError("consumer fixture")
                return False
            return True

        status = app.stream_http(*request("original"), send=sink)
        self.assertEqual((producer.closed, producer.buffered), (1, 0))
        self.assertEqual(writes[0][0], 200)
        self.assertTrue(all(entry[0] is None for entry in writes[1:]))
        self.assertEqual(producer.advanced, int(disconnect_at is None))
        raw = b"".join(row[1] for row in writes)
        if cleanup or disconnect_at:
            self.assertEqual(len(writes), disconnect_at or 2)
            self.assertNotIn(b"[DONE]", raw)
            self.assertNotIn(b'"finish_reason":"stop"', raw)
            self.assertNotIn(b"local cleanup", raw)
            self.assertNotIn(b"consumer fixture", raw)
            for rid, code in (("original", "replay"), ("different", "reconcile")):
                http, _, data = app.handle_http(*request(rid))
                self.assertEqual((http, json.loads(data)["error"]["code"]), (409, code))
            self.assertEqual(producer.reserved, 1)
        else:
            self.assertEqual(raw.count(b"data: [DONE]\n\n"), 1)
        return status

    def test_role_write_false_precedes_cleanup_error(self):
        self.assertEqual(self.exchange(RuntimeError, 1), 499)

    def test_content_write_exception_precedes_cleanup_timeout(self):
        self.assertEqual(self.exchange(TimeoutError, 2, raises=True), 499)

    def test_content_write_false_precedes_cleanup_refusal(self):
        self.assertEqual(self.exchange(PermissionError, 2), 499)

    def test_disconnect_alone(self):
        self.assertEqual(self.exchange(None, 2), 499)

    def test_producer_fault_alone_is_not_a_disconnect(self):
        for fault, code in ((RuntimeError, 502), (TimeoutError, 504), (PermissionError, 403)):
            with self.subTest(fault=fault):
                self.assertEqual(self.exchange(fault), code)

    def test_normal_completion(self):
        self.assertEqual(self.exchange(None), 200)


if __name__ == "__main__":
    unittest.main()
