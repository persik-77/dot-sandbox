# G3 pilot: accepting one verifiable result

**HOLD pending a separate owner decision.** An offline test does not authorize a live run.
It tests component interaction, not the availability of an external worker.
Without an approved coordinator, independent verification or evidence
from the journal, the pilot stays paused.

## What you can check without a live session

In a verified disposable copy of the assembled tree, from the project root:

```sh
python3 -B -m unittest discover -s tests -p test_workflow_chain.py -v
```

Acceptance criterion for this check: 8/8, no skips. The test uses the CLI in the same
process, temporary SQLite, runtime, personal Bridge, A034, verification and
export revalidation. Requests go to the handler as bytes, without a
socket. Fixtures supply observations, signatures, the worker, measurements, the reference check and
reapplication of two known one-line patches.
The test itself coordinates the steps. Reopening SQLite and replacing the
handler while retaining the registry in memory do not prove recovery
after process termination.

## Before approval: all items required

- The owner separately approved one harmless example, scope of changes,
  target conversation, time and resource limits, and the person responsible for stopping.
  Approval does not cover retries, another conversation or the next task.
- Overall offline acceptance is complete for the exact build. Source file hash
  differences and all exceptions have been independently reviewed. References and existing
  tests are unchanged. Unverified exceptions do not count as success.
- The example is isolated and contains no private data. The original snapshot and
  control checks are write-protected. The only permitted change is to
  `value.txt`, from `3` to `4`, preserving the trailing newline.
- Confirm a separate trusted coordinator, an unambiguous conversation
  binding, a single owner, durable tracking of intents and receipts,
  the ability to stop and independent journal access after restart.
  An in-memory test registry substitutes for none of these.

## Manual acceptance based on evidence

The operator reviews evidence already collected. Do not repeat anything to
obtain missing confirmation.

| Stage | What must match | When to stop |
| --- | --- | --- |
| Task creation | One task ID, approved project, source version, plan, scope and limits. | `NEEDS_INPUT`, unclear permission or version mismatch. `CREATED` means creation only. |
| Attempt | One recorded `INTENT`, one budget reservation and one request ID per attempt; the hash of the exact input bytes matches. | Unresolved prior intent, lost ownership, unverified measurement, retry or destination change. |
| Response | The final response belongs to the same conversation, message, task, stage, attempt and request. Exactly one confirmed receipt exists. | Cancellation, timeout, unrelated or rejected response. In particular, rejection for invalid content must not leave a success receipt. |
| Collection | Writes have stopped and the snapshot is frozen. The hash of the patch bytes from the permitted artifact matches the journal binding. | No proof that writes stopped, hash mismatch or another path appeared. Neither the A041 envelope hash nor the A034 manifest hash replaces the patch hash. |
| Verification | All required cases passed on the candidate and on clean reapplication; the case set, count and names matched, with no skips. | Any status other than `PASSED`. On `FAILED`, only a documented return for correction within a separately authorized attempt is allowed. |
| Outcome | `changes.patch`, `tests.log` and `result.json` were rechecked together against the current binding and an unrevoked attempt. | Corruption, expired binding, cancellation or inconsistent result. CLI code 0, response 200, ACK and `VERIFYING` do not mean task completion. |

If the outcome is uncertain, keep the original identifiers and reservation,
do not clear the journal, retry the request or change routes. A decision
requires independent reconciliation. A second task requires its own
decision and fresh identifiers. A busy conversation owned by someone else remains unavailable even after
handler replacement.

## Decision record

Record the build version, UTC time, anonymized IDs and hashes, counts of intents
and receipts, both check results, journal state and the responsible person's decision.
Do not attach conversation content, secrets or the private database.

- **PASS for the example**: all items confirmed for a single version and attempt.
  This does not authorize publication, merging changes or continuing the queue.
- **HOLD**: at least one fact is missing. Separately mark unperformed checks
  as `NOT_RUN` and inaccessible evidence as `UNAVAILABLE`.
- **FAIL**: confirmed duplicate, mixed conversations, false receipt,
  source modification or result mismatch.

Resilience after an actual restart, cross-process races, actual
ownership and permissions, live response authenticity, worker isolation
and autonomous progression to the next task require separate acceptance.
