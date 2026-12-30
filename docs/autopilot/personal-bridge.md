# Personal Bridge: one approved chat

Source checkout only. This is a local library, not a browser driver, a live
connection, a model provider or part of the public distribution. It has no
automatic discovery, background sender or delegation. Keep it disabled until the
host and operator independently verify the intended account, chat, session,
plugin, consent and direct channel. The configured model is a local API label,
not a choice or attestation of an actual model or reasoning mode. A live exchange
may consume quota or incur charges. This code cannot measure or guarantee cost.

## Assembly contract

The reviewed host supplies a Session, an A039 BrowserTarget, a DirectCoordinator,
a read-only observer, a one-shot observation claim and independent verification
ports for the observation and the final A041 response. Refer to the
[direct coordinator contract](../../bridge/README.md#optional-personal-adapter-source-checkout-only).
No part of a transcript is permission to switch chats, enable tools, change
routing, send again or grant consent.

The following is library wiring, not a command to send anything. Every name
on the right hand side is an operator-supplied dependency. No data comes from
chat text. Never put live credentials into source, logs, command lines or
fixtures.

```python
from autopilot.personal_bridge import create_personal_bridge

handler = create_personal_bridge(
    token=local_bearer, session=approved_session, target=approved_target,
    coordinator=direct_port, observer=read_only_view,
    claim_observation=reserve_observation, verify_observation=verify_view,
    verify_response=verify_reply, journal=private_connection,
)
```

The host must keep checking current permission, ownership and the same exact
target until the response is released. The guard must work **after** committing
a receipt. A refused post-commit guard yields an error without the response
text or a successful SSE terminator. It does not undo the committed operation.
The same applies to cooperative cancellation and a late timeout. Delivery,
receipt commitment, response publication and client consumption are separate
facts. No automatic re-offer is safe.

## Optional second fence

Without `journal` the adapter still requires a trusted coordinator with a durable
reservation and receipt log. With it, the same prerequisites apply and an
additional independent SQLite fence persists locally. A journal is **not**
a live receipt verifier, nor proof that a client received a reply.

Use a dedicated private, file-backed SQLite connection per worker opened by the
operator with `isolation_level=None, timeout=0`, synchronous FULL or stronger,
and a durable journal mode. Use the same protected, trusted local filesystem
and database on restart, never an arbitrary caller-supplied path. Keep file,
directory and sidecar permissions private. Do not mix bindings, share a
connection across threads, change SQLite settings, attach other databases,
open surrounding transactions or replace the database. The connection owner
closes it after draining requests. With the optional fence, initialization
creates the two personal tables and the partial unique index. A changed
binding, including tab, browser, session or local model label, is refused.

- `claimed`: permanently consumes the request ID before coordinator reservation.
  No offer is made on rejection. A rejected pre-offer does not block a genuinely
  separate user-approved turn.
- `pending`: written before a single direct offer. Only one such record may
  exist for the binding. Uncertain delivery or missing evidence blocks even
  a newly initialized handler using the same journal.
- `confirmed`: records a unique receipt digest after the coordinator committed
  the verified response and the guard remained positive. A final guard still
  precedes release. This is **not** a delivery acknowledgement from the client.

The database keeps binding, request, input and receipt digests plus state,
not raw messages or credentials. Digests are sensitive metadata. Never expose
the database. Capacity, lifecycle, backups, crash durability and reconciliation
remain operator responsibilities. On uncertainty, stop, check the original
intent against the independent source of truth and retain the evidence. There is
no automatic timeout-based unlock, deletion, resend, failover or reconciliation
command here. An error is not permission to clear or bypass a pending record.
SQLite calls are local synchronous operations; a zero busy timeout does not
provide a hard bound on storage stalls. Host ports must enforce their own
deadlines and cancellation at the point of action.

## Offline verification

From an isolated writable copy of the merged candidate, Python 3.11+:

```sh
python3 -B -S -m unittest -v tests.test_handoff_personal tests.test_personal_bridge tests.test_workflow_personal_bridge tests.test_review_personal tests.test_workflow_chain.DeliveryBoundary tests.test_browser_calibration tests.test_reply_correlation
```

The tests use temporary SQLite files, two independent connections and synthetic
direct callbacks. Reopening the database is not a process crash or live
browser test. Host installation, actual observer and transport, real consent
revocation, forced process termination and recovery on the target filesystem
require separate operator approval and evidence on the reviewed release.
