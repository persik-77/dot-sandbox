"""Offline contract of the real Bridge handler and HermesTools, not live Hermes."""
import json
import unittest

from autopilot import tool_schemas, tool_rounds, permission_gate
from autopilot.hermes_tools import HermesTools
from bridge import Reply, Session, create_bridge


# Public, inert fixture values. No external authority, files, accounts or sockets.
MARKER = "0" * 64
SESSION = Session("s6", "profile", "chat", "window", "plugin",
                  "https://fixture.invalid", "https://fixture.invalid/demo", "offline")
CATALOG = json.dumps([{"type": "function", "function": {
    "name": "sample_label", "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [],
                   "additionalProperties": False},
}}]).encode()


def typed(*ids):
    return {"role": "assistant", "tool_calls": [
        {"id": key, "type": "function",
         "function": {"name": "sample_label", "arguments": "{}"}} for key in ids
    ]}


class FixtureAuthority:
    """No effectful operations. Record attempts, including unauthorized ones."""

    def __init__(self):
        self.events = []
        self.attempts = []
        self.rounds = set()
        self.ids = set()
        self.consent = True
        self.accept_receipt = True

    def verify(self, *, draft_id, payload, signature, timeout_ms):
        self.events.append("catalog")
        return (draft_id, payload, signature, timeout_ms) == ("d6", CATALOG, b"fixture", 50)

    def authorize_round(self, draft, batch):
        self.events.append("authorize")
        return ((draft, batch.session_id, batch.request_id) == ("d6", "s6", "r6")
                and all((c.name, c.arguments) == ("sample_label", "{}") for c in batch.calls))

    def reserve_round(self, draft, batch):
        self.events.append("round")
        key = (draft, batch.request_id, batch.number)
        if key in self.rounds:
            return False
        self.rounds.add(key)
        return True

    def reserve_once(self, request):
        self.events.append("reserve")
        key = (request.session_id, request.call_id)
        if key in self.ids:
            return False
        self.ids.add(key)
        return True

    def review(self, request):
        self.events.append("review")
        return permission_gate.Decision(request.digest, True, self.consent, b"fixture")

    def verify_signature(self, request, decision):
        self.events.append("verify")
        return decision == permission_gate.Decision(request.digest, True, True, b"fixture")

    def dispatch_once(self, request, decision):
        self.events.append("dispatch")
        self.attempts.append(request.call_id)
        if not self.consent or (request.session_id, request.draft_id) != ("s6", "d6"):
            raise PermissionError
        return permission_gate.Receipt(request.digest, "OK", "label:" + request.call_id)

    def attest_round(self, draft, batch, messages):
        self.events.append("attest")
        self.expected = {**batch.binding(), "signature": "fixture",
                         "messages": [row.copy() for row in messages]}
        return "fixture"

    def verify_round(self, draft, batch, receipt):
        self.events.append("receipt")
        return self.accept_receipt and receipt == self.expected


class MemoryBackend:
    """Only this fixture supplies typed turns. Bridge content stays text."""

    sessions = (SESSION,)

    def __init__(self, *turns, opt_in=False):
        self.turns = turns
        self.opt_in = opt_in
        self.authority = FixtureAuthority()
        self.reserved = None
        self.failure = None

    def reserve(self, request, *, deadline_ms):
        if self.reserved is not None:
            return False
        self.reserved = request
        return True

    def ready(self, request, *, deadline_ms):
        return request is self.reserved and request.session == SESSION

    def complete(self, request, messages, *, deadline_ms, cancelled):
        if cancelled():
            raise PermissionError
        opts = {"enabled": True} if self.opt_in else {}
        try:
            self.tools = HermesTools(
                session_id=request.session.session_id, request_id=request.request_id,
                draft_id="d6", host=self.authority, verifier=self.authority,
                catalog=CATALOG, catalog_draft_id="d6", signature=b"fixture",
                timeout_ms=50, **opts)
            results = []
            for turn in self.turns:
                block = self.tools.step(turn)
                results.extend(row["content"] for row in block[1:])
            text = " / ".join(results) if self.turns else messages[-1][1]
            final, = self.tools.step({"role": "assistant", "content": text})
            return Reply(request, final["content"])
        except (tool_schemas.ToolError, tool_rounds.RoundError) as error:
            self.failure = error
            raise PermissionError from error


def post(backend, text="Labels", stream=False, **fields):
    handler = create_bridge(token=MARKER, backend=backend)
    body = {"model": SESSION.model, "messages": [{"role": "user", "content": text}],
            "stream": stream, **fields}
    return handler.handle("POST", "/v1/chat/completions", {
        "Content-Type": "application/json", "Authorization": "Bearer " + MARKER,
        "X-Session-Id": SESSION.session_id, "X-Request-Id": "r6",
    }, json.dumps(body).encode())


class HermesBridgeContract(unittest.TestCase):
    def assert_public_text(self, response, stream, expected):
        status, headers, body = response
        self.assertEqual(status, 200, body)
        if not stream:
            choice, = json.loads(body)["choices"]
            self.assertEqual(choice["finish_reason"], "stop")
            self.assertEqual(choice["message"], {"role": "assistant", "content": expected})
            return
        self.assertTrue(headers["Content-Type"].startswith("text/event-stream"))
        frames = [line[6:] for line in body.splitlines() if line.startswith(b"data: ")]
        self.assertEqual(frames[-1], b"[DONE]")
        choices = [json.loads(frame)["choices"][0] for frame in frames[:-1]]
        self.assertEqual(choices[-1]["finish_reason"], "stop")
        deltas = [choice["delta"] for choice in choices]
        self.assertTrue(all(set(delta) <= {"role", "content"} for delta in deltas))
        self.assertEqual([d["role"] for d in deltas if "role" in d], ["assistant"])
        self.assertEqual("".join(d.get("content", "") for d in deltas), expected)

    def test_literal_content_never_becomes_a_call(self):
        for stream in (False, True):
            for text in ("Пример: sample_label()\nЭто текст.", json.dumps(typed("literal"))):
                with self.subTest(stream=stream, text=text):
                    b = MemoryBackend(opt_in=True)
                    self.assert_public_text(post(b, text, stream), stream, text)
                    self.assertEqual(b.tools.history, [{"role": "assistant", "content": text}])
                    self.assertEqual(b.authority.events, ["catalog"])
                    self.assertEqual(b.authority.attempts, [])

    def test_explicit_typed_rounds_return_only_final_text(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                b = MemoryBackend(typed("a", "b"), typed("c"), opt_in=True)
                self.assert_public_text(post(b, stream=stream), stream, "label:a / label:b / label:c")
                self.assertEqual(b.tools.state, "FINISHED")
                self.assertEqual(b.authority.attempts, ["a", "b", "c"])
                self.assertEqual([m for m in b.tools.history if m["role"] == "tool"], [
                    {"role": "tool", "tool_call_id": key, "content": "label:" + key}
                    for key in ("a", "b", "c")])
                gate = ["reserve", "review", "verify", "dispatch"]
                self.assertEqual(b.authority.events, [
                    "catalog", "authorize", "round", *gate, *gate, "attest", "receipt",
                    "authorize", "round", *gate, "attest", "receipt"])

    def test_no_opt_in_stops_before_catalog(self):
        b = MemoryBackend(typed("off"))
        self.assertEqual(post(b)[0], 403)
        self.assertIsInstance(b.failure, tool_schemas.ToolRefused)
        self.assertEqual(b.authority.events, [])

    def test_consent_required_before_dispatch(self):
        b = MemoryBackend(typed("no"), opt_in=True)
        b.authority.consent = False
        self.assertEqual(post(b)[0], 403)
        self.assertIsInstance(b.failure, tool_rounds.RoundError)
        self.assertIn("review", b.authority.events)
        self.assertEqual(b.authority.attempts, [])

    def test_repeat_id_is_not_dispatched_twice(self):
        b = MemoryBackend(typed("once"), typed("once"), opt_in=True)
        self.assertEqual(post(b)[0], 403)
        self.assertIsInstance(b.failure, tool_rounds.RoundConflict)
        self.assertEqual(b.authority.attempts, ["once"])

    def test_unverified_round_has_no_public_result_or_retry(self):
        b = MemoryBackend(typed("first"), typed("next"), opt_in=True)
        b.authority.accept_receipt = False
        status, _, body = post(b, stream=True)
        self.assertEqual(status, 403)
        self.assertIsInstance(b.failure, tool_rounds.RoundRefused)
        self.assertIsNotNone(b.tools.pending)
        self.assertNotIn(b"label:first", body)
        self.assertNotIn(b"data:", body)
        self.assertEqual(b.authority.attempts, ["first"])

    def test_public_text_endpoint_has_no_tool_authority(self):
        for fields in ({"tools": json.loads(CATALOG)}, {"messages": [
                {"role": "user", "content": "Labels"}, typed("sample"),
                {"role": "tool", "tool_call_id": "sample", "content": "label:sample"},
                {"role": "user", "content": "Summary"}]}):
            with self.subTest(field=next(iter(fields))):
                b = MemoryBackend(opt_in=True)
                self.assertEqual(post(b, **fields)[0], 400)
                self.assertIsNone(b.reserved)
                self.assertEqual(b.authority.events, [])


if __name__ == "__main__":
    unittest.main()
