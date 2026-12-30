"""A095: independent, OFFLINE contracts. No live Hermes, files, tools or network.

Run in a disposable project copy, from its root:
python3 -B -S -m unittest discover -s tests -p 'test_review46_4*.py' -v

These tests use the product's actual schema, assembly, dialogue and policy gates.
All external ports are narrow in-memory doubles. Passing is NOT live acceptance.
"""
import json
import unittest

from autopilot import tool_schemas as schema
from autopilot import tool_stream as stream
from autopilot import tool_rounds as dialogue
from autopilot import permission_gate as permission

BOUND = {"session_id": "review-session", "draft_id": "review-draft"}
RESPONSE = "review-response"
WRITE = "remember_colour"
READ = "recall_colour"


def spec(name, properties):
    return {"type": "function", "function": {
        "name": name, "strict": True,
        "parameters": {"type": "object", "properties": properties,
                       "required": list(properties), "additionalProperties": False},
    }}


CATALOG = [
    spec(WRITE, {"colour": {"type": "string", "enum": ["blue", "green"]}}),
    spec(READ, {}),
]


def call(name, key, args):
    return {"id": key, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def turn(*calls):
    return {"role": "assistant", "tool_calls": list(calls)}


def checked(raw):
    return schema.validate_message(turn(raw), CATALOG, enabled=True)[0].as_dict()


def pieces(raw):
    """Split harmless structured input in the middle of its argument text."""
    wire = raw["function"]["arguments"]
    split = max(1, len(wire) // 2)
    first = {"index": 0, "id": raw["id"], "type": "function",
             "function": {"name": raw["function"]["name"], "arguments": wire[:split]}}
    last = {"index": 0, "function": {"arguments": wire[split:]}}
    parts = []
    for row, finish in ((first, None), (last, "tool_calls")):
        choice = {"index": 0, "delta": {"tool_calls": [row]}, "finish_reason": finish}
        parts.append(json.dumps({"id": RESPONSE, "choices": [choice]}))
    return parts + ["[DONE]"]


class Frames:
    """Synthetic envelopes only; the fixed label is not authentication."""

    def __init__(self, chunks):
        self.frames = tuple(stream.StreamFrame(i, s, b"offline") for i, s in enumerate(chunks))
        self.remaining = iter(self.frames)
        self.seen = []

    def read(self):
        return next(self.remaining, None)

    def verify(self, response_id, frame):
        self.seen.append(frame.sequence)
        return response_id == RESPONSE and self.frames[frame.sequence] == frame


class ColourHost:
    """One memory cell and per-call simulated decisions. No OS access."""

    def __init__(self, decisions):
        self.decisions = decisions
        self.cell = "green"
        self.reserved = set()
        self.events = []
        self.actions = []
        self.uncertain = False
        self.at_use = "OK"

    def reserve_once(self, request):
        self.events.append(("reserve", request.call_id))
        key = (request.session_id, request.call_id)
        if key in self.reserved:
            return False
        self.reserved.add(key)
        return True

    def review(self, request):
        self.events.append(("review", request.call_id))
        outcome = self.decisions.get(request.call_id, "deny")
        return permission.Decision(request.digest, outcome in {"yes", "ask"},
                                   outcome == "yes", b"fixture-only")

    def verify_signature(self, request, decision):
        self.events.append(("verify", request.call_id))
        return decision.digest == request.digest and decision.signature == b"fixture-only"

    def dispatch_once(self, request, decision):
        self.events.append(("submit", request.call_id))
        if self.at_use != "OK":
            return permission.Receipt(request.digest, self.at_use)
        if request.name == WRITE:
            self.cell = json.loads(request.arguments)["colour"]
        elif request.name != READ:
            raise AssertionError("unexpected in-memory fixture")
        self.actions.append((request.call_id, request.name))
        if self.uncertain:
            raise TimeoutError
        return permission.Receipt(request.digest, "OK", self.cell)


class RoundPort:
    """Exercise all four modules together, with one approved call per round.

    Dialogue reservation is per request/round. The host's separate ID
    reservation is per session/call. Neither is durable in this fixture.
    """

    def __init__(self, host):
        self.host = host
        self.gate = permission.HermesGate(host, **BOUND, enabled=True)
        self.round_keys = set()
        self.permissions = []
        self.receipts = {}

    def authorize(self, batch):
        self.permissions.append(batch.number)
        if len(batch.calls) != 1 or batch.session_id != BOUND["session_id"]:
            return False
        item = batch.calls[0]
        checked(item.wire())
        return self.host.decisions.get(item.tool_call_id) == "yes"

    def reserve(self, batch):
        key = (batch.request_id, batch.number)
        if key in self.round_keys:
            return False
        self.round_keys.add(key)
        return True

    def responses(self, batch):
        item = batch.calls[0]
        receipt = self.gate.submit(item.wire(), **BOUND)
        reply = {"role": "tool", "tool_call_id": item.tool_call_id, "content": receipt.content}
        self.receipts[batch.number] = (batch.input_digest, item.tool_call_id, receipt.content)
        return {**batch.binding(), "messages": [reply], "signature": "fixture-only"}

    def verify(self, batch, receipt):
        reply, = receipt["messages"]
        return (receipt["signature"] == "fixture-only"
                and self.receipts[batch.number] == (
                    batch.input_digest, reply["tool_call_id"], reply["content"]))


def open_rounds(port):
    return dialogue.ToolRounds(BOUND["session_id"], "review-request",
                               enabled=True, port=port)


class ReviewA095(unittest.TestCase):
    def setUp(self):
        self.write = call(WRITE, "first", {"colour": "blue"})
        self.read = call(READ, "second", {})
        self.host = ColourHost({"first": "yes", "second": "yes"})
        self.port = RoundPort(self.host)

    def test_feature_must_be_enabled_at_each_boundary(self):
        with self.assertRaises(schema.ToolRefused):
            schema.validate_tools(CATALOG)
        with self.assertRaises(dialogue.RoundRefused):
            dialogue.ToolRounds("session", "request", port=self.port).step(turn(self.write))
        with self.assertRaises(permission.Refused):
            permission.HermesGate(self.host, **BOUND).submit(checked(self.write), **BOUND)
        self.assertEqual(self.port.permissions, [])
        self.assertEqual(self.host.events, [])

    def test_plain_content_ends_without_any_tool_access(self):
        text = {"role": "assistant", "content": "The example refers to remember_colour."}
        self.assertEqual(schema.validate_message(text, CATALOG, enabled=True), ())
        rounds = open_rounds(self.port)
        self.assertEqual(rounds.step(text), [text])
        self.assertEqual((rounds.state, rounds.rounds), ("FINISHED", 0))
        self.assertEqual(self.host.events, [])
        self.assertEqual(self.port.permissions, [])

    def test_schema_and_id_are_required_before_a_decision(self):
        for raw in (call(WRITE, "no-colour", {}), call(READ, "", {})):
            with self.subTest(raw=raw), self.assertRaises(schema.ToolError):
                checked(raw)
        self.assertEqual(self.host.events, [])

    def test_incomplete_stream_has_no_dispatchable_result(self):
        for count in (1, 2):
            feed = Frames(pieces(self.write)[:count])
            with self.subTest(frames=count), self.assertRaises(stream.StreamError):
                stream.assemble_tool_calls(feed, response_id=RESPONSE)
        self.assertEqual(self.host.actions, [])

    def test_offline_roundtrip_preserves_ids_and_uses_a_new_decision_each_turn(self):
        rounds = open_rounds(self.port)
        for raw in (self.write, self.read):
            feed = Frames(pieces(raw))
            assembled = stream.assemble_tool_calls(feed, response_id=RESPONSE)
            self.assertEqual(assembled, (raw,))
            self.assertEqual(feed.seen, [0, 1, 2])
            message = turn(checked(assembled[0]))
            reply = rounds.step(message)
            self.assertEqual(reply[1:], [{"role": "tool", "tool_call_id": raw["id"],
                                          "content": "blue"}])
        rounds.step({"role": "assistant", "content": "Blue."})
        self.assertEqual((rounds.state, rounds.rounds), ("FINISHED", 2))
        self.assertEqual([x["role"] for x in rounds.history],
                         ["assistant", "tool", "assistant", "tool", "assistant"])
        self.assertEqual(self.port.permissions, [1, 2])
        self.assertEqual(self.host.actions, [("first", WRITE), ("second", READ)])
        self.assertEqual(self.host.events, [(phase, key) for key in ("first", "second")
                                          for phase in ("reserve", "review", "verify", "submit")])

    def test_denial_and_outstanding_consent_have_no_effect(self):
        for decision in ("deny", "ask"):
            with self.subTest(decision=decision):
                host = ColourHost({"first": decision})
                gate = permission.HermesGate(host, enabled=True, **BOUND)
                with self.assertRaises(permission.Refused):
                    gate.submit(checked(self.write), **BOUND)
                self.assertEqual(host.events, [("reserve", "first"), ("review", "first")])
                self.assertEqual((host.cell, host.actions), ("green", []))

    def test_new_round_can_be_denied_after_approval(self):
        rounds = open_rounds(self.port)
        rounds.step(turn(checked(self.write)))
        self.host.decisions["second"] = "deny"
        with self.assertRaises(dialogue.RoundRefused):
            rounds.step(turn(checked(self.read)))
        self.assertEqual((rounds.state, rounds.rounds), ("NEEDS_INPUT", 1))
        self.assertEqual(self.host.actions, [("first", WRITE)])
        self.assertEqual([r["role"] for r in rounds.history], ["assistant", "tool"])

    def test_owner_cancellation_stops_the_next_turn(self):
        rounds = open_rounds(self.port)
        rounds.step(turn(checked(self.write)))
        rounds.cancel()
        with self.assertRaises(dialogue.RoundCancelled):
            rounds.step(turn(checked(self.read)))
        self.assertEqual(rounds.state, "CANCELLED")
        self.assertEqual(self.host.actions, [("first", WRITE)])
        self.assertEqual(self.port.permissions, [1])

    def test_cancellation_at_point_of_use_leaves_fixture_unchanged(self):
        self.host.at_use = "CANCELLED"
        with self.assertRaises(permission.Refused):
            self.port.gate.submit(checked(self.write), **BOUND)
        self.assertEqual(self.host.actions, [])
        self.assertEqual(self.host.cell, "green")

    def test_same_id_is_consumed_even_with_a_new_gate(self):
        raw = checked(self.write)
        self.port.gate.submit(raw, **BOUND)
        next_gate = permission.HermesGate(self.host, enabled=True, **BOUND)
        with self.assertRaises(permission.Replay):
            next_gate.submit(raw, **BOUND)
        self.assertEqual(self.host.actions, [("first", WRITE)])
        self.assertEqual(self.host.events.count(("review", "first")), 1)

    def test_unconfirmed_dispatch_is_not_retried_or_reported_as_success(self):
        self.host.uncertain = True
        rounds = open_rounds(self.port)
        with self.assertRaises(dialogue.RoundError):
            rounds.step(turn(checked(self.write)))
        self.assertEqual(rounds.state, "NEEDS_INPUT")
        self.assertEqual(rounds.history, [])
        self.assertIsNotNone(rounds.pending)
        self.assertEqual(self.host.actions, [("first", WRITE)])
        self.assertEqual(self.host.events.count(("submit", "first")), 1)


if __name__ == "__main__":
    unittest.main()
