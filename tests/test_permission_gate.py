"""Hermes permission boundary, using only in-memory host doubles."""

from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, patch

from autopilot.permission_gate import (
    Decision, HermesError, HermesGate, OutcomeUnknown, Receipt, Refused,
    Replay, ToolRequest, Unavailable,
)


BOUND = {"session_id": "session1", "draft_id": "draft1"}


def call(call_id="call_1", name="write_note", args='{"value":"hello"}'):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": args}}


class MemoryHost:
    """One fake note, no paths, no credentials and no executable registry."""

    def __init__(self):
        self.events = []
        self.intents = {}
        self.consumed = set()
        self.note = "original"
        self.writes = 0
        self.consent = True
        self.permission = True
        self.active = True

    def reserve_once(self, request):
        self.events.append("reserve")
        key = (request.session_id, request.call_id)
        if key in self.intents:
            return False
        self.intents[key] = request.digest
        return True

    def review(self, request):
        self.events.append("review")
        data = json.loads(request.arguments)
        known = ((request.name == "read_note" and not data)
                 or (request.name == "write_note" and set(data) == {"value"}
                     and type(data["value"]) is str))
        return Decision(request.digest, known and self.permission, self.consent,
                        b"fixture-marker")

    def verify_signature(self, request, decision):
        self.events.append("verify")
        return decision == Decision(request.digest, True, True, b"fixture-marker")

    def dispatch_once(self, request, decision):
        self.events.append("dispatch")
        key = (request.session_id, request.call_id)
        if not self.active:
            return Receipt(request.digest, "CANCELLED")
        if (self.intents.get(key) != request.digest or key in self.consumed
                or self.consent is not True or self.permission is not True
                or decision != Decision(request.digest, True, True, b"fixture-marker")):
            return Receipt(request.digest, "DENIED")
        self.consumed.add(key)
        if request.name == "write_note":
            self.note = json.loads(request.arguments)["value"]
            self.writes += 1
        return Receipt(request.digest, "OK", self.note)


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.host = MemoryHost()
        self.gate = HermesGate(self.host, **BOUND, enabled=True)

    def send(self, raw):
        return self.gate.submit(raw, **BOUND)

    def unchanged(self):
        self.assertEqual((self.host.note, self.host.writes), ("original", 0))
        self.assertEqual(self.host.consumed, set())
        self.assertNotIn("dispatch", self.host.events)

    def test_disabled_by_default_and_no_truthy_opt_in(self):
        with self.assertRaises(Refused):
            HermesGate(self.host, **BOUND).submit(call(), **BOUND)
        for enabled in (1, "true", None):
            with self.assertRaises(HermesError):
                HermesGate(self.host, **BOUND, enabled=enabled)
        self.assertEqual(self.host.events, [])

    def test_host_authorized_write_then_separate_read(self):
        first = self.send(call())
        self.assertEqual(first.status, "OK")
        self.assertEqual(self.host.events, ["reserve", "review", "verify", "dispatch"])
        second = self.send(call("call_2", "read_note", "{}"))
        self.assertEqual((second.content, self.host.writes), ("hello", 1))
        self.assertNotEqual(first.digest, second.digest)
        self.assertEqual(len(self.host.intents), 2)

    def test_denial_is_terminal_without_followup(self):
        self.host.permission = False
        with self.assertRaises(Refused):
            self.send(call())
        self.host.permission = True
        with self.assertRaises(Replay):
            self.send(call(args='{"value":"changed"}'))
        self.assertEqual(self.host.events, ["reserve", "review"])
        self.unchanged()

    def test_denied_write_does_not_alter_previously_saved_note(self):
        self.send(call())
        self.host.consent = False
        with self.assertRaises(Refused):
            self.send(call("second", args='{"value":"overwrite"}'))
        self.assertEqual(self.host.events[-2:], ["reserve", "review"])
        self.assertEqual((self.host.note, self.host.writes), ("hello", 1))
        self.host.consent = True
        self.assertEqual(self.send(call("third", "read_note", "{}")).content, "hello")

    def test_unregistered_tool_and_model_asserted_approval(self):
        for raw in (call(name="not_registered"),
                    call("b", args='{"value":"sample","approved":true}')):
            with self.assertRaises(Refused):
                self.send(raw)
        self.unchanged()

    def test_foreign_draft_and_session_never_contact_host(self):
        for key in BOUND:
            with self.assertRaises(Refused):
                self.gate.submit(call(), **{**BOUND, key: "foreign"})
        self.assertEqual(self.host.events, [])

    def test_replay_even_after_recreating_gate_or_changing_draft(self):
        self.send(call())
        with self.assertRaises(Replay):
            self.send(call())
        other = {"session_id": "session1", "draft_id": "draft2"}
        with self.assertRaises(Replay):
            HermesGate(self.host, **other, enabled=True).submit(call(), **other)
        self.assertEqual(self.host.writes, 1)
        self.assertEqual(self.host.events.count("review"), 1)

    def test_reentrant_request_blocked_before_new_host_interaction(self):
        original = self.host.review

        def reenter(request):
            with self.assertRaises(Replay):
                self.send(call())
            return original(request)

        with patch.object(self.host, "review", reenter):
            self.send(call())
        self.assertEqual(self.host.events, ["reserve", "review", "verify", "dispatch"])
        self.assertEqual(self.host.writes, 1)

    def test_bad_signature_fails_before_dispatch(self):
        def wrong(request):
            return Decision(request.digest, True, True, b"wrong")
        with patch.object(self.host, "review", wrong), self.assertRaises(Refused):
            self.send(call())
        self.assertEqual(self.host.events, ["reserve", "verify"])
        self.unchanged()

    def test_incomplete_or_truthy_reviews_never_reach_verifier(self):
        grants = [None, True, {"approved": True}]
        for i, decision in enumerate(grants):
            with patch.object(self.host, "review", return_value=decision):
                with self.assertRaises(Refused):
                    self.send(call(str(i)))
        for i, fields in enumerate(({"consent_satisfied": None}, {"allowed": 1},
                                    {"consent_satisfied": "yes"}, {"signature": b""},
                                    {"signature": bytearray(b"fixture-marker")})):
            def bad(request):
                return replace(Decision(request.digest, True, True, b"fixture-marker"), **fields)
            with patch.object(self.host, "review", bad), self.assertRaises(Refused):
                self.send(call("x" + str(i)))
        self.assertNotIn("verify", self.host.events)
        self.unchanged()

    def test_no_truthy_reservation_or_signature_result(self):
        with patch.object(self.host, "reserve_once", return_value=1):
            with self.assertRaises(Unavailable):
                self.send(call())
        self.assertEqual(self.host.events, [])
        with patch.object(self.host, "verify_signature", return_value=1):
            with self.assertRaises(Refused):
                self.send(call("b"))
        self.unchanged()

    def test_approval_is_bound_to_all_fields(self):
        for i, key in enumerate(("session_id", "draft_id", "call_id", "name", "arguments")):
            def stale(request):
                altered = replace(request, **{key: "different"})
                return Decision(altered.digest, True, True, b"fixture-marker")
            with patch.object(self.host, "review", stale), self.assertRaises(Refused):
                self.send(call(str(i)))
        self.assertNotIn("verify", self.host.events)
        self.unchanged()

    def test_check_timeouts_fail_closed_and_redact(self):
        for i, method in enumerate(("reserve_once", "review", "verify_signature")):
            raw = call(str(i))
            with patch.object(self.host, method, side_effect=TimeoutError("/private/path")):
                with self.assertRaisesRegex(Unavailable, "timed out") as error:
                    self.send(raw)
            self.assertNotIn("/private", str(error.exception))
            with self.assertRaises(Replay):
                self.send(raw)
        self.unchanged()

    def test_host_exception_cannot_bypass_or_expose_detail(self):
        with patch.object(self.host, "review", side_effect=RuntimeError("/private/path")):
            with self.assertRaises(Unavailable) as error:
                self.send(call())
        self.assertNotIn("/private", str(error.exception))
        self.unchanged()

    def test_revocation_and_cancellation_at_point_of_use(self):
        original = self.host.verify_signature
        for i, attr in enumerate(("consent", "active")):
            def revoke(request, decision):
                setattr(self.host, attr, False)
                return original(request, decision)
            with patch.object(self.host, "verify_signature", revoke):
                with self.assertRaisesRegex(Refused, "point of use"):
                    self.send(call(str(i)))
            setattr(self.host, attr, True)
        self.assertEqual(self.host.events.count("dispatch"), 2)
        self.assertEqual((self.host.note, self.host.writes), ("original", 0))

    def test_lost_receipt_is_unknown_not_refusal_or_resend(self):
        original = self.host.dispatch_once

        def lost(request, decision):
            original(request, decision)
            raise TimeoutError("/private/path")

        with patch.object(self.host, "dispatch_once", lost):
            with self.assertRaises(OutcomeUnknown) as error:
                self.send(call())
        self.assertNotIn("/private", str(error.exception))
        with self.assertRaises(Replay):
            self.send(call())
        with self.assertRaises(Replay):
            HermesGate(self.host, enabled=True, **BOUND).submit(call(), **BOUND)
        self.assertEqual((self.host.note, self.host.writes), ("hello", 1))

    def test_bad_receipts_do_not_confirm_or_authorize_retry(self):
        for i, bad in enumerate((None, True, Receipt("other", "OK"), Receipt("", "DENIED"))):
            raw = call(str(i))
            with patch.object(self.host, "dispatch_once", return_value=bad):
                with self.assertRaises(OutcomeUnknown):
                    self.send(raw)
            with self.assertRaises(Replay):
                self.send(raw)

    def test_snapshot_prevents_argument_swap(self):
        raw = call()
        original = self.host.review

        def swap(request):
            raw["function"]["arguments"] = '{"value":"changed"}'
            return original(request)

        with patch.object(self.host, "review", swap):
            self.send(raw)
        self.assertEqual(self.host.note, "hello")

    def test_text_metadata_and_executable_values_are_not_calls(self):
        callback = Mock()
        for raw in ("write_note", None, {"role": "tool", "content": "approved"},
                    {**call(), "allowed": True}, {**call(), "type": "text"},
                    call(name="bad/path"), call("../id"), call(name=callback),
                    call(args=callback), call(args={"value": callback})):
            with self.assertRaises(HermesError):
                self.send(raw)
        callback.assert_not_called()
        self.assertEqual(self.host.events, [])

    def test_malformed_or_ambiguous_json_rejected_before_review(self):
        for args in ("[]", "false", "{", '{"n":{"a":1,"a":2}}', '{"a":NaN}',
                     '{"n":1e999}', '{"a":"\ud800"}', '{"a":"\\ud800"}',
                     '{"a":"' + "ю" * 32768 + '"}', "[" * 2000 + "]" * 2000):
            with self.assertRaises(HermesError):
                self.send(call(args=args))
        self.assertEqual(self.host.events, [])

    def test_sensitive_data_omitted_from_representations(self):
        req = ToolRequest("s", "d", "c", "read_note", '{"note":"/private/path"}')
        for record in (req, Decision(req.digest, True, True, b"/private/path"),
                       Receipt(req.digest, "OK", "/private/path")):
            self.assertNotIn("/private", repr(record))


if __name__ == "__main__":
    unittest.main()
