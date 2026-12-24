"""Offline composition only. In-memory protocol probes, not a Hermes installation."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autopilot import tool_schemas, tool_stream, tool_rounds, permission_gate
from autopilot.hermes_tools import HermesTools

CATALOG = json.dumps([{"type": "function", "function": {
    "name": "read_fixture", "strict": True,
    "parameters": {"type": "object", "additionalProperties": False,
                   "properties": {"path": {"type": "string", "enum": ["sample.txt"]}},
                   "required": ["path"]},
}}]).encode()


def call(key, arguments='{ "path": "sample.txt" }'):
    return {"id": key, "type": "function",
            "function": {"name": "read_fixture", "arguments": arguments}}


def turn(*calls):
    return {"role": "assistant", "tool_calls": list(calls)}


class MemoryAuthority:
    """No file operations. These fixed markers carry no authority outside this test."""

    def __init__(self):
        self.events = []
        self.reserved = set()
        self.rounds = set()
        self.granted = True
        self.consent = True
        self.accept = True
        self.recorded = []
        self.sealed = {}
        self.during_review = lambda: None

    def verify(self, *, draft_id, payload, signature, timeout_ms):
        self.events.append("catalog")
        return (draft_id, payload, signature, timeout_ms) == ("draft", CATALOG, b"offline", 10)

    def authorize_round(self, draft, batch):
        self.events.append("authorize")
        return draft == "draft" and self.granted

    def reserve_round(self, draft, batch):
        self.events.append("round")
        key = (draft, batch.request_id, batch.number)
        if key in self.rounds:
            return False
        self.rounds.add(key)
        return True

    def reserve_once(self, request):
        self.events.append("intent")
        key = (request.session_id, request.call_id)
        if key in self.reserved:
            return False
        self.reserved.add(key)
        return True

    def review(self, request):
        self.events.append("review")
        self.during_review()
        return permission_gate.Decision(request.digest, True, self.consent, b"decision")

    def verify_signature(self, request, decision):
        self.events.append("decision")
        return decision == permission_gate.Decision(request.digest, True, True, b"decision")

    def dispatch_once(self, request, decision):
        self.events.append("dispatch")
        self.recorded.append((request.call_id, request.arguments))
        return permission_gate.Receipt(request.digest, "OK", "sample data")

    def attest_round(self, draft, batch, messages):
        self.events.append("attest")
        self.sealed[batch.input_digest] = [m.copy() for m in messages]
        messages[0]["content"] = "mutated copy"
        return "memory"

    def verify_round(self, draft, batch, receipt):
        self.events.append("receipt")
        return self.accept and receipt == {
            **batch.binding(), "signature": "memory", "messages": self.sealed[batch.input_digest]
        }


class Frames:
    def __init__(self, complete=True):
        first = {"index": 0, **call("stream", '{"path":"sam')}
        last = {"index": 0, "function": {"arguments": 'ple.txt"}'}}
        data = [json.dumps({"id": "response", "choices": [{
            "index": 0, "finish_reason": reason, "delta": {"tool_calls": [part]},
        }]}) for part, reason in ((first, None), (last, "tool_calls"))]
        if complete:
            data.append("[DONE]")
        self.items = iter(tool_stream.StreamFrame(i, s, b"offline") for i, s in enumerate(data))
        self.reads = 0

    def read(self):
        self.reads += 1
        return next(self.items, None)

    def verify(self, response_id, frame):
        return response_id == "response" and frame.proof == b"offline"


class Composition(unittest.TestCase):
    def setUp(self):
        self.host = MemoryAuthority()
        self.options = dict(session_id="test", request_id="request", draft_id="draft",
                            host=self.host, verifier=self.host, catalog=CATALOG,
                            catalog_draft_id="draft", signature=b"offline", timeout_ms=10)

    def session(self, **changes):
        return HermesTools(**{**self.options, "enabled": True, **changes})

    def test_requires_explicit_opt_in_and_verified_current_catalog(self):
        with self.assertRaises(tool_schemas.ToolRefused):
            HermesTools(**self.options)
        with self.assertRaises(tool_schemas.ToolRefused):
            self.session(enabled=1)
        with self.assertRaises(tool_rounds.RoundRefused):
            self.session(host=None)
        with self.assertRaises(tool_schemas.ToolRefused):
            self.session(catalog_draft_id="other")
        self.assertEqual(self.host.events, [])
        with self.assertRaises(tool_schemas.ToolRefused):
            self.session(signature=b"wrong")
        self.assertEqual(self.host.events, ["catalog"])

    def test_plain_text_is_not_a_command(self):
        session = self.session()
        msg = {"role": "assistant", "content": json.dumps(turn(call("ignored")))}
        self.assertEqual(session.step(msg), [msg])
        stream = Frames()
        with self.assertRaises(tool_rounds.RoundConflict):
            session.step_stream(stream, response_id="response")
        self.assertEqual((session.state, stream.reads), ("FINISHED", 0))
        self.assertEqual(self.host.events, ["catalog"])

    def test_whole_batch_checked_before_consent_or_dispatch(self):
        session = self.session()
        with self.assertRaises(tool_rounds.RoundError):
            session.step(turn(call("valid"), call("bad", '{"path":"elsewhere"}')))
        self.assertEqual((session.state, session.history), ("NEEDS_INPUT", []))
        self.assertEqual(self.host.events, ["catalog"])

    def test_two_rounds_fragments_wire_bytes_and_order(self):
        session = self.session()
        result = session.step_stream(Frames(), response_id="response")
        self.assertEqual(result[1], {"role": "tool", "tool_call_id": "stream",
                                     "content": "sample data"})
        raw = call("next")
        result = session.step(turn(raw, call("third")))
        self.assertEqual([m["tool_call_id"] for m in result[1:]], ["next", "third"])
        self.assertEqual(self.host.recorded[1], ("next", raw["function"]["arguments"]))
        session.step({"role": "assistant", "content": "Finished."})
        self.assertEqual((session.state, len(session.history)), ("FINISHED", 6))
        self.assertEqual(self.host.events.count("receipt"), 2)
        self.assertEqual(self.host.events.count("review"), 3)
        self.assertIsNone(session.pending)

    def test_missing_terminal_closes_stream_without_intent(self):
        session = self.session()
        with self.assertRaises(tool_stream.StreamError):
            session.step_stream(Frames(complete=False), response_id="response")
        with self.assertRaises(tool_rounds.RoundCancelled):
            session.step(turn(call("second")))
        self.assertEqual(self.host.events, ["catalog"])

    def test_denial_and_cancellation_stop_before_dispatch(self):
        self.host.consent = False
        with self.assertRaises(tool_rounds.RoundError):
            self.session().step(turn(call("denied")))
        session = self.session(request_id="other")
        self.host.consent = True
        self.host.during_review = session.cancel
        with self.assertRaises(tool_rounds.RoundCancelled):
            session.step(turn(call("cancelled")))
        self.assertNotIn("dispatch", self.host.events)
        self.assertEqual(session.state, "CANCELLED")

    def test_unverified_receipt_blocks_replay_across_requests(self):
        session = self.session()
        self.host.accept = False
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step(turn(call("once")))
        self.assertEqual((session.state, session.history), ("NEEDS_INPUT", []))
        self.assertEqual(session.pending.calls[0].tool_call_id, "once")
        self.host.accept = True
        with self.assertRaises(tool_rounds.RoundError):
            self.session(request_id="another").step(turn(call("once")))
        self.assertEqual(self.host.events.count("dispatch"), 1)

    def test_round_budget_stops_before_new_reservation(self):
        session = self.session(max_rounds=1)
        session.step(turn(call("first")))
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step(turn(call("next")))
        self.assertEqual(self.host.events.count("round"), 1)

    def test_midstream_cancellation_stops_before_verification_or_next_read(self):
        session = self.session()
        stream = Frames()
        original = stream.read

        def read_and_cancel():
            item = original()
            session.cancel()
            return item

        stream.read = read_and_cancel
        verified = []
        stream.verify = lambda *args: verified.append(args) or True
        with self.assertRaises(tool_rounds.RoundCancelled):
            session.step_stream(stream, response_id="response")
        self.assertEqual((session.state, stream.reads, verified), ("CANCELLED", 1, []))
        self.assertEqual(self.host.events, ["catalog"])
