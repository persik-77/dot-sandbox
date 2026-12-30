# Watcher ISSUE receiver: R5 time windows and confirmation

`ReceiverHost` is a local receiver for approved task issuances.
**No chat transport is included.** Neither the plan, the receiver binding
nor an `outbox` entry alone authorizes issuance. Without a verified
port, reliable state persistence and independent proof of acceptance,
keep the system paused.

## Before issuing the first task

- Follow the requirements in [INSTALL.md](INSTALL.md) and the [R3 plan](PLAN.integration.md).
  The operator verifies the exact plan, journal and v3 queue with `routes` and separate
  `approvals` for `syntax-utf8-v1`. If `next_id = null`, nothing is issued after PASS.
- `ReceiverHost(config_path, db_path, transport)` takes **two files**:
  a private JSON configuration and a separate SQLite database for the receiver. Use
  absolute physical paths (`pathlib.Path`), trusted parents, a directory with mode
  0700, mode 0600 files owned by the process owner with no links, and a local filesystem with locking
  and reliable fsync. Keep them separate from the code, plan, queue, journal
  and watched roots. Do not replace files while the process is running.
- A **new** registry requires the `receiver_host.RECEIVER_DDL` schema (v2).
  This is not `coordinator.COORDINATOR_DDL` (v3). A restart requires the original
  plan, bindings, journal and both databases. Support for the old v1 configuration does not imply
  compatibility with the old database. If the schema differs or data is lost or rolled back,
  block access. There is no automatic migration. Switching schemas requires
  a separately approved plan that preserves all retry restrictions.
- In a trusted application, pass the receiver directly as a
  `ReceiverHost` object in the `receiver` parameter of `runner.run`. Use
  a single `watcher.*` import namespace. Checks verify exact types, not
  just object fields. An arbitrary callback wrapper does not automatically
  get the R5 time budget or recovery capability. Do not substitute
  a stub if receiver creation fails. The CLI does not connect the receiver.
- Exclusive control of the delivery context and port resources is required.
  The standard R5 setup requires one additional worker thread for waiting
  alongside the calling thread. Test threads and locks on disposable data.
  The error `RuntimeError: can't start new thread` may leave an `outbox` entry without
  `INTENT` or ACK. It does not authorize lifting restrictions or reissuing the task.

## Configuration and time limits

The example deliberately has **no routes**. Check against the [template](receiver_host.json)
and [local schema](receiver_host.schema.json). Neither the example nor the schema
replaces the constructor, plan and approval checks.

```json
{
  "version": 2,
  "ready_timeout_ms": 15000,
  "send_timeout_ms": 15000,
  "confirm_timeout_ms": 15000,
  "lanes": [],
  "mapping": []
}
```

Use UTF-8, at most 64 KiB, with no extra or duplicate keys. All fields
are required. In v2, each of the three windows must be **an integer from 1 to 30000 ms**.
A string, `true`, a fraction, zero, a negative value, a value above the
limit or an omitted field is invalid. There are no implicit timeouts.

| Field | What must finish within the window |
| --- | --- |
| `ready_timeout_ms` | Record the intent and verify readiness and bindings before handing off to `send`. |
| `send_timeout_ms` | Make one `send` attempt, return proof or a known identifier and record the result. |
| `confirm_timeout_ms` | Check deferred delivery separately. The interval between passes counts too. |

For a direct `ReceiverHost`, the total ISSUE window cannot exceed either the sum of the budgets or
90 s. Task, approval and binding deadlines and the time left in `task.timeout` since
the first START may shorten this window. Pausing or restarting does not
extend it. In the example, the total is 45 s, but `send` gets only 15 s.
Reentrancy must not change the phase or extend the deadline. Allow extra time
for thread scheduling and SQLite commits.

The schema describes v2. Legacy `version: 1` is accepted only in synchronous
mode: two positive integer budgets totaling at most 1500 ms,
with no third field. Increasing `send_timeout_ms` in v1 does not enable R5.

### What binds a request to its destination

`runner.load_plan(plan_path)` returns `roots, tasks, journal, directory`.
For each separately approved `(root, slot)` pair, use the original `task`:
`task_hash = coordinator.approval_id(task)`, `author = task.author` and
`next_id = task.next_id`. `coordinator.Request` contains only `key, kind,
task_hash, author, code, next_id, digest`. Matching the author and `next_id`
is not enough: the hash binds the source and the full task definition.

- R3 watches roots `3`, `4`, `9`; `roots["1"]` remains `null`.
  The destination lane (string `"1"`, `"3"`, `"4"` or `"9"`) is set
  independently. Lane `"1"` does not unlock root 1.
- `lanes`: up to four entries with `dot, window, chat_title, plugin`.
  Both `dot` and the `(window, chat_title)` pair must be unique. Do not infer the destination from
  the slot number, author, folder name or Dot's reply.
- `mapping`: up to 128 entries with `task_hash, author, next_id, dot, folder,
  title, expires`. Each refers to one declared `dot`. The following must be unique:
  `task_hash` (64 lowercase hex digits), `next_id` and the `(dot, folder)` pair.
  `expires` is an integer Unix timestamp in UTC seconds, an exclusive cutoff no later than
  `min(task.deadline, approvals.expires)`. The request does not contain these deadlines.
  A change to the plan or approval requires a new check, not a new send.
- `folder` is a logical name, `AP100/<project>/<slot>`, not a host path.
  The slot is 1–6; the project name is 1–64 characters long, using Latin letters, digits, `_` and `-`,
  and starts with a letter or digit. Lab names are excluded. `title`, `next_id`
  and `folder` must be approved as public data. Format
  validation cannot detect a secret that looks like ordinary text.

The message uses only these fields. English translation of the fixed Russian wire format:

```text
Task job-2: Demo job
Folder: AP100/demo/2
```

Submission text and `REPORT.md` do not specify commands, modules, addresses, arguments,
the next task description or permissions.

## Trusted port contract

1. `readiness(lane: Lane) -> Readiness` returns an independent observation,
   not a copy of the settings. Verify `dot, window, chat_title, plugin` and the exact
   boolean values `input_empty=True, has_draft=False, busy=False`. Any mismatch,
   unknown state, busy chat, nonempty field or someone else's draft
   means refusal **before sending**. Do not clear anyone else's input or change the recipient.
2. `send(lane: Lane, text: str)` must, at the very moment of the action,
   atomically recheck the same context, readiness and authorization for this
   issuance. Do not connect the port without this guarantee. Do not alter the text,
   queue the send or allow hidden retries.
   There are two possible positive results:
   - `Delivery(True, message_id, None)` proves receipt of this exact text
     in the agreed context. A UI action alone, the text disappearing
     or local queuing is not enough.
   - `Pending(message_id)` is v2 only. The one permitted send has already occurred
     and a stable identifier is known, but proof will be verified
     separately. This is **not an ACK**. Do not report a timeout or unknown outcome
     as `Pending`.
3. `confirm(request, lane, text, message_id)` is a single, separate
   **read-only** operation, with no `send` or context change. The port must
   independently verify the destination, exact text and identifier. Only
   then may it return `Confirmation(request, message_id)` with the same full
   request and identifier. Echoing the arguments is not proof.
   If there is no confirmation, return `None`. There is no further polling.

A unique `message_id` is required and must fully match
`[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,127}`. A timeout or revocation of
approval does not cancel an action in progress. The port itself must enforce deadlines,
never start an action late and prevent overlap with the previous action.
If in doubt, use HOLD without calling `send` again.

## Reading state and investigating HOLD

1. After PASS and approval verification, the coordinator commits the `outbox` entry.
   Before `readiness`, the receiver records the state in `intents` as `INTENT`.
   Even a failed readiness check may leave such a row. The `request_key`,
   `task_hash` and `next_id` guard against retries.
2. Synchronous proof allows a transition from `INTENT` to `CONFIRMED`.
   For a deferred result, the receiver first saves `PENDING`,
   `message_id`, `confirm_by` (Unix seconds, UTC) and `confirm_cutoff`
   (monotonic cutoff). Both cutoffs are calculated from the time the receiver gets
   `Pending`, not from the start of the next pass.
   At this point the coordinator has no receipt. The first pass returns
   `HOLD / DISPATCH_PENDING` with the ISSUE key.
3. On the next pass, even after a restart, only the delivery check
   resumes under the original key. It is bound to the exact implementation of
   `Runner.dispatch` and its internal `_coordinator` in this version,
   not to an arbitrary callback. The data must be unchanged,
   approval must still be valid and time must remain. Before calling `confirm`,
   the receiver commits `CHECKING`. If it crashes at this point, there is no further
   call. An expired `PENDING` cannot resume. A new call to
   `issue` instead of recovery is prohibited. `SQLiteCoordinator.pending`
   only checks for a matching state; `reconcile` requests
   proof. Calling the port directly is no substitute for the coordinator.
4. Only a timely commit of `CONFIRMED` and an exact
   `coordinator.Ack(request, "ACCEPTED")` allow a single row to be written to
   `receipts`. This receipt indicates acceptance, not completion of the next
   task. Losing the ACK may leave `CONFIRMED` without a receipt.
5. If confirmation is unreliable, the check was interrupted, approval was revoked
   or the deadline expired, do not treat the request as accepted. The v3 queue triggers
   set `issue_windows.revoked=1` for the reserved issuance
   when its route or approval is inserted, changed or deleted.
   Restoring the row does not restore eligibility for an ACK.
   On `DISPATCH_UNCERTAIN`, do not start a new issuance. The receiver does not
   forward `SIGNAL`: the final HOLD key may refer to it
   rather than ISSUE. Cross-check
   `task_hash`, the full request and `request_key` across both databases and the journal.

Recovery is designed for a new process **on the same host** with no change to
the clock base. The binding covers every byte of the configuration, both databases and
the original issuance window. Do not change even the JSON formatting between phases.
The original UTC and monotonic clock cutoffs are checked. After
an OS reboot, host change or data rollback, or if you doubt the clocks, do not
try to resume on your own.

Block new issuances and preserve the journal, both databases and their sidecar files.
Reconcile `outbox`, `issue_windows`, `receipts`, `intents` and independent
proof.
Do not clear rows, change the key, recreate the databases or send
again. The operator resolves any uncertainty.

## Acceptance without external delivery

From the parent of `watcher/` in a disposable copy of the full release:

```text
python3 -E -S -B -m unittest discover -s watcher/tests -p 'test_receiver*.py' -v
```

Expect 48 receiver tests: 22 existing and 26 new. To measure latency
separately: `python3 -E -S -B -m watcher.tests.test_receiver_delivery_e2e -v`.

`test_receiver_delivery_e2e.py` uses the real `runner.run`, controller,
journal and two SQLite databases. Byte verification and transport are mocked.
The synchronous `send` delay is 5.2 s on the monotonic clock.
Objects are recreated between phases, but the journal and both databases persist.
The tests verify exact binding, no premature receipt,
a pause between phases, exactly one acceptance and rejection of a mismatched `digest`.
This simulates a restart within a single process;
it does not test an OS crash, worker isolation or live delivery.
