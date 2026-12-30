"""Whole-chain offline contract. No listener, provider, browser or real operation.

The test-only relay below joins the three product ports. The synthetic authority
has its own fixed plan. Public text cannot enable a tool or supply a decision.
Reuse only Room/Authority/data fixtures, not assertions or product substitutes.
"""
from hashlib import sha256
import json
import unittest

from autopilot import tool_stream, tool_rounds
from bridge import Reply, create_bridge
from tests.test_handoff_bridge_tools import (
    Authority, CALL, CHAT, LABEL, MARK, PROMPT, Room, SESSION, TEXT, packet, wire,
)


class TypedSample:
    """One fragmented, private sample round in memory."""

    def __init__(self, complete=True):
        first = dict(CALL, index=0, function=dict(CALL["function"], arguments="{"))
        second = {"index": 0, "function": {"arguments": "}"}}
        parts = [wire({"id": "sample6", "object": "chat.completion.chunk",
                       "choices": [{"index": 0, "delta": {"tool_calls": [part]},
                                    "finish_reason": reason}]}).decode()
                 for part, reason in ((first, None), (second, "tool_calls"))]
        if complete:
            parts.append("[DONE]")
        self.items = tuple(tool_stream.StreamFrame(n, text, b"example") for n, text in enumerate(parts))
        self.frames = iter(self.items)

    def read(self):
        return next(self.frames, None)

    def verify(self, response_id, frame):
        return response_id == "sample6" and frame == self.items[frame.sequence]


class LocalRelay:
    """Preselected private turn -> personal text -> verified final -> public sink.

    Inbound public requests can retrieve only one pre-bound, inert sample.
    A private tool turn is prepared separately, never from an HTTP body.
    """

    sessions = (SESSION,)

    def __init__(self):
        self.room = Room()
        self.owner = Authority()
        self.flow = self.owner.tools()
        self.flow.encode_request(model=LABEL, user_text=PROMPT)
        self.app = create_bridge(token=MARK, backend=self)
        self.active = None
        self.fail_cleanup = False
        self.closed = 0
        self.trace = []

    def prepare(self, complete=True):
        block = self.flow.step_stream(TypedSample(complete), response_id="sample6")
        self.tail = json.loads(self.flow.encode_request(model=LABEL, user_text=PROMPT))
        return block

    def reserve(self, request, *, deadline_ms):
        if request.request_id != "query6" or self.active is not None:
            return False
        self.active = request
        return True

    def ready(self, request, *, deadline_ms):
        return (request is self.active and request.session is SESSION
                and self.flow.state == "READY" and len(self.flow.history) == 2)

    def complete(self, request, messages, *, deadline_ms, cancelled):
        if cancelled() or messages != (("user", PROMPT),):
            raise PermissionError
        status, _, data = self.room.app.handle_http(*packet())
        if status != 200 or cancelled():
            raise PermissionError
        final, = self.owner.feed(self.flow, data, 2, "chatcmpl-query6")
        return Reply(request, final["content"])

    def stream(self, request, messages, *, deadline_ms, cancelled):
        result = self.complete(request, messages, deadline_ms=deadline_ms, cancelled=cancelled)
        # Reframing an already verified local completion, not upstream token timing.
        try:
            self.trace.append("source-1")
            yield Reply(request, result.content[:1])
            self.trace.append("source-2")
            yield Reply(request, result.content[1:])
            return result
        finally:
            self.closed += 1
            if self.fail_cleanup:
                raise TimeoutError("fixture cleanup")


class Chain(unittest.TestCase):
    def setUp(self):
        self.local = LocalRelay()

    def setup_turn(self):
        local = self.local
        block = local.prepare()
        self.assertEqual(local.tail["messages"][1:], block)
        self.assertEqual(block[0]["tool_calls"], [CALL])
        self.assertEqual(block[1]["content"], "private-swatch")
        self.assertEqual(local.owner.calls, ["shade-1"])
        self.assertFalse(local.room.handoff)

    def stream(self, hook=None):
        local = self.local
        chunks = []

        def sink(status, headers, raw):
            chunks.append((status, headers, raw))
            if b'"content":' in raw:
                local.trace.append("sink")
            return hook(raw) if hook else True

        result = local.app.stream_http(*packet(stream=True), send=sink)
        self.assertTrue(chunks)
        self.assertTrue(all(entry[:2] == (None, None) for entry in chunks[1:]))
        self.assertEqual(chunks[0][0], 200)
        return result, b"".join(entry[-1] for entry in chunks)

    def check_one(self):
        local = self.local
        self.assertEqual(local.owner.calls, ["shade-1"])
        self.assertEqual(len(local.room.handoff), 1)
        self.assertEqual(local.room.handoff[0][1], (("user", PROMPT),))
        self.assertEqual(len(local.room.receipts), 1)
        receipt, = local.room.receipts
        self.assertEqual(receipt.request_id, "query6")
        self.assertEqual(receipt.input_digest, sha256(packet()[-1]).hexdigest())
        self.assertEqual(receipt.body_digest, sha256(local.room.text.encode()).hexdigest())

    def check_fence(self):
        for rid, kind in (("query6", "replay"), ("next", "reconcile")):
            code, _, data = self.local.app.handle_http(*packet(rid))
            self.assertEqual((code, json.loads(data)["error"]["code"]), (409, kind))
        self.check_one()

    def test_private_stream_personal_receipt_public_json(self):
        self.setup_turn()
        status, _, data = self.local.app.handle_http(*packet())
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(body["id"], "chatcmpl-query6")
        self.assertEqual(body["choices"][0]["message"], {"role": "assistant", "content": TEXT})
        self.assertEqual(self.local.flow.state, "FINISHED")
        self.assertNotIn(b"private-swatch", data)
        self.assertNotIn(b"tool_calls", data)
        self.assertEqual(self.local.app.handle_http(*packet())[0], 409)
        self.check_one()

    def test_incomplete_private_round_stops_before_intent(self):
        with self.assertRaises(tool_stream.StreamError):
            self.local.prepare(complete=False)
        self.assertFalse(self.local.owner.calls)
        self.assertFalse(self.local.room.handoff)
        self.assertEqual(self.local.flow.state, "CANCELLED")

    def test_missing_receipt_not_reoffered(self):
        self.local.owner.attest = False
        with self.assertRaises(tool_rounds.RoundRefused):
            self.local.prepare()
        self.assertEqual(self.local.flow.state, "NEEDS_INPUT")
        self.assertIsNotNone(self.local.flow.pending)
        self.assertEqual(self.local.owner.calls, ["shade-1"])
        self.assertFalse(self.local.room.handoff)
        self.assertFalse(self.local.flow.history)

    def test_binding_changes_after_commit_no_public_success(self):
        self.setup_turn()
        self.local.room.change_after_commit = True
        status, _, data = self.local.app.handle_http(*packet(stream=True))
        self.assertEqual(status, 403)
        self.assertNotIn(b"data:", data)
        self.assertEqual(len(self.local.flow.history), 2)
        self.assertFalse(self.local.owner.proofs)
        self.check_fence()

    def test_shared_utf8_limit_preserves_exact_bytes(self):
        self.local.room.text = "🌿" * 16384
        self.setup_turn()
        status, _, data = self.local.app.handle_http(*packet())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["choices"][0]["message"]["content"], self.local.room.text)
        self.check_one()

    def test_larger_valid_bridge_text_not_truncated_to_tool_limit(self):
        self.local.room.text = "🌿" * 16384 + "x"
        self.setup_turn()
        status, _, data = self.local.app.handle_http(*packet())
        self.assertEqual(status, 502)
        self.assertEqual(self.local.flow.state, "NEEDS_INPUT")
        self.assertNotIn(b'"choices"', data)
        self.check_fence()

    def test_progressive_sink_sees_only_exact_final_text(self):
        self.setup_turn()
        status, raw = self.stream()
        self.assertEqual(status, 200)
        self.assertEqual(self.local.trace, ["source-1", "sink", "source-2", "sink"])
        self.assertEqual(self.local.closed, 1)
        self.assertNotIn(b"private-swatch", raw)
        self.assertNotIn(b"tool_calls", raw)
        fields = [line[6:] for line in raw.splitlines() if line.startswith(b"data: ")]
        self.assertEqual(fields[-1], b"[DONE]")
        rows = [json.loads(x) for x in fields[:-1]]
        self.assertEqual({row["id"] for row in rows}, {"chatcmpl-query6"})
        parts = [row["choices"][0] for row in rows]
        self.assertEqual([x["finish_reason"] for x in parts], [None, None, None, "stop"])
        self.assertEqual("".join(x["delta"].get("content", "") for x in parts), TEXT)
        self.check_one()

    def test_disconnect_and_close_fault_precedence_in_chain(self):
        self.setup_turn()
        self.local.fail_cleanup = True
        status, raw = self.stream(lambda raw: b'"content":' not in raw)
        self.assertEqual(status, 499)
        self.assertEqual(self.local.closed, 1)
        self.assertNotIn(b"data: [DONE]", raw)
        self.assertEqual(self.local.flow.state, "FINISHED")  # not client delivery
        self.check_fence()

    def test_cancel_at_first_content_no_second_write_or_replay(self):
        self.setup_turn()
        response = []

        def stop(raw):
            if b'"content":' in raw:
                pairs = tuple(pair for pair in packet()[2] if pair[0] != "Content-Length")
                response.append(self.local.app.handle_http(
                    "POST", CHAT + "/query6/cancel", pairs, b"")[0])
            return True

        status, raw = self.stream(stop)
        self.assertEqual((status, response), (499, [202]))
        self.assertEqual(self.local.trace, ["source-1", "sink"])
        self.assertEqual(self.local.closed, 1)
        self.assertNotIn(b"data: [DONE]", raw)
        self.check_fence()

    def test_ambiguous_last_ack_not_confirmed(self):
        self.setup_turn()
        status, raw = self.stream(lambda raw: b"data: [DONE]" not in raw)
        self.assertEqual(status, 499)
        self.assertEqual(raw.count(b"data: [DONE]"), 1)  # attempted, not acknowledged
        self.assertEqual(self.local.closed, 1)
        self.check_fence()


if __name__ == "__main__":
    unittest.main()
