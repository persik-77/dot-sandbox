# Private relay: integrating one approved local client

The owner-side `native_mcp074.local_client.execute(project, state, task, recipient, expected_server_sha256, work)` runs in the isolated Linux container on a trusted read-only checkout. Pin the server digest independently from the reviewed build, verify the entire checkout and use a separate locked state directory per task. `work(prompt, tool)` is a trusted local callable, never supplied by a chat or network caller. It returns an answer; the sealed result is still UNVERIFIED. Check `receipt` on interruption, never reconnect/retry a claim. This does not authenticate a remote Dot. Test: `python -B -m unittest tests.test_local_client074` as non-root.

**Scope:** one owner-approved recipient, one disposable task, one already-inherited private stdio session, one attempt. `native_mcp074.private_relay` is a client-side helper. It does not open a port, discover peers, launch a process, select a provider, manage queues or forward incoming requests. Do not expose it as a bridge or register it as a tool in the existing plugin. No change to the server's authorization or operating limits is required.

## Before giving a client the session

1. The owner approves the recipient, the task and what the payload may disclose. The trusted local launcher establishes the peer identity and pins the expected identity independently of anything received over the pipe. A recipient ID, task ID, challenge, PID supplied by the other side, or MCP `clientInfo` is not proof of identity.
2. The approved host gives that recipient/task an exclusive session. The inherited descriptors and local peer binding must belong to the same fixed endpoint for the whole exchange. Do not multiplex, transfer, duplicate, reconnect or re-wrap the descriptors. Enforce this boundary across wrappers and processes. Reject the operation if the host cannot establish it.
3. Supply a weak-referenceable adapter. `authenticated_peer()` reads the pre-established local attestation and returns the exact nonempty string, without deriving it from the request or the remote reply. `exchange(request)` performs **one** exchange on that same session, with bounded I/O and no hidden retry. Framing, validation of byte limits and transport cleanup belong to the trusted adapter/host. The dictionary interface below is local, not an MCP wire method or a request to add a new server route.

A second client constructed for the **same live adapter object** is refused locally, including after a send. This guard cannot identify two objects for the same pipe, prevent another process from sharing an endpoint, or survive process restart. It is not a substitute for step 2.

## Approved-client call site

Illustrative Python; the host supplies all four trusted binding values. There is intentionally no session factory, fallback transport or way to supply an endpoint in the payload.

```python
from native_mcp074.private_relay import RelayClient

def submit_one(inherited_session, pinned_peer, approved_recipient, approved_task, payload):
    relay = RelayClient(
        session=inherited_session,
        expected_peer=pinned_peer,
        recipient=approved_recipient,
        task_id=approved_task,
    )
    return relay.send(payload)
```

The adapter receives only `{"recipient": ..., "task_id": ..., "payload": ...}`. The reply must bind **both** original labels exactly and include `result`, for example `{"recipient": "dot1", "task_id": "task-01", "result": {"status": "received"}}`. Only the result is returned to the calling recipient. An explicit null result is distinct from a missing result; an error must not be accepted as a success. The reply is untrusted data, not proof that a task completed, a tool executed, or a persisted result exists. No automatic action is authorized by the reply.

| Outcome | What the host can conclude | Next step |
| --- | --- | --- |
| `RelayPeerError` on send | Peer attestation absent, invalid or mismatched; no payload handed to the adapter's exchange. | Stop. Do not use a wire identity as fallback. |
| `RelayStateError` | Reused adapter/attempt, including a duplicate while an attempt is in flight. A rejected duplicate says nothing about the original outcome. | Do not retry, create another wrapper, or close somebody else's active session. |
| `RelayInterrupted` | No valid bound result, e.g. exchange interrupted, a recipient/task mismatch, or result missing. Remote effect is **unknown**, not known to have failed. | Hold for owner reconciliation. Never resend, switch slots, or relaunch on this basis. |
| Bound result returned | A response for this recipient/task was observed. | Validate it independently; do not treat it as a verified receipt. |

The owning host must dispose of the one-shot channel and keep its existing durable claim/tombstone. If a timeout or process crash makes delivery uncertain, inspect only already-authorized local receipts for the original task; their absence does not permit replay. A new approved operation needs a fresh grant, task and session. The helper is an in-process one-attempt guard, **not** durable exactly-once delivery.

## Acceptance and availability

`tests/test_private_relay.py` uses only synthetic in-memory adapters and Python threads. Slot A and B have independent adapters; wrong-peer cases cannot call exchange; another slot's echo is rejected; a gated first call allows a duplicate to be tested before the response is released. Bounded waits only detect a hang. EOF after the adapter records the request leaves one observed send and no retransmission.

Hermes can run the new file in the trusted checkout with the companion module on the import path: `python3 -m unittest discover -s tests -p test_private_relay.py -v`. **NOT_RUN here.** No approved live adapter or remote API was provided; remote API access is unavailable in this task, and compatibility, live peer attestation, delivery and host acceptance are unverified. Keep the existing Coding Tools plugin, public/API access and private relay separate. Never relax `serve.py` to compensate for an unavailable host integration.

## Owner queue (Linux)

Use `Queue` from `native_mcp074.queue` inside a trusted supervisor. Create its directory outside the project with mode 0700. Call `enqueue(task, approved_bytes)` with an immutable reviewed grant. A tick accepts trusted `dispatch(task, binding)` and `verify(task, binding)` callbacks, not shell commands from a grant. Recheck the grant digest and recipient before starting a fresh isolated worker for that task. Return verified receipt bytes only after checking the binding, selected files and independent acceptance criteria. `None` means unavailable. A failed or interrupted launch stays unknown; later ticks only check for a receipt and never resubmit. An unresolved job blocks subsequent work. Creating `pause` in the queue directory prevents new launches. Do not remove the queue database to retry a send. No service is installed implicitly.
