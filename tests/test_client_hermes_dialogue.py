"""Independent offline contract checks. The palette has no actual tools or I/O."""
import json
import unittest

from autopilot import tool_schemas, tool_stream, tool_rounds, permission_gate
from autopilot.hermes_tools import HermesTools


PALETTE = json.dumps([{"type": "function", "function": {
    "name": "shade", "strict": True,
    "parameters": {"type": "object", "additionalProperties": False,
                   "properties": {"label": {"type": "string", "enum": ["blue", "gold"]}},
                   "required": ["label"]},
}}]).encode()


def item(key, label="blue"):
    return {"id": key, "type": "function",
            "function": {"name": "shade", "arguments": json.dumps({"label": label})}}


def turn(*calls):
    return {"role": "assistant", "tool_calls": list(calls)}


class Palette:
    """Deterministic per-ID observations. Markers are not real authentication."""

    def __init__(self):
        self.catalogs = 0
        self.rounds = []
        self.reserved = set()
        self.seen = set()
        self.reviews = []
        self.outputs = []
        self.receipts = {}
        self.deny_round = None
        self.deny_id = None
        self.confirm = True

    def verify(self, *, draft_id, payload, signature, timeout_ms):
        self.catalogs += 1
        return (draft_id, payload, signature, timeout_ms) == ("colors", PALETTE, b"local", 50)

    def authorize_round(self, draft, batch):
        self.rounds.append((batch.number, tuple(c.tool_call_id for c in batch.calls)))
        return draft == "colors" and batch.number != self.deny_round

    def reserve_round(self, draft, batch):
        key = (draft, batch.request_id, batch.number)
        if key in self.reserved:
            return False
        self.reserved.add(key)
        return True

    def reserve_once(self, request):
        pair = (request.session_id, request.call_id)
        if pair in self.seen:
            return False
        self.seen.add(pair)
        return True

    def review(self, request):
        self.reviews.append(request.call_id)
        return permission_gate.Decision(request.digest, True, request.call_id != self.deny_id, b"local")

    def verify_signature(self, request, decision):
        return decision == permission_gate.Decision(request.digest, True, True, b"local")

    def dispatch_once(self, request, decision):
        self.outputs.append((request.call_id, request.arguments))
        label = json.loads(request.arguments)["label"]
        return permission_gate.Receipt(request.digest, "OK", request.call_id + ":" + label)

    def attest_round(self, draft, batch, messages):
        self.receipts[batch.input_digest] = [row.copy() for row in messages]
        return "fixture"

    def verify_round(self, draft, batch, receipt):
        return self.confirm and draft == "colors" and receipt == {
            **batch.binding(), "signature": "fixture",
            "messages": self.receipts[batch.input_digest],
        }


class Fragments:
    """First show index 1 before 0; finish in index order, not arrival order."""

    def __init__(self):
        early, late = [], []
        for i, call in enumerate((item("swatch.2", "gold"), item("swatch.20"))):
            raw = call["function"]["arguments"]
            call["function"]["arguments"] = raw[:-3]
            early.insert(0, {"index": i, **call})
            late.append({"index": i, "function": {"arguments": raw[-3:]}})
        pieces = [json.dumps({"id": "palette", "choices": [{
            "index": 0, "finish_reason": finish, "delta": {"tool_calls": delta},
        }]}) for finish, delta in ((None, early), ("tool_calls", late))]
        self.frames = iter(tool_stream.StreamFrame(i, s, b"local")
                           for i, s in enumerate(pieces + ["[DONE]"]))

    def read(self):
        return next(self.frames, None)

    def verify(self, response_id, frame):
        return response_id == "palette" and frame.proof == b"local"


class Dialogue(unittest.TestCase):
    def setUp(self):
        self.palette = Palette()
        self.options = dict(session_id="local", request_id="first", draft_id="colors",
                            catalog_draft_id="colors", catalog=PALETTE, signature=b"local",
                            verifier=self.palette, timeout_ms=50, host=self.palette)

    def start(self, **kw):
        return HermesTools(**{**self.options, "enabled": True, **kw})

    def test_only_explicit_opt_in_reaches_catalog(self):
        for option in ({}, {"enabled": False}, {"enabled": 1}, {"enabled": "true"}):
            with self.subTest(option=option), self.assertRaises(tool_schemas.ToolRefused):
                HermesTools(**self.options, **option)
        self.assertEqual(self.palette.catalogs, 0)
        self.start()
        self.assertEqual(self.palette.catalogs, 1)
        self.assertFalse(self.palette.rounds)

    def test_text_only_is_inert_even_when_it_describes_calls(self):
        text = json.dumps(turn(item("swatch.0")))
        for fields in ({}, {"tool_calls": None}, {"tool_calls": []}):
            with self.subTest(fields=fields):
                session = self.start()
                msg = {"role": "assistant", "content": text}
                self.assertEqual(session.step({**msg, **fields}), [msg])
                self.assertEqual(session.state, "FINISHED")
                self.assertEqual(session.history, [msg])
        self.assertEqual((self.palette.rounds, self.palette.seen, self.palette.outputs),
                         ([], set(), []))

    def test_interleaved_ids_and_values_survive_three_rounds_at_budget(self):
        session = self.start(max_rounds=3, max_calls=4)
        one = session.step(turn(item("swatch.1")))
        two = session.step_stream(Fragments(), response_id="palette")
        three = session.step(turn(item("swatch.3", "gold")))
        expected = [("swatch.1", "blue"), ("swatch.2", "gold"),
                    ("swatch.20", "blue"), ("swatch.3", "gold")]
        self.assertEqual(self.palette.rounds,
                         [(1, ("swatch.1",)), (2, ("swatch.2", "swatch.20")), (3, ("swatch.3",))])
        self.assertEqual(self.palette.outputs,
                         [(key, json.dumps({"label": color})) for key, color in expected])
        self.assertEqual(one[1:] + two[1:] + three[1:],
                         [{"role": "tool", "tool_call_id": key, "content": key + ":" + color}
                          for key, color in expected])
        final = {"role": "assistant", "content": "Colors selected."}
        self.assertEqual(session.step(final), [final])
        self.assertEqual(session.history, one + two + three + [final])
        self.assertEqual((session.state, session.pending), ("FINISHED", None))

    def test_schema_or_duplicate_in_second_position_stops_entire_batch(self):
        for other in (item("same", "gold"), item("other", "gray")):
            session = self.start()
            with self.subTest(other=other), self.assertRaises(tool_rounds.RoundError):
                session.step(turn(item("same"), other))
            self.assertEqual((session.state, session.history), ("NEEDS_INPUT", []))
        self.assertEqual((self.palette.rounds, self.palette.outputs), ([], []))

    def test_changed_label_does_not_make_an_old_stream_id_fresh(self):
        session = self.start()
        first = session.step_stream(Fragments(), response_id="palette")
        with self.assertRaises(tool_rounds.RoundConflict):
            session.step(turn(item("next"), item("swatch.20", "gold")))
        self.assertEqual(session.history, first)
        self.assertEqual(self.palette.reviews, ["swatch.2", "swatch.20"])
        self.assertEqual(len(self.palette.outputs), 2)
        self.assertEqual(len(self.palette.rounds), 1)

    def test_denial_of_later_round_precedes_any_new_reservation(self):
        session = self.start()
        first = session.step(turn(item("first")))
        self.palette.deny_round = 2
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step_stream(Fragments(), response_id="palette")
        self.assertEqual((session.history, session.pending), (first, None))
        self.assertEqual(self.palette.reserved, {("colors", "first", 1)})
        self.assertEqual(self.palette.seen, {("local", "first")})
        self.assertEqual(len(self.palette.outputs), 1)

    def test_partial_batch_denial_is_not_a_rollback_or_verified_transcript(self):
        session = self.start()
        first = session.step(turn(item("earlier")))
        self.palette.deny_id = "declined"
        with self.assertRaises(tool_rounds.RoundError):
            session.step(turn(item("ok"), item("declined"), item("later")))
        self.assertEqual((session.state, session.history), ("NEEDS_INPUT", first))
        self.assertEqual([x.tool_call_id for x in session.pending.calls], ["ok", "declined", "later"])
        self.assertEqual(self.palette.reviews, ["earlier", "ok", "declined"])
        self.assertEqual([key for key, _ in self.palette.outputs], ["earlier", "ok"])
        self.assertEqual(len(self.palette.receipts), 1)
        with self.assertRaises(tool_rounds.RoundConflict):
            session.step(turn(item("fresh")))
        self.assertEqual(len(self.palette.rounds), 2)

    def test_unconfirmed_receipt_keeps_session_reservation_across_requests(self):
        session = self.start()
        self.palette.confirm = False
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step(turn(item("one")))
        self.assertEqual((session.history, session.pending.number), ([], 1))
        self.palette.confirm = True
        with self.assertRaises(tool_rounds.RoundError):
            self.start(request_id="second").step(turn(item("one", "gold")))
        self.assertEqual(self.palette.reviews, ["one"])
        self.assertEqual([key for key, _ in self.palette.outputs], ["one"])

    def test_remaining_call_budget_does_not_split_a_pair(self):
        session = self.start(max_rounds=3, max_calls=2)
        first = session.step(turn(item("initial")))
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step_stream(Fragments(), response_id="palette")
        self.assertEqual((session.history, session.pending), (first, None))
        self.assertEqual(self.palette.rounds, [(1, ("initial",))])
        self.assertEqual(self.palette.reviews, ["initial"])


if __name__ == "__main__":
    unittest.main()
