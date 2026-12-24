"""Cross-round checks at the coordinator boundary. In-memory fixtures only."""
import json
import unittest

if __package__:
    from .test_hermes_tools import CATALOG, Frames, MemoryAuthority, call, turn
else:
    from test_hermes_tools import CATALOG, Frames, MemoryAuthority, call, turn

from autopilot import tool_schemas, tool_stream, tool_rounds
from autopilot.hermes_tools import HermesTools


class CoordinatorRounds(unittest.TestCase):
    def setUp(self):
        self.host = MemoryAuthority()
        self.options = dict(session_id="test", request_id="request", draft_id="draft",
                            host=self.host, verifier=self.host, catalog=CATALOG,
                            catalog_draft_id="draft", signature=b"offline", timeout_ms=10)

    def test_prior_id_stops_at_first_verified_delta(self):
        session = HermesTools(enabled=True, **self.options)
        first = session.step(turn(call("a"), call("stream")))
        # Mutating the caller's copy must not affect the coordinator's record.
        first[2]["tool_call_id"] = "changed"
        session.step(turn(call("b")))
        history = session.history
        events = self.host.events.copy()
        frames = Frames()  # The first fragment identifies the old call "stream".
        with self.assertRaises(tool_stream.StreamError):
            session.step_stream(frames, response_id="response")
        self.assertEqual(frames.reads, 1)
        self.assertEqual((session.history, self.host.events), (history, events))
        self.assertEqual(session.state, "CANCELLED")
        self.assertIsNone(session.pending)

    def test_stream_then_repeated_complete_id_rejects_entire_batch(self):
        session = HermesTools(enabled=True, **self.options)
        original = session.step_stream(Frames(), response_id="response")
        events = self.host.events.copy()
        with self.assertRaises(tool_rounds.RoundConflict):
            session.step(turn(call("fresh"), call("stream")))
        self.assertEqual((session.history, self.host.events), (original, events))

    def test_fresh_mixed_rounds_correlate_results_then_stop_on_inert_text(self):
        session = HermesTools(enabled=True, max_rounds=3, max_calls=4, **self.options)
        first = session.step(turn(call("a"), call("b")))
        second = session.step_stream(Frames(), response_id="response")
        third = session.step(turn(call("c")))
        text = {"role": "assistant", "content": json.dumps(turn(call("not_a_call")))}
        self.assertEqual(session.step(text), [text])
        self.assertEqual(session.state, "FINISHED")
        self.assertEqual(session.history, first + second + third + [text])
        replies = first[1:] + second[1:] + third[1:]
        ids = ["a", "b", "stream", "c"]
        self.assertEqual(replies, [{"role": "tool", "tool_call_id": key,
                                    "content": "sample data"} for key in ids])
        self.assertEqual([key for key, _ in self.host.recorded], ids)
        self.assertEqual(self.host.events.count("receipt"), 3)

    def test_strict_opt_in_and_new_round_approval(self):
        for value in (False, 1, "true", None):
            with self.assertRaises(tool_schemas.ToolRefused):
                HermesTools(enabled=value, **self.options)
        self.assertEqual(self.host.events, [])
        session = HermesTools(enabled=True, **self.options)
        first = session.step(turn(call("permitted")))
        self.host.granted = False
        with self.assertRaises(tool_rounds.RoundRefused):
            session.step_stream(Frames(), response_id="response")
        self.assertEqual(session.history, first)
        self.assertEqual(self.host.events.count("authorize"), 2)
        self.assertEqual(self.host.events.count("dispatch"), 1)
