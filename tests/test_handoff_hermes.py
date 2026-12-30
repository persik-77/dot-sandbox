"""Offline Chat Completions wire checks; fixed markers have no real authority."""
import json
import unittest

from autopilot import tool_schemas, tool_rounds
from autopilot.hermes_tools import HermesTools
if __package__:
    from .test_hermes_tools import CATALOG, Frames, MemoryAuthority, call, turn
else:
    from test_hermes_tools import CATALOG, Frames, MemoryAuthority, call, turn


def wire(message, response="resp-1", reason="tool_calls"):
    body = {"id": response, "object": "chat.completion", "created": 17,
            "model": "reported-label", "usage": {"total_tokens": 25},
            "choices": [{"index": 0, "logprobs": None, "finish_reason": reason,
                         "message": {"refusal": None, "annotations": [], **message}}]}
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class Proof:
    def __init__(self, payload, response="resp-1", number=1, **change):
        self.expected = dict(session_id="test", request_id="request", draft_id="draft",
                             round_number=number, response_id=response, payload=payload,
                             proof=b"offline-proof")
        self.expected.update(change)
        self.checks = 0

    def verify_completion(self, **kw):
        self.checks += 1
        return kw == self.expected


class Wire(unittest.TestCase):
    def setUp(self):
        self.host = MemoryAuthority()
        self.options = dict(session_id="test", request_id="request", draft_id="draft",
                            host=self.host, verifier=self.host, catalog=CATALOG,
                            catalog_draft_id="draft", signature=b"offline", timeout_ms=10)
        self.request = dict(model="local/label", user_text="Покажи 🎨")

    def start(self, **kw):
        return HermesTools(**{**self.options, "enabled": True, **kw})

    def receive(self, session, raw, response="resp-1", number=1, verifier=None):
        self.assertTrue(callable(getattr(session, "step_completion", None)),
                        "no authenticated Chat Completions envelope entry point")
        return session.step_completion(raw, response_id=response, proof=b"offline-proof",
                                       verifier=verifier or Proof(raw, response, number))

    def encode(self, session):
        self.assertTrue(callable(getattr(session, "encode_request", None)),
                        "no private request serializer")
        body = session.encode_request(**self.request)
        self.assertIs(type(body), bytes)
        return json.loads(body.decode("utf-8"))

    def test_round_trip_request_follow_up_and_final_text(self):
        session = self.start(max_rounds=2)
        initial = self.encode(session)
        self.assertEqual(initial, {
            "model": "local/label", "stream": False, "tool_choice": "auto",
            "messages": [{"role": "user", "content": "Покажи 🎨"}],
            "tools": json.loads(CATALOG),
        })
        calls = [call("alpha"), call("beta", '{"path":"sample.txt"}')]
        first = self.receive(session, wire(turn(*calls)))
        self.assertEqual(first[0], {"role": "assistant", "content": None, "tool_calls": calls})
        self.assertEqual(first[1:], [{"role": "tool", "tool_call_id": i, "content": "sample data"}
                                     for i in ("alpha", "beta")])
        self.assertEqual(self.host.recorded, [(c["id"], c["function"]["arguments"]) for c in calls])
        follow = self.encode(session)
        self.assertEqual(follow["messages"], initial["messages"] + first)
        self.assertEqual(follow["model"], "local/label")
        second = self.receive(session, wire(turn(call("gamma")), "resp-2"), "resp-2", 2)
        self.assertEqual(self.encode(session)["messages"], follow["messages"] + second)
        self.assertEqual(self.encode(session)["tool_choice"], "none")
        text = {"role": "assistant", "content": "Пример 🎨"}
        self.assertEqual(self.receive(session, wire(text, "resp-3", "stop"), "resp-3", 3), [text])
        self.assertEqual((session.state, session.pending), ("FINISHED", None))
        self.assertEqual(self.host.events.count("receipt"), 2)
        with self.assertRaises(tool_rounds.RoundConflict):
            self.encode(session)

    def test_arguments_and_history_are_private_copies(self):
        session = self.start()
        self.encode(session)
        block = self.receive(session, wire(turn(call("a"))))
        block[-1]["content"] = "modified"
        first = self.encode(session)
        first["tools"].clear()
        second = self.encode(session)
        self.assertEqual(second["tools"], json.loads(CATALOG))
        self.assertEqual(second["messages"][-1]["content"], "sample data")
        for update in (dict(model="other"), dict(user_text="different")):
            with self.assertRaises(tool_rounds.RoundConflict):
                session.encode_request(**{**self.request, **update})

    def test_text_containing_json_stays_plain(self):
        message = {"role": "assistant", "content": json.dumps(turn(call("text")))}
        raw = wire({**message, "tool_calls": []}, reason="stop")
        self.assertEqual(self.receive(self.start(), raw), [message])
        self.assertEqual(self.host.events, ["catalog"])

    def test_session_request_draft_round_response_and_exact_bytes_are_bound(self):
        raw = wire(turn(call("bound")))
        for change in ({"session_id": "other"}, {"request_id": "other"}, {"draft_id": "other"},
                       {"round_number": 2}, {"response_id": "other"}, {"proof": b"other"}):
            verifier = Proof(raw, **change)
            session = self.start()
            with self.subTest(change=change):
                with self.assertRaises(tool_rounds.RoundRefused):
                    self.receive(session, raw, verifier=verifier)
                self.assertEqual((verifier.checks, session.state), (1, "CANCELLED"))
        with self.assertRaises(tool_rounds.RoundRefused):
            self.receive(self.start(), raw + b" ", verifier=Proof(raw))
        self.assertNotIn("authorize", self.host.events)

    def test_unexpected_id_or_repeated_envelope_stops_before_new_reservation(self):
        with self.assertRaises(tool_rounds.RoundConflict):
            self.receive(self.start(), wire(turn(call("x")), "wrong"))
        session = self.start()
        original = self.receive(session, wire(turn(call("once"))))
        with self.assertRaises(tool_rounds.RoundConflict):
            self.receive(session, wire(turn(call("two"))), number=2)
        self.assertEqual(session.history, original)
        self.assertEqual(self.host.events.count("dispatch"), 1)

    def test_nonliteral_verification_and_timeout_are_fail_closed(self):
        raw = wire(turn(call("a")))

        def timeout(**kw):
            raise TimeoutError("fixture-only")

        for check, error in ((lambda **kw: 1, tool_rounds.RoundRefused), (timeout, tool_rounds.RoundTimeout)):
            verifier = Proof(raw)
            verifier.verify_completion = check
            session = self.start()
            with self.assertRaises(error) as failure:
                self.receive(session, raw, verifier=verifier)
            self.assertNotIn("fixture-only", str(failure.exception))
            self.assertEqual(session.state, "CANCELLED")
        self.assertNotIn("round", self.host.events)

    def test_no_partial_or_inconsistent_choice(self):
        raw = wire(turn(call("a")))
        body = json.loads(raw)
        choice = body["choices"][0]
        for rows in ([], [choice, choice], [dict(choice, index=True)],
                     [dict(choice, finish_reason="stop")], [dict(choice, finish_reason="length")],
                     [dict(choice, finish_reason=None)], [dict(choice, message={"role": "assistant"})]):
            with self.subTest(size=len(rows)), self.assertRaises(tool_rounds.RoundError):
                self.receive(self.start(), json.dumps(dict(body, choices=rows)).encode())
        self.assertNotIn("round", self.host.events)

    def test_bridge_completion_prefix_preserves_request_id_budget(self):
        message = {"role": "assistant", "content": "done"}
        longest = "chatcmpl-" + "x" * 128
        self.assertEqual(self.receive(self.start(), wire(message, longest, "stop"), longest), [message])
        for bad in ("x" * 129, longest + "x"):
            with self.assertRaises(tool_rounds.RoundError):
                self.receive(self.start(), wire(message, bad, "stop"), bad)

    def test_strict_envelope_and_refusal(self):
        raw = wire(turn(call("a")))
        for value in (b"\xff", raw[:-1], raw + raw, b'{"id":"resp-1",' + raw[1:],
                      wire({**turn(call("a")), "refusal": "declined"}),
                      wire({**turn(call("a")), "role": "user"}),
                      wire({**turn(call("a")), "function_call": {"name": "legacy"}}),
                      wire({**turn(call("a")), "custom": True}),
                      raw.replace(b"chat.completion", b"chat.completion.chunk")):
            with self.assertRaises(tool_rounds.RoundError):
                self.receive(self.start(), value)
        self.assertNotIn("authorize", self.host.events)

    def test_batch_schema_and_duplicate_gates_remain_mandatory(self):
        for other in (call("a"), call("b", '{"path":"not-in-menu"}')):
            with self.assertRaises(tool_rounds.RoundError):
                self.receive(self.start(), wire(turn(call("a"), other)))
        self.assertNotIn("authorize", self.host.events)

    def test_failed_consent_does_not_dispatch(self):
        self.host.consent = False
        session = self.start()
        with self.assertRaises(tool_rounds.RoundError):
            self.receive(session, wire(turn(call("a"))))
        self.assertEqual((session.state, session.history), ("NEEDS_INPUT", []))
        self.assertEqual(self.host.recorded, [])

    def test_missing_receipt_keeps_pending_and_refuses_followup(self):
        self.host.accept = False
        session = self.start()
        self.encode(session)
        with self.assertRaises(tool_rounds.RoundRefused):
            self.receive(session, wire(turn(call("a"))))
        self.assertEqual(session.pending.calls[0].tool_call_id, "a")
        with self.assertRaises(tool_rounds.RoundConflict):
            self.encode(session)
        self.assertEqual(len(self.host.recorded), 1)

    def test_stream_and_completion_share_history_and_call_budget(self):
        session = self.start(max_calls=1)
        self.encode(session)
        block = session.step_stream(Frames(), response_id="response")
        follow = self.encode(session)
        self.assertEqual(follow["messages"][1:], block)
        self.assertEqual(follow["tool_choice"], "none")
        with self.assertRaises(tool_rounds.RoundRefused):
            self.receive(session, wire(turn(call("more"))), number=2)
        self.assertEqual(self.host.events.count("dispatch"), 1)

    def test_cancel_during_verification(self):
        session = self.start()
        raw = wire(turn(call("a")))
        verifier = Proof(raw)

        def cancel(**kw):
            session.cancel()
            return True

        verifier.verify_completion = cancel
        with self.assertRaises(tool_rounds.RoundCancelled):
            self.receive(session, raw, verifier=verifier)
        self.assertNotIn("authorize", self.host.events)

    def test_no_implicit_enablement_or_oversized_input(self):
        with self.assertRaises(tool_schemas.ToolRefused):
            HermesTools(**self.options)
        session = self.start()
        self.encode(session)
        with self.assertRaises(tool_rounds.RoundError):
            self.start().encode_request(model="label", user_text="🙂" * 17000)
        verifier = Proof(b"x")
        with self.assertRaises(tool_rounds.RoundError):
            self.receive(session, b"x" * (2 * 1024 * 1024 + 1), verifier=verifier)
        self.assertEqual(verifier.checks, 0)
        self.assertNotIn("authorize", self.host.events)


if __name__ == "__main__":
    unittest.main()
