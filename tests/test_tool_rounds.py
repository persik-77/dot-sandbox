"""A051: deterministic message-only fixtures. No transport, tool or signing key."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json
import unittest
from unittest.mock import Mock

from autopilot.tool_rounds import (
    RoundCancelled, RoundConflict, RoundError, RoundRefused, RoundTimeout, ToolRounds,
)


def call(key, args='{"value":1}', name="sample"):
    return {"id": key, "type": "function", "function": {"name": name, "arguments": args}}


def turn(*calls, text=None):
    return {"role": "assistant", "content": text, "tool_calls": list(calls)}


def reply(key):
    return {"role": "tool", "tool_call_id": key, "content": "fixture:" + key}


def receipt(batch):
    return {
        **batch.binding(), "signature": "fixture-valid",
        "messages": [reply(c.tool_call_id) for c in reversed(batch.calls)],
    }


class Fixture:
    """Host simulation. The signature marker is an explicit test verdict only."""

    def __init__(self):
        self.draft_owner = "s"
        self.ids = set()
        self.rounds = set()
        self.authorize = Mock(side_effect=lambda b: b.session_id == self.draft_owner)
        self.reserve = Mock(side_effect=self._reserve)
        self.responses = Mock(side_effect=receipt)
        self.verify = Mock(side_effect=lambda b, r: r["signature"] == "fixture-valid")

    def _reserve(self, batch):
        namespace = batch.session_id, batch.request_id
        round_key = namespace + (batch.number,)
        ids = {namespace + (c.tool_call_id,) for c in batch.calls}
        if round_key in self.rounds or self.ids & ids:
            return False
        self.rounds.add(round_key)
        self.ids.update(ids)
        return True


class RoundTests(unittest.TestCase):
    def setUp(self):
        self.port = Fixture()
        self.flow = self.open()

    def open(self, **kw):
        return ToolRounds("s", "r", enabled=True, port=self.port, **kw)

    def test_multiple_turns_correlate_reordered_replies_before_final_text(self):
        first = turn(call("a"), call("b", '{"value":"☃"}'), text="preview")
        second = turn(call("c"))
        final = {"role": "assistant", "content": "done"}
        self.assertEqual(self.flow.step(first), [first, reply("a"), reply("b")])
        self.assertEqual(self.port.verify.call_args.args[1]["messages"], [reply("b"), reply("a")])
        self.assertEqual(self.flow.step(second), [second, reply("c")])
        self.assertEqual(self.flow.step(final), [final])
        self.assertEqual(self.flow.history, [first, reply("a"), reply("b"), second, reply("c"), final])
        self.assertEqual([x.args[0].number for x in self.port.responses.call_args_list], [1, 2])
        self.assertEqual(self.flow.rounds, 2)
        self.assertEqual(self.flow.state, "FINISHED")
        with self.assertRaises(RoundConflict):
            self.flow.step(turn(call("d")))
        self.assertEqual(self.port.responses.call_count, 2)

    def test_plain_text_looking_like_a_call_is_inert(self):
        text = json.dumps(turn(call("fake")))
        self.assertEqual(self.flow.step(turn(text=text)), [{"role": "assistant", "content": text}])
        self.port.authorize.assert_not_called()
        self.assertEqual(self.flow.rounds, 0)
        self.assertEqual(self.flow.state, "FINISHED")

    def test_tool_content_is_not_an_assistant_turn(self):
        payload = json.dumps(turn(call("unexpected")))
        self.port.responses.side_effect = lambda b: {
            **receipt(b), "messages": [{**reply("a"), "content": payload}],
        }
        self.assertEqual(self.flow.step(turn(call("a")))[1]["content"], payload)
        self.assertEqual(self.flow.state, "READY")
        self.assertEqual(self.port.responses.call_count, 1)
        with self.assertRaises(RoundError):
            self.flow.step(self.flow.history[-1])
        self.assertEqual(self.port.responses.call_count, 1)

    def test_explicit_opt_in_and_complete_port_required(self):
        flow = ToolRounds("s", "r", port=self.port)
        with self.assertRaises(RoundRefused):
            flow.step(turn(call("a")))
        self.port.authorize.assert_not_called()
        for bad in (None, object(), Mock(verify=None)):
            with self.assertRaises(RoundRefused):
                ToolRounds("s", "r", enabled=True, port=bad)

    def test_non_numeric_or_unbounded_limits_and_untrusted_identifiers(self):
        for key, bad in (("enabled", 1), ("max_calls", 301), ("max_rounds", 65),
                         ("max_calls", False), ("max_rounds", 1.0), ("max_rounds", 0)):
            with self.subTest(key=key, bad=bad), self.assertRaises(RoundError):
                ToolRounds("s", "r", **{key: bad})
        for bad in (None, "", "/", "x\n", "a" * 129):
            with self.assertRaises(RoundError):
                ToolRounds(bad, "r")

    def test_round_limit_stops_before_new_reservation(self):
        flow = self.open(max_rounds=1)
        flow.step(turn(call("a")))
        with self.assertRaises(RoundRefused):
            flow.step(turn(call("b")))
        self.assertEqual(flow.state, "NEEDS_INPUT")
        self.assertEqual(flow.rounds, 1)
        self.assertEqual(self.port.authorize.call_count, 1)

    def test_final_text_still_allowed_at_exact_limits(self):
        flow = self.open(max_rounds=1, max_calls=2)
        flow.step(turn(call("a"), call("b")))
        flow.step({"role": "assistant", "content": "final", "tool_calls": None})
        self.assertEqual(flow.state, "FINISHED")

    def test_call_budget_is_cumulative_and_never_partially_accepted(self):
        flow = self.open(max_calls=2)
        flow.step(turn(call("a")))
        with self.assertRaises(RoundRefused):
            flow.step(turn(call("b"), call("c")))
        self.assertEqual(self.port.ids, {("s", "r", "a")})
        self.assertEqual(flow.history, [turn(call("a")), reply("a")])

    def test_duplicate_in_batch_or_later_round_blocks_all_new_calls(self):
        with self.assertRaises(RoundConflict):
            self.flow.step(turn(call("a"), call("a")))
        self.port.authorize.assert_not_called()
        flow = self.open()
        flow.step(turn(call("a")))
        with self.assertRaises(RoundConflict):
            flow.step(turn(call("b"), call("a", '{"value":2}')))
        self.assertEqual(self.port.authorize.call_count, 1)
        self.assertEqual(self.port.responses.call_count, 1)

    def test_repeat_after_reopening_rejected_by_host_reservation(self):
        first = turn(call("a"))
        self.flow.step(first)
        for again in (first, turn(call("a", "{}")), turn(call("new-id"))):
            with self.assertRaises(RoundConflict):
                self.open().step(again)
        self.assertEqual(self.port.responses.call_count, 1)
        other = ToolRounds("s", "other", enabled=True, port=self.port)
        other.step(first)
        self.assertEqual(self.port.responses.call_count, 2)

    def test_denial_and_truthy_non_boolean_cannot_grant_access(self):
        for result in (False, None, 1, "yes"):
            self.port.authorize = Mock(return_value=result)
            with self.assertRaises(RoundRefused):
                self.open().step(turn(call("a")))
        self.port.reserve.assert_not_called()
        self.port.responses.assert_not_called()

    def test_foreign_draft_blocks_entire_batch(self):
        self.port.draft_owner = "other-session"
        with self.assertRaises(RoundRefused):
            self.flow.step(turn(call("a"), call("b")))
        self.port.reserve.assert_not_called()
        self.port.responses.assert_not_called()
        self.assertIsNone(self.flow.pending)

    def test_invalid_signature_never_enters_history(self):
        self.port.responses.side_effect = lambda b: {**receipt(b), "signature": "fixture-invalid"}
        with self.assertRaises(RoundRefused):
            self.flow.step(turn(call("a")))
        self.port.verify.assert_called_once()
        self.assertEqual(self.flow.history, [])
        self.assertEqual(self.flow.state, "NEEDS_INPUT")
        self.assertEqual(self.flow.pending.calls[0].tool_call_id, "a")
        with self.assertRaises(RoundConflict):
            self.flow.step(turn(call("a")))
        self.assertEqual(self.port.responses.call_count, 1)

    def test_reservation_and_signature_require_literal_true(self):
        self.port.reserve = Mock(return_value=1)
        with self.assertRaises(RoundConflict):
            self.flow.step(turn(call("a")))
        self.port.responses.assert_not_called()
        self.port.reserve = Mock(return_value=True)
        self.port.verify = Mock(return_value=1)
        with self.assertRaises(RoundRefused):
            self.open().step(turn(call("b")))

    def test_timeout_preserves_intent_and_suppresses_retries_and_paths(self):
        self.port.responses.side_effect = TimeoutError("/private/fixture")
        message = turn(call("a"))
        with self.assertRaises(RoundTimeout) as caught:
            self.flow.step(message)
        self.assertNotIn("/private", str(caught.exception))
        self.assertEqual(self.flow.pending, self.port.reserve.call_args.args[0])
        self.assertEqual(self.flow.state, "NEEDS_INPUT")
        self.assertEqual(self.flow.history, [])
        for flow in (self.flow, self.open()):
            with self.assertRaises(RoundConflict):
                flow.step(message)
        self.assertEqual(self.port.responses.call_count, 1)

    def test_adapter_failures_are_sanitized_and_terminal(self):
        for step in ("authorize", "reserve", "responses", "verify"):
            self.port = Fixture()
            getattr(self.port, step).side_effect = RuntimeError("/private/fixture")
            flow = self.open()
            with self.subTest(step=step), self.assertRaises(RoundError) as caught:
                flow.step(turn(call("a")))
            self.assertNotIn("/private", str(caught.exception))
            self.assertEqual(flow.state, "NEEDS_INPUT")
            self.assertEqual(flow.history, [])
            with self.assertRaises(RoundConflict):
                flow.step(turn(call("b")))

    def test_wrong_binding_never_reaches_verifier(self):
        for key, bad in (("number", 2), ("number", True), ("session_id", "foreign"),
                         ("request_id", "other"), ("input_digest", "0" * 64)):
            self.port = Fixture()
            self.port.responses.side_effect = lambda b: {**receipt(b), key: bad}
            with self.subTest(key=key), self.assertRaises(RoundConflict):
                self.open().step(turn(call("a")))
            self.port.verify.assert_not_called()

    def test_missing_extra_repeated_foreign_and_malformed_replies(self):
        a, b = reply("a"), reply("b")
        for rows in ([], [a], [b, a, b], [a, a], [a, reply("x")], [a, dict(b, role="user")],
                     [a, dict(b, content=None)], [a, dict(b, extra=True)], [a, {}], [a, "b"],
                     [a, dict(b, content="☃" * 21846)], (a, b)):
            self.port = Fixture()
            self.port.responses.side_effect = lambda batch: {**receipt(batch), "messages": rows}
            flow = self.open()
            with self.assertRaises(RoundError):
                flow.step(turn(call("a"), call("b")))
            self.port.verify.assert_not_called()
            self.assertEqual(flow.history, [])
            self.assertEqual(flow.state, "NEEDS_INPUT")

    def test_unassembled_calls_and_malformed_arguments_have_no_effect(self):
        for args in (None, {}, "", "[]", "true", '{"k":', '{"a":{"x":1,"x":2}}',
                     '{"a":NaN}', '{"a":1e999}', '{"a":"\uD800"}', r'{"a":"\ud800"}',
                     '{"a":' + "[" * 2000 + "]" * 2000 + "}", " " * 65535 + "{}"):
            with self.assertRaises(RoundError):
                self.open().step(turn(call("good"), call("bad", args)))
        self.port.authorize.assert_not_called()

    def test_invalid_envelopes_cannot_inject_or_feedback_calls(self):
        for row in (None, turn(), reply("a"), {"role": "assistant", "content": 1},
                    turn(call("a"), text="x") | {"approval": True},
                    {"role": "assistant", "content": "x", "tool_calls": {}},
                    turn(call("")), turn(call("a", name="../bad")),
                    turn(dict(call("a"), type="other")), turn(dict(call("a"), index=0))):
            with self.assertRaises(RoundError):
                self.open().step(row)
        self.port.authorize.assert_not_called()

    def test_receipt_digest_binds_exact_input_bytes_and_round(self):
        message = turn(call("a", ' { "x":"🫐" } '), text="check")
        self.flow.step(message)
        batch = self.port.authorize.call_args.args[0]
        wire = json.dumps(["s", "r", 1, message], sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode()
        self.assertEqual(batch.input_digest, hashlib.sha256(wire).hexdigest())
        self.assertNotIn("🫐", repr(batch))
        with self.assertRaises(FrozenInstanceError):
            batch.calls[0].tool_call_id = "different"

    def test_inputs_outputs_and_verifier_are_detached(self):
        def modify(batch, proof):
            proof["messages"][0]["content"] = "modified"
            original["tool_calls"][0]["id"] = "foreign"
            return True

        original = turn(call("a"))
        expected = deepcopy(original)
        self.port.verify.side_effect = modify
        block = self.flow.step(original)
        self.assertEqual(block, [expected, reply("a")])
        block[0].clear()
        self.flow.history[-1].clear()
        self.assertEqual(self.flow.history, [expected, reply("a")])

    def test_cancel_before_or_during_reservation_suppresses_response(self):
        self.flow.cancel()
        with self.assertRaises(RoundCancelled):
            self.flow.step(turn(call("a")))
        self.port.authorize.assert_not_called()
        flow = self.open()
        self.port.reserve.side_effect = lambda b: flow.cancel() or True
        with self.assertRaises(RoundCancelled):
            flow.step(turn(call("a")))
        self.assertEqual(flow.state, "CANCELLED")
        self.port.responses.assert_not_called()

    def test_cancel_during_response_discards_late_evidence(self):
        self.port.responses.side_effect = lambda b: self.flow.cancel() or receipt(b)
        for _ in range(2):
            with self.assertRaises(RoundCancelled):
                self.flow.step(turn(call("a")))
        self.assertEqual(self.flow.history, [])
        self.assertEqual(self.flow.state, "CANCELLED")
        self.port.verify.assert_not_called()
        self.assertEqual(self.port.responses.call_count, 1)

    def test_reentrant_step_cannot_duplicate_a_pending_round(self):
        def reenter(batch):
            with self.assertRaises(RoundConflict):
                self.flow.step(turn(call("a")))
            return receipt(batch)

        self.port.responses.side_effect = reenter
        self.assertEqual(self.flow.step(turn(call("a")))[1], reply("a"))
        self.assertEqual(self.port.responses.call_count, 1)


if __name__ == "__main__":
    unittest.main()
