"""Offline Y9 boundary tests: real codecs and gates, synthetic ports, no network."""

from dataclasses import replace
import hashlib
import json
import time
import unittest

from autopilot import browser_calibration, tool_schemas, tool_rounds, permission_gate
from autopilot.hermes_tools import HermesTools
from autopilot.personal_bridge import Acceptance, create_personal_bridge
from bridge import Reply, Session, create_bridge


LABEL = "fixture-local"
SESSION = Session("y6", "p6", "chat6", "w6", "plugin6", "https://demo.invalid",
                  "https://demo.invalid/room6", LABEL)
TARGET = browser_calibration.BrowserTarget(SESSION.profile_id, SESSION.origin, SESSION.window_id,
                             SESSION.chat_key, SESSION.plugin_id, SESSION.address,
                             "browser6", "tab6")
CHAT = "/v1/chat/completions"
MARK = "1" * 64  # public, inert test value; no authority
PROMPT = "Результат?"
TEXT = "Фиолетовый 🌿\n\ndata: [DONE]\n"
CALL = {"id": "shade-1", "type": "function",
        "function": {"name": "shade_sample", "arguments": "{}"}}
MENU = [{"type": "function", "function": {
    "name": "shade_sample", "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [],
                   "additionalProperties": False}}}]


def wire(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def packet(rid="query6", *, stream=False, sid="y6", **extra):
    raw = wire({"model": LABEL, "messages": [{"role": "user", "content": PROMPT}],
                "stream": stream, **extra})
    fields = (("Host", "127.0.0.1"), ("Authorization", "Bearer " + MARK),
              ("X-Session-Id", sid), ("X-Request-Id", rid),
              ("Content-Type", "application/json"), ("Content-Length", str(len(raw))))
    return "POST", CHAT, fields, raw


class Room:
    """No browser. A read-only observation and one local correlation receipt."""

    def __init__(self):
        self.target = TARGET
        self.consent = True
        self.handoff = []
        self.receipts = []
        self.change_after_commit = False
        self.reply_chat = SESSION.chat_key
        self.text = TEXT
        self.app = create_personal_bridge(
            token=MARK, session=SESSION, target=TARGET, coordinator=self, observer=self,
            claim_observation=browser_calibration.CalibrationClaims(),
            verify_observation=lambda data, sig: (
                sig == b"view" and data == browser_calibration.observation_payload(self.observed)),
            verify_response=lambda data, sig: sig == b"reply" and data == self.expected)

    def reserve(self, request, *, deadline_ms):
        self.reserved = request
        return not self.handoff

    def guard(self, request, target, *, deadline_ms):
        return self.consent and target == self.target and request is self.reserved

    def observe(self, *, request_id, input_digest, deadline_ms):
        self.observed = browser_calibration.BrowserObservation(
            self.target, request_id, input_digest, time.monotonic_ns() // 1_000_000,
            True, True, True, True, 1, True, False, b"view")
        return self.observed

    def offer_once(self, request, target, messages, *, deadline_ms, cancelled):
        if cancelled() or self.handoff or request.session is not SESSION or target != TARGET:
            raise PermissionError
        self.handoff.append((request, messages))
        return Acceptance(request, "task6", "stage6", "attempt6", "sent6")

    def read_reply(self, accepted, *, deadline_ms, cancelled):
        body = self.text.encode()
        envelope = dict(task_id="task6", stage_id="stage6", attempt_id="attempt6",
                        request_id=accepted.request.request_id,
                        input_digest=accepted.request.input_digest,
                        profile_id=SESSION.profile_id, chat_key=self.reply_chat,
                        window_id=SESSION.window_id, plugin_id=SESSION.plugin_id,
                        session_id=SESSION.session_id, address=SESSION.address,
                        reply_to="sent6", message_id="answer6", role="assistant",
                        final=True, status="SUCCEEDED", body_digest=hashlib.sha256(body).hexdigest())
        self.expected = b"autopilot.a041.response.v1\0" + wire(envelope)
        return {**envelope, "signature": b"reply"}, body

    def commit_receipt(self, accepted, receipt, *, deadline_ms, cancelled):
        if cancelled() or self.receipts:
            return False
        self.receipts.append(receipt)
        if self.change_after_commit:
            self.target = replace(TARGET, chat_key="elsewhere")
        return True


class Authority:
    """One typed, preprogrammed sample. Journal and trust checks are in memory."""

    def __init__(self):
        self.approve = self.attest = True
        self.calls = []
        self.proofs = []
        self.ids = set()
        self.has_round = False

    def tools(self, *, enabled=True, rid="query6"):
        return HermesTools(session_id="y6", request_id=rid, draft_id="draft6",
                            enabled=enabled, host=self, catalog=wire(MENU), verifier=self,
                            catalog_draft_id="draft6", signature=b"menu", timeout_ms=1000)

    def verify(self, *, draft_id, payload, signature, timeout_ms):
        return (draft_id, payload, signature, timeout_ms) == ("draft6", wire(MENU), b"menu", 1000)

    def verify_completion(self, *, session_id, request_id, draft_id, round_number,
                          response_id, payload, proof):
        seen = (session_id, request_id, draft_id, round_number, response_id, payload, proof)
        self.proofs.append(seen)
        return seen == self.bound

    def feed(self, flow, raw, number, rid):
        self.bound = ("y6", "query6", "draft6", number, rid, raw, b"typed")
        return flow.step_completion(raw, response_id=rid, proof=b"typed", verifier=self)

    def start_sample(self, flow):
        raw = wire({"id": "sample6", "object": "chat.completion", "created": 1234,
                    "model": LABEL, "choices": [{"index": 0, "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": None, "tool_calls": [CALL]}}]})
        return self.feed(flow, raw, 1, "sample6")

    def authorize_round(self, draft, batch):
        return ((draft, batch.session_id, batch.request_id, batch.number) ==
                ("draft6", "y6", "query6", 1) and [c.wire() for c in batch.calls] == [CALL])

    def reserve_round(self, draft, batch):
        if self.has_round:
            return False
        self.has_round = True
        return True

    def reserve_once(self, req):
        key = (req.session_id, req.call_id)
        if key in self.ids:
            return False
        self.ids.add(key)
        return True

    def review(self, req):
        return permission_gate.Decision(req.digest, True, self.approve, b"consent")

    def verify_signature(self, req, decision):
        return decision == permission_gate.Decision(req.digest, True, True, b"consent")

    def dispatch_once(self, req, decision):
        if not self.approve or self.calls or (req.session_id, req.draft_id) != ("y6", "draft6"):
            raise PermissionError
        self.calls.append(req.call_id)
        return permission_gate.Receipt(req.digest, "OK", "private-swatch")

    def attest_round(self, draft, batch, messages):
        self.expected = {**batch.binding(), "messages": [row.copy() for row in messages],
                         "signature": "sample-ack"}
        return "sample-ack"

    def verify_round(self, draft, batch, receipt):
        return self.attest and self.expected == receipt


class Chunks:
    """Test adapter, NOT product wiring or provider streaming."""

    sessions = (SESSION,)

    def __init__(self):
        self.source = Authority()
        self.events = []
        self.app = create_bridge(token=MARK, backend=self)

    def reserve(self, request, *, deadline_ms):
        self.active = request
        return True

    def ready(self, request, *, deadline_ms):
        return request is self.active and request.session == SESSION

    def complete(self, request, messages, *, deadline_ms, cancelled):
        self.events.append("buffered")
        raise AssertionError("progressive call fell back to the buffered backend")

    def stream(self, request, messages, *, deadline_ms, cancelled):
        self.flow = self.source.tools()
        try:
            self.source.start_sample(self.flow)
        except ValueError as exc:
            raise PermissionError from exc
        self.events.append("verified-tool")
        yield Reply(request, "Фиолетовый ")
        self.events.append("resumed")
        if cancelled():
            self.flow.cancel()
            raise PermissionError
        yield Reply(request, TEXT[len("Фиолетовый "):])
        final, = self.flow.step({"role": "assistant", "content": TEXT})
        self.events.append("final")
        return Reply(request, final["content"])


class JoinedContract(unittest.TestCase):
    def test_exact_chat_receipt_binds_body_not_just_model_label(self):
        room = Room()
        req = packet()
        code, _, raw = room.app.handle_http(*req)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["model"], LABEL)
        self.assertEqual(room.handoff[0][1], (("user", PROMPT),))
        receipt, = room.receipts
        self.assertEqual(receipt.input_digest, hashlib.sha256(req[-1]).hexdigest())
        self.assertEqual(receipt.body_digest, hashlib.sha256(TEXT.encode()).hexdigest())
        self.assertEqual(room.app.handle_http(*req)[0], 409)
        self.assertEqual(len(room.receipts), 1)

    def test_wrong_chat_receipt_never_crosses_boundary(self):
        room = Room()
        room.reply_chat = "another-chat"
        status, _, raw = room.app.handle_http(*packet(stream=True))
        self.assertEqual(status, 502)
        self.assertFalse(room.receipts)
        self.assertNotIn(b"data:", raw)
        self.assertEqual(room.app.handle_http(*packet("later"))[0], 409)
        self.assertEqual(len(room.handoff), 1)

    def test_no_result_if_chat_changes_during_commit(self):
        room = Room()
        room.change_after_commit = True
        status, _, raw = room.app.handle_http(*packet(stream=True))
        self.assertEqual(len(room.receipts), 1)  # do not claim a rollback
        self.assertEqual(status, 403)
        self.assertNotIn(b"data:", raw)
        self.assertEqual(room.app.handle_http(*packet("later"))[0], 409)

    def test_public_and_personal_reject_control_fields_before_reserve(self):
        room, adapter = Room(), Chunks()
        for app in (room.app, adapter.app):
            self.assertEqual(app.handle_http(*packet(tools=MENU))[0], 400)
            self.assertEqual(app.handle_http(*packet(sid="not-our-room"))[0], 404)
        self.assertFalse(hasattr(room, "reserved"))
        self.assertFalse(hasattr(adapter, "active"))
        self.assertFalse(room.handoff)

    def test_tools_off_without_opt_in(self):
        authority = Authority()
        with self.assertRaises(tool_schemas.ToolRefused):
            authority.tools(enabled=False)
        self.assertFalse(authority.calls)

    def test_personal_text_is_inert_even_when_it_looks_typed(self):
        room, host = Room(), Authority()
        room.text = wire({"role": "assistant", "tool_calls": [CALL]}).decode()
        code, _, raw = room.app.handle_http(*packet())
        self.assertEqual(code, 200)
        flow = host.tools()
        self.assertTrue(callable(getattr(flow, "step_completion", None)))
        final, = host.feed(flow, raw, 1, "chatcmpl-query6")
        self.assertEqual(final, {"role": "assistant", "content": room.text})
        self.assertEqual(flow.state, "FINISHED")
        self.assertEqual(len(host.proofs), 1)
        self.assertFalse(host.calls)
        self.assertFalse(host.has_round)

    def test_typed_round_then_personal_completion_exact_bytes(self):
        room, host = Room(), Authority()
        flow = host.tools()
        self.assertTrue(callable(getattr(flow, "step_completion", None)))
        first = json.loads(flow.encode_request(model=LABEL, user_text=PROMPT))
        self.assertEqual(first["tools"], MENU)
        self.assertEqual(first["messages"], [{"role": "user", "content": PROMPT}])
        assistant, result = host.start_sample(flow)
        second = json.loads(flow.encode_request(model=LABEL, user_text=PROMPT))
        self.assertEqual(second["messages"], first["messages"] + [assistant, result])
        self.assertEqual(assistant["tool_calls"], [CALL])
        self.assertEqual(result, {"role": "tool", "tool_call_id": "shade-1",
                                  "content": "private-swatch"})
        # The personal endpoint is text-only. It never receives the private history.
        code, _, raw = room.app.handle_http(*packet())
        self.assertEqual(code, 200)
        self.assertNotIn(b"private-swatch", raw)
        final, = host.feed(flow, raw, 2, "chatcmpl-query6")
        self.assertEqual(flow.history, [assistant, result, final])
        self.assertEqual(final["content"], TEXT)
        self.assertEqual([p[3] for p in host.proofs], [1, 2])
        self.assertEqual(host.calls, ["shade-1"])
        self.assertEqual(flow.state, "FINISHED")

    def test_maximum_bridge_request_id_keeps_correlation_in_hermes(self):
        room, host = Room(), Authority()
        rid = "r" * 128
        status, _, raw = room.app.handle_http(*packet(rid))
        self.assertEqual(status, 200)
        response_id = "chatcmpl-" + rid
        self.assertEqual(json.loads(raw)["id"], response_id)
        flow = host.tools(rid=rid)
        self.assertTrue(callable(getattr(flow, "step_completion", None)))
        host.bound = ("y6", rid, "draft6", 1, response_id, raw, b"typed")
        final, = flow.step_completion(raw, response_id=response_id, proof=b"typed",
                                      verifier=host)
        self.assertEqual(final, {"role": "assistant", "content": TEXT})
        self.assertEqual(flow.state, "FINISHED")
        self.assertFalse(host.calls)

    def test_terminal_response_proof_cannot_be_for_another_draft(self):
        room, host = Room(), Authority()
        status, _, raw = room.app.handle_http(*packet())
        self.assertEqual(status, 200)
        flow = host.tools()
        self.assertTrue(callable(getattr(flow, "step_completion", None)))
        rid = "chatcmpl-query6"
        host.bound = ("y6", "query6", "other-draft", 1, rid, raw, b"typed")
        with self.assertRaises(tool_rounds.RoundRefused):
            flow.step_completion(raw, response_id=rid, proof=b"typed", verifier=host)
        self.assertEqual(flow.state, "CANCELLED")
        self.assertFalse(flow.history)
        self.assertFalse(host.calls)

    def test_personal_does_not_invent_live_deltas_or_attempt_send(self):
        room = Room()
        self.assertTrue(callable(getattr(room.app, "stream_http", None)))
        sink = []
        def send(status, headers, data):
            sink.append((status, data))
            return True
        status = room.app.stream_http(*packet(stream=True), send=send)
        self.assertEqual(status, 503)
        self.assertEqual(len(sink), 1)
        self.assertNotIn(b"data:", sink[0][1])
        self.assertFalse(room.handoff)
        self.assertFalse(room.receipts)

    def progressive(self, adapter, *, stop=False):
        self.assertTrue(callable(getattr(adapter.app, "stream_http", None)))
        sends = []

        def send(status, headers, data):
            sends.append((status, headers, data))
            if b'"content"' in data:
                adapter.events.append("content")
                if stop:
                    return False
            return True

        status = adapter.app.stream_http(*packet(stream=True), send=send)
        return status, sends, b"".join(row[2] for row in sends)

    def test_progressive_crosses_sink_before_next_delta(self):
        backend = Chunks()
        status, sends, raw = self.progressive(backend)
        self.assertEqual(status, 200)
        self.assertEqual(sends[0][0], 200)
        self.assertTrue(sends[0][1]["Content-Type"].startswith("text/event-stream"))
        self.assertTrue(all(row[:2] == (None, None) for row in sends[1:]))
        self.assertEqual(backend.events, ["verified-tool", "content", "resumed", "content", "final"])
        self.assertNotIn(b"private-swatch", raw)
        self.assertNotIn(b"tool_calls", raw)
        frames = [line[6:] for line in raw.splitlines() if line.startswith(b"data: ")]
        self.assertEqual(frames.count(b"[DONE]"), 1)
        self.assertEqual(frames[-1], b"[DONE]")
        rows = [json.loads(f) for f in frames[:-1]]
        self.assertEqual({(r["id"], r["model"]) for r in rows}, {("chatcmpl-query6", LABEL)})
        parts = [r["choices"][0] for r in rows]
        self.assertEqual(parts[-1]["finish_reason"], "stop")
        self.assertEqual("".join(p["delta"].get("content", "") for p in parts), TEXT)
        self.assertEqual(backend.flow.state, "FINISHED")
        self.assertEqual(backend.source.calls, ["shade-1"])

    def test_dropped_sink_cannot_signal_success_or_dispatch_twice(self):
        backend = Chunks()
        status, _, raw = self.progressive(backend, stop=True)
        self.assertNotEqual(status, 200)
        self.assertNotIn(b"data: [DONE]", raw)
        self.assertNotIn(b'"finish_reason":"stop"', raw)
        self.assertEqual(backend.source.calls, ["shade-1"])
        self.assertEqual(backend.app.handle_http(*packet("later"))[0], 409)
        self.assertEqual(backend.source.calls, ["shade-1"])

    def test_missing_consent_prevents_dispatch_and_text(self):
        backend = Chunks()
        backend.source.approve = False
        status, _, raw = self.progressive(backend)
        self.assertEqual(status, 403)
        self.assertFalse(backend.source.calls)
        self.assertNotIn(b"data:", raw)
        self.assertEqual(backend.app.handle_http(*packet("later"))[0], 409)

    def test_unverified_round_no_public_frame_pending_not_rollback(self):
        backend = Chunks()
        backend.source.attest = False
        status, _, raw = self.progressive(backend)
        self.assertEqual(status, 403)
        self.assertNotIn(b"data:", raw)
        self.assertEqual(backend.source.calls, ["shade-1"])
        self.assertIsNotNone(backend.flow.pending)
        self.assertFalse(backend.flow.history)
        self.assertEqual(backend.app.handle_http(*packet("later"))[0], 409)
        self.assertEqual(backend.source.calls, ["shade-1"])


if __name__ == "__main__":
    unittest.main()
