# Watcher setup and acceptance: integration plan, R5 receiver

This package does not install a service, grant permissions or include
a transport for a live chat. Both templates are **inactive**. An entry in
`outbox` is only a reservation. Confirming issuance requires
a separate `receipts` entry for the same request.

## 1. Verify the package before granting approval

The full test suite requires CPython 3.10+ on Linux x86-64,
the standard `sqlite3` module with `PRAGMA trusted_schema`, `fcntl`, `ctypes`,
`resource`, seccomp support, working threads, local locks and
reliable fsync. No network client, bot, Docker or online packages are needed.

In a disposable **clean copy**, verify all files from a single release:

- `watcher/controller.py`, `watcher/runner.py`, `watcher/coordinator/__init__.py`
  and `watcher/receiver_host.py`;
- templates and schemas `plan.integration*.json`, `receiver_host*.json`,
  [plan description](PLAN.integration.md), [receiver contract](RECEIVER.md);
- `watcher/test_acceptance_acceptance.py`, `watcher/test_acceptance_failures.py` and the full
  `watcher/tests/` suite, including the earlier queue and receiver tests.

Do not copy live data or entire submission directories. Do not mix versions.
R5 specifically requires the standard pairing of `Runner.dispatch` with the
`SQLiteCoordinator` instance in `Runner._coordinator`. This is an internal dependency
of this package, not a general-purpose recovery interface for arbitrary
functions. The old `RUNNER.md` does not describe this protocol.

Run only from the parent of `watcher/` in the verified disposable copy:

```text
python3 -E -S -B -m unittest -v watcher.test_acceptance_acceptance watcher.test_acceptance_failures
python3 -E -S -B -m unittest discover -s watcher/tests -p 'test_*.py' -v
```

Check the test counts: 27 in the first suite and 61 in the second. All tests
must pass with no errors, failures or skips. The four R3 Acceptance scenarios
use temporary roots 3, 4 and 9; byte verification and acceptance are simulated.
Some R3 Failures tests run an isolated syntax check
on synthetic data. R5 tests cover timeout boundaries, reentrancy
during a send, a busy chat, a draft, approval revocation, a crash, a late
receipt and the absence of retries after a restart.
`test_receiver_delivery_e2e.py` includes a real 5.2-second pause inside a mock
`send`. Passing this test does not prove that the external port works or the chat
received the message. If isolation, locks or threads are unavailable, do not weaken
the safeguards or consider acceptance complete.

## 2. Verify the plan and data separation

The operator, code, parent directories, clocks and process owner
are trusted. The verified release is read-only. Control data,
the journal, queue and receiver registry are stored separately, outside the watched
roots. Use absolute physical paths, private directories with mode 0700 and
regular files owned by the process owner with mode 0600 and no links. Submission authors have no
write access to controls or history. SQLite tables do not isolate permissions.

1. Without authorization, processing stays paused. The empty
   `watcher/plan.integration.json` is not a working plan. Validate a private
   copy against the [description](PLAN.integration.md),
   the [schema](plan.integration.schema.json) and with `runner.load_plan`.
   The `journal` and `coordinator` fields refer to directories.
2. `run_id` must be exactly `integration`. `roots["1"]` is always `null`. No
   path to Lab is allowed. Roots 3, 4 and 9 are distinct physical paths **above** `AP100`.
   The root, journal and queue paths must not overlap. The destination lane does not
   grant access to the root of the same name.
3. Each active root needs at least one approved task. Each
   `(root, slot)` pair is unique; `slot` is an integer from 1 to 6. Slot 1 in an authorized
   root is not root 1. Check the author against the trusted registry, along with the exact
   `expected` manifest relative to `files/` (`watcher/…` only), `cards`,
   `deadline` (Unix seconds, UTC), `timeout` (seconds since the first observation of
   START) and a unique `next_id` or `null` to finish without issuing another task.
   Never derive these values from submission reports or files.

## 3. Verify state and permissions

| Store | Required setup for a **new** series |
| --- | --- |
| Journal | One approved set of roots and tasks, initialized once via `controller.initialize_journal`. |
| Queue | File `coordinator.sqlite3` in the plan's `coordinator` directory, exactly `coordinator.COORDINATOR_DDL`, `user_version=3`. |
| Receiver | Separate `db_path` file, exactly `receiver_host.RECEIVER_DDL`, `user_version=2`; separate `config_path` file. |

Watcher does not create missing databases, change the schema version or perform
automatic migrations. A legacy v2 queue or v1 registry requires a separate
approved migration plan that preserves history and all retry restrictions.
Simply changing `user_version`, starting with an empty database or restoring an old journal
is not acceptable. Stop if setup is incomplete or data has been lost.
A normal restart retains **the same** journal, queue, registry
and bindings; nothing is reinitialized. Recovery is allowed only
on the same trusted host with unchanged monotonic and UTC clock bases.
An OS reboot, database move or doubts about the clocks require separate verification.

For each approved `task`, verify `token = coordinator.approval_id(task)`.

- `routes(task_hash, author)` must contain the exact pair `(token, task.author)`.
  SIGNAL also requires a route, but the route alone does not authorize verification or ISSUE.
- A separate `approvals(task_hash, profile, next_id, expires)` entry must
  match `token`, `syntax-utf8-v1`, `task.next_id` and the agreed
  integer Unix UTC cutoff. Verification without issuing a subsequent task
  requires approval with SQL NULL in `next_id`. Both the task deadline and the approval
  expiry apply. Do not automatically approve the entire plan. Test fixture data and permissions
  must never appear in the live database.
- Queue schema v3 preserves the original issuance limits in `issue_windows`.
  Inserting, updating or deleting the relevant route or approval
  marks the reserved issuance as revoked. Do not remove the triggers.
  Restoring a row must not turn an old issuance into a new one.

## 4. Verify the receiver and observed events

The [R5 receiver](RECEIVER.md) accepts only an explicitly supplied trusted
port. Never take launch commands, transport modules, arguments or arbitrary
message text from the submission, plan or configuration. The action is prohibited
unless you independently verify the window, chat, plugin, available context and an empty
input field with no one else's draft. `SIGNAL` does not authorize
issuance; this receiver does not forward it.

In the `version: 2` configuration, explicitly set `ready_timeout_ms`, `send_timeout_ms`
and `confirm_timeout_ms` to integers from 1 to 30000 ms each. The empty `lanes`
and `mapping` in the [template](receiver_host.json) define no routes.
The direct receiver's ACK timeout accounts for these budgets. Allow time
for SQLite and the delay before the next check. Increasing the budget does not
extend approval or fix an expired deadline.

**The CLI does not connect the receiver.** Setting `once=True` in `runner.run`
limits processing to one pass but does not make it a dry run: a request may be
irreversibly registered. Authorization is read from the private
`RUN.state` next to the plan: exactly `RUN` followed by one LF. A missing file,
any other content or an access error means pause. Pausing does not cancel an action
already in progress or reset timers.

Only `AP100/integration/<slot>/out/` is read in each active root.
First comes `START.txt` with an ASCII number, then the exact `files/` set,
the agreed `cards/` (if any), a nonempty `REPORT.md` and finally
`DONE.txt` on success or `BLOCKED.txt` instead. Do not change the tree
after the terminal marker. DONE allows no traces of checks or extra files.

The `syntax-utf8-v1` profile allows up to 256 files and 2 MiB of content
in `files/` in total. Snapshot binding and SHA-256 are verified; `.py` files are
compiled without execution, `.json` files are parsed and `.md`, `.txt`, `.diff`,
`.patch` files are checked for UTF-8 text. Files in `cards/` are not sent to the verifier.
Submission tests are not run and patches are not applied.

JSON events are distinguished by `root` and `slot`. Exit code 0 means all tasks are
DONE, 2 means an error or HOLD/FAIL/BLOCKED, and 3 means an incomplete one-shot
pass with none of those states. R5 special case: `HOLD / DISPATCH_PENDING`
means neither success nor permission to resend. The only possible next
step is to check the known `message_id` under the same key on the next
pass while `confirm_by` and `confirm_cutoff` still allow it. The `runner.run` loop
may exit if the other tasks are also in terminal states.
No background service performs this check.

## 5. On failure or rollback

Block new issuances. Preserve the journal, including `READY`, `*.jsonl` and
the separate `.start`, `.review`, `.dispatch`, `.stop`, `.notify` markers,
both databases and their sidecar files. Verify that the submission is unchanged and reconcile the journal,
`outbox`, `receipts`, `issue_windows` and `intents`. Look up ISSUE and SIGNAL
by `task_hash` and the receipt by `request_key`: the final HOLD key
may refer to SIGNAL rather than ISSUE.

If there is no `receipts` row with status `ACCEPTED` for the exact request,
the coordinator has not confirmed acceptance. If the ACK was lost, the receiver may already
have stored `CONFIRMED`. After a crash, `INTENT` and `CHECKING` do not authorize
retrying a send or check. Do not edit the journal, clear the
queue or change the key. If unsure, use HOLD and have the operator
verify independently.
