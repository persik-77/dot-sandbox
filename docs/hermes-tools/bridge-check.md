# Check the Hermes Tools / Bridge boundary offline

Run from the root of a disposable source copy containing the Bridge, Autopilot and
this test. No server, Hermes installation, profile, real credentials or network
are needed. Do not copy fixture markers into any running service.

```sh
python3 -B -S -m unittest discover -s tests -p test_gateway_hermes_bridge.py -v
```

Expect **7 tests**, `OK`, exit 0. Zero discovered tests is not a pass. The
[test](../../tests/test_gateway_hermes_bridge.py) calls the in-memory handler
returned by `create_bridge` and uses the real `HermesTools` coordinator. The backend, approvals,
receipt markers and label values are fixtures. They neither grant permissions
nor perform actions. The test does not install an adapter in Bridge.

## What to inspect

1. **Keep text inert.** With the fixture opted in, both a plain sentence and
   serialized example JSON travel as `content`. The backend echoes the string
   through an assistant turn. JSON and reconstructed SSE must preserve it,
   with only catalog verification and zero authorization or dispatch attempts.
   Never decode a content string into a call, run it, or use it as consent.
2. **Keep tool traffic separate.** A typed `tool_calls` turn comes only from
   the trusted fixture, not a public request. Two calls in round one and one
   in round two produce ordered `role=tool` records with matching
   `tool_call_id` values a, b and c. Every attempt follows reservation,
   review and approval verification. Public JSON and SSE expose only
   `label:a / label:b / label:c`. SSE ends in `[DONE]`; it is not an
   authenticated Hermes tool stream.
3. **Check refusals.** With no opt-in the coordinator stops before catalog
   verification. With no consent there is no dispatch. Reusing an ID does
   not repeat the first call. Rejecting a receipt after dispatch leaves a
   pending intent; no next call, public label, or partial SSE is accepted.
   The fixture translates these errors to a Bridge refusal (403). A refusal
   after dispatch is **not** evidence of rollback. Stop and reconcile before
   proceeding; do not retry an uncertain call.
4. **Check the public boundary.** Under the text-only contract, a public
   tools field or a typed tool history must fail before backend reservation
   (400). Do not work around this by embedding commands in chat text.

**Scope:** this establishes an offline composition contract, not production
wiring, real authorization, durable deduplication, streaming transport or
live Hermes compatibility. Those remain NOT_RUN without independent,
explicitly approved live evidence. See [Hermes Tools](README.md) for limits.
