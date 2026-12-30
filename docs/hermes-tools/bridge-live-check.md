# Verifying the Bridge / Hermes boundary

**Live status: NOT_RUN.** This is an acceptance worksheet, not an installer,
an authorization to contact a chat, a provider configuration, or evidence that
a Hermes adapter is installed. It does not certify a release.

## Reproducible local control

From an isolated, reviewed checkout containing the three revised components
and this test, run:

```sh
python3 -B -S -m unittest discover -s tests -p test_handoff_bridge_tools.py -v
```

Require **14 tests, zero skips, OK**, exit 0. No listener or real account is
required. Do not copy fixture markers into a running service. Missing
`stream_http` or `step_completion` is a missing prerequisite, not a pass.

[The test](../../tests/test_handoff_bridge_tools.py) uses the real local
`create_personal_bridge`, `create_bridge`, `HermesTools` and A039/A041/A049–052
checks. Browser observations, handoff, receipts, approvals, typed provider
turns, stream source and sink are **test doubles**. There is no live dispatch.
The synthetic source reports text to the public stream after a verified tool
round. It does not implement a production provider or prove network flushing.
The private continuation is checked independently; it is **never** posted to
either text-only Bridge endpoint.

## Prerequisites for a separate, operator-approved live trial

Use one frozen candidate. Record its full manifest digest, exact installed
Hermes and adapter versions, interpreter, target profile alias and UTC test
window. Never use a main profile or copy account material. Do not change
production settings. Check for these dependencies before starting:

- A disposable, explicitly approved chat with one pinned profile, browser,
  window, tab, chat, plugin, address and session. The active view must be idle
  with an empty composer. Require a reviewed direct coordinator, read-only
  observer, independent proof checkers and durable reservation/receipt journal.
- An approved, version-matched Hermes adapter with a draft-bound catalog,
  single-use approvals, independent completion/round verification, and
  durable ownership and reconciliation. The local protocol package and the
  MCP client setup do not provide this wiring.
- For transport checks, a separately reviewed local framing adapter,
  progressive source and receiving client with explicit cancellation, no
  retries, and independent timing of source, send and receive. The
  in-process handler is **not** a listener. No production transport is
  implied or enabled here.
- Explicit authorization of the target, scope, one disposable test fixture,
  operation count, spend limit and time limit. Do not infer the routed model
  from the local model label, or infer zero usage or cost. If cost or model
  cannot be independently established, mark them unknown.

If a prerequisite is absent, mark affected rows **NOT_RUN**, name the
missing dependency and stop that branch. Do not simulate approvals, replace
a provider, silently select another chat, or retry an uncertain operation.

## Trial matrix and pass conditions

Only a separately authorized operator may perform this section. Isolate
each scenario with fresh request and draft IDs. Record actual observed
state, not merely an HTTP code or assistant reply.

| Scope | Observation required for PASS |
| --- | --- |
| Personal text | Current approved binding at observation, offer, receipt and return. One authorized, inert prompt; one matching parent message; one committed final reply bound to the exact input and output digests. No other chat or fallback. |
| Personal guard | An idle preflight with the approved view unavailable produces no offer. Exercise the mid-commit state change only in the offline test; do not switch live chats during dispatch. A committed receipt is not a new delivery permit. |
| Public JSON | Controlled text exchange matches the session, request and local label. A literal example of a tool call remains text with zero tool actions. Tool authority must never originate in the public body. |
| Streaming | For an explicitly progressive backend, record first content at the receiver **before** the source finishes. Reassemble exact Unicode text, one stop and one terminal marker. Buffered framing alone is insufficient. Personal text-only mode must not pretend to be a progressive source. |
| Opt-in and denial | With tools off, no catalog or action. In a separate approved scope, deny a proposed change to the disposable sample. Confirm zero dispatches and unchanged fixture contents, not merely a refusal message. |
| Private tool turns | For a separately approved scratch write followed by a read, require the independent expected fixture digest, fresh IDs and permissions for each round, exactly one receipt per call, matching ordered tool IDs and a verified final response. Check the actual fixture independently. Private tool history never belongs in the public response. |
| Cancellation and restart | Use a safe held operation in the approved test fixture. Stop before further action, verify the journal and reconcile any uncertain outcome. Reopening the **same** protected journal must not reissue the operation. Do not replay a live action to test deduplication. No rollback is implied by cancellation. |

Record per row: PASS / FAIL / NOT_RUN / INCONCLUSIVE, UTC interval, build
digest, opaque local evidence references, observed counts, independent
witness and outstanding dependency. Keep raw proofs, private text, account
details, chat identifiers and fixture contents out of the report. An
unverified receipt, partial stream, timeout, lost sink or ambiguous delivery
is never success. Stop, preserve the original reservation for the operator
and reconcile before further work. Only after reconciliation disable the
test adapter and retire its disposable scope under the operator's policy.

See [Hermes Tools](README.md), [the earlier offline contract](bridge-check.md)
and [Bridge](../../bridge/README.md) for separate component boundaries.
