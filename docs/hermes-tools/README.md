# Hermes Tools

**Optional and off by default. Live status: NOT_RUN.** The local contracts describe how a trusted Hermes integration can exchange structured tool requests and results. Hermes remains responsible for tool access, confirmations and execution. [Autopilot](../autopilot/README.md) does not require Hermes. [Public Bridge](../public-bridge/README.md) does not enable tool execution.

## What a round looks like

Suppose a user approves reading a harmless fixture in an isolated test profile. The following is an **illustrative message**, not a command, built-in tool name or grant of access.

```json
{
  "role": "assistant",
  "tool_calls": [
    {
      "id": "call_demo_1",
      "type": "function",
      "function": {
        "name": "read_fixture",
        "arguments": "{\"path\":\"sample.txt\"}"
      }
    }
  ]
}
```

For this example the approved catalog would describe `read_fixture` as a function taking a closed object with exactly one required string, `path`, restricted to `sample.txt`. The example does not register that function. A compatible host must authenticate the catalog for this draft, assemble fragments before validation and check the call ID, function and arguments. Only Hermes can authorize the action. Plain text, file contents and model output never grant permission. On denial, cancellation or an ambiguous previous outcome, do not execute or replay the call. A permitted result can be correlated with the original call:

```json
{"role":"tool","tool_call_id":"call_demo_1","content":"sample data"}
```

The tool message is not itself proof of execution. A trusted adapter must reserve each session and call ID durably before dispatch, recheck consent and cancellation at use, then verify the receipt against that request. Further rounds require their own checks. Never treat a repeated call ID as a new authorization. This example does not exercise a real tool or prove compatibility with an installed Hermes version.

## Connect a reviewed adapter

The optional [HermesTools coordinator](../../autopilot/hermes_tools.py) combines the A049–A052 gates. It does not supply a client, a tool registry, credentials or an approval mechanism. Its constructor refuses to start without explicit opt-in and a complete trusted adapter. The example below is a wiring outline, **not** a command to activate Hermes. The names on the right must come from the approved test profile, never from assistant output.

```python
from autopilot.hermes_tools import HermesTools

session = HermesTools(
    enabled=True, host=reviewed_adapter, session_id=active_session,
    request_id=fresh_request, draft_id=active_draft,
    catalog=catalog_bytes, catalog_draft_id=signed_draft,
    signature=catalog_signature, verifier=catalog_verifier, timeout_ms=1000,
)
block = session.step(verified_assistant_message)
```

For a fragmented tool turn, use `session.step_stream(authenticated_frames, response_id=expected_response)` **instead of** `step` for that turn. Supply authenticated, sequenced SSE data values through the stream adapter. It must bind the response to this draft and request, enforce deadlines and observe cancellation. A missing terminal marker closes the request without dispatch. Ordinary text belongs in `step`.

The host must approve and durably reserve the round, then reserve each session and call ID exactly once. It must authenticate every decision, recheck consent and cancellation at use, attest the ordered results and verify the receipt. Each result must fit a 65,536-byte UTF-8 tool message. The default budget is four tool rounds and 32 calls total. Only return a verified transcript block to the next turn. Keep arguments, replies and history private.

Call `session.cancel()` to stop further local callbacks. It cannot undo an operation already handed to Hermes. A failed round is not an atomic rollback: earlier calls may have taken effect. Stop, preserve any pending binding and reconcile it with the host's journal. Never resubmit the same call, invent a signature or continue on an unconfirmed outcome.

## Private Chat Completions wire format (offline)

For the non-streaming function-call path, start with the explicitly enabled
session above **before** its first turn. The trusted adapter may obtain a UTF-8
request body and later submit a verified response. Neither method sends data.

```python
request_bytes = session.encode_request(model=private_label, user_text=approved_turn)
# At the private adapter boundary only, after independently binding this reply:
block = session.step_completion(
    response_bytes, response_id=expected_id, proof=detached_proof,
    verifier=reviewed_completion_verifier,
)
```

- **Binding.** The verifier must implement
  `verify_completion(*, session_id, request_id, draft_id, round_number, response_id, payload, proof)`.
  It must authenticate the exact response bytes, expected originating chat,
  active draft, request and one-based turn against the host's own records,
  enforce deadlines and cancellation, and return literal `True` only on a
  fresh match. The expected ID and proof are independently supplied host
  metadata, not trusted fields in the completion. Authentication alone does
  not grant permission to execute a call. A label, including the response's
  `model`, proves neither model identity nor billing. Live usage can incur costs.
- **Request.** One pinned user text (up to 65,536 UTF-8 bytes), a fixed label,
  the verified catalog and this session's own canonical transcript only.
  No external history injection. Call the encoder again with the same arguments
  after each accepted tool round; the verified assistant and ordered
  `role=tool` replies are appended automatically. It requests `tool_choice=none`
  once the local call or round budget is exhausted. The body is private: never
  publish it or post it to the text-only public Bridge. Limit: 8 MiB.
- **Reply.** A UTF-8 `chat.completion` object (up to 2 MiB), exactly one choice
  at index zero, `finish_reason=tool_calls` with typed function calls or
  `finish_reason=stop` with ordinary nonempty assistant text. Empty SDK metadata
  such as `refusal=null` does not trigger a call. No legacy function dispatch,
  incomplete completions, unsupported choices or unverified receipts. A malformed
  or unverified envelope closes the local request. Never replay a failed turn.
- **Continue only while READY.** A successful call returns the verified block,
  not a remote delivery confirmation. Never infer successful execution or
  permission from assistant text, tool names or the JSON envelope. Stop on
  FINISHED; preserve pending intent and reconcile any uncertain outcome.
  The existing authenticated SSE path remains separate via `step_stream`.

Offline regression from a merged source checkout:
`python3 -B -S -m unittest -v tests.test_handoff_hermes`. These tests use no
network, real tool, profile or live provider and do not certify a Hermes runtime.

## Install or enable only for a separately approved test

The A049–A052 contracts are part of the reviewed source checkout. There is **no verified live Hermes installer or activation command** in this candidate. The launcher neither installs Hermes nor edits a profile. [MCP client configuration](../integrations.md) is a different interface and cannot establish support for structured tool calls.

1. Obtain separate approval for Hermes Tools and a reviewed adapter for the exact installed version. If either is missing, leave the integration disabled.
2. Follow that adapter's version-specific setup only in a new disposable profile with no real accounts, existing queues or production permissions. Keep a clean copy of its configuration. Grant access only to a disposable fixture directory. Never attach the main Hermes profile or the original project.
3. Before considering live use, require evidence of an allowed temporary write and read, a denied operation with **no write**, cancellation, duplicate prevention and a second round. Check the actual files as well as messages. An unknown outcome must be reconciled against the original reservation before any further work. A local fixture is not a live permission test.

## Disable and remove

If you only reviewed the source, nothing was installed in Hermes. For a separately configured test, stop the test session and reconcile pending calls first. Disable the adapter in that test profile, remove only its added settings and grants, and restore the clean test configuration. Review any retained evidence and discard the isolated fixtures when approved. Do not change the main profile, running queues or unrelated integrations. Hermes Tools needs its own release decision independent of Bridge.
