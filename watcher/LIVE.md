# Watcher: two test tasks on Dot 3

**Initially stopped.** This package is for offline acceptance. It does not install
a service, create permissions or issue the first task. No live X11 driver
is supplied, discovered or launched. Examples with `null`
are intentionally unusable. Do not substitute a test stub,
OCR based on a matching title or executables from REF for the driver.

The pilot watches only `<root>/AP100/integration/{1,2}/out`. **Here 1 and 2 are
slots, not Dot numbers.** Only physical root and lane 3 are allowed. Lab, Dots 1,
2 and all other lanes are excluded. Neither the old `watcher.runner` CLI nor
the three-root R3 plan is suitable for this pilot.

## 1. Acceptance without connecting to chat

From the directory **above** `watcher/` in a separate clean copy of the full release:
the unchanged R5 package plus `watcher/config_live.py`, `watcher/live.py`,
`watcher/transport.py`, `watcher/launch.py`, both JSON examples, this guide, the service template
and two new files in `tests/` at the same level as `watcher/`. Do not copy live data
or private files. Requirements: Linux x86-64, CPython 3.10+, the standard library,
SQLite with `trusted_schema`, threads, `flock`, fsync, seccomp and the ability
to start an isolated child process. No network dependencies are required.

```text
python3 -E -S -B -m watcher.launch --check
python3 -E -S -B -m unittest -v watcher.test_acceptance_acceptance watcher.test_acceptance_failures
python3 -E -S -B -m unittest discover -s watcher/tests -p 'test_*.py' -v
python3 -E -S -B -m unittest -v tests.test_transport_driver tests.test_live
```

`CHECKED / IMPORTS_ONLY` means only that the components imported successfully. There must be
27 + 61 = 88 existing tests; run the new ones (12 + 7) **separately**. All must pass
without failures or skips. A mock driver does not prove X11 works, and
`test_live` also mocks byte verification. Do not weaken isolation on error.

## 2. Operator preparation

First verify the physical target of each path and chat independently of
its name. Use read-only code, trusted parent directories and a local filesystem.
Control directories must belong to the process owner and have mode 0700;
use regular private files with mode 0600 and no links. Submission authors must not control the plan,
queue, journal, locks, chat or driver. Never include keys,
private values or draft text in reports, the service template or logs.

1. Outside the release, **without** an enabling `RUN.state`, prepare private copies
   of the [v1 plan](config_live.example.json) and [v2 binding](receiver_live.example.json).
   Use UTF-8 JSON, at most 256 and 64 KiB respectively; do not add fields,
   commands or duplicate keys. Replace `null` only with operator-supplied data.
   Leave `tasks[1].next_id` set to `null`: no task is issued after the second one.
2. Use absolute canonical paths with no `1` or `2` components or names of other Dots. `root` is an existing directory **above** AP100.
   `journal`, `coordinator`, `lock_dir` are directories; these three and `root` must be pairwise
   disjoint and contain no code or control files. Use one existing
   `lock_dir` for **all** processes in the lane, even with different databases. Do not modify,
   clear or replace `dot3.lock`. `receiver_config` and `receiver_db` are
   separate files; also reserve the SQLite names `-wal`, `-shm`, `-journal`.
3. Tasks must be exactly `("3", 1)`, `("3", 2)`, in that order. For each, independently
   confirm `author`, `expected` relative to `out/files/` (exact names under
   `watcher/…` for the supported profile), `cards: []`, `deadline` (Unix UTC,
   seconds), `timeout` (seconds since START was first observed). The first task is already
   assigned in the input scenario; the only `next_id` is on the first task and points
   to the second. Example: `test-2`. To compute bindings without accessing files:
   `tasks = watcher.config_live.parse_tasks(records)`, where `records` is the array
   `tasks`; for each task, `token = watcher.coordinator.approval_id(task)`.
   This does not grant approval.
4. `pin` is the full private chat identifier supplied by the operator: 1 to 4096 printable
   characters without spaces. It is not a password. In v2, `lanes` has one entry: `dot: "3"`,
   exact `window` and `chat_title` values, `plugin: "Dot Sandbox 3"`. The sole
   `mapping` entry contains the `task_hash`, `author` and `next_id` of the **first**
   task, `dot: "3"`, `folder: "AP100/integration/2"`, a public `title`
   and `expires` no later than either task deadline or the applicable approval expiry.
   Only the receiver builds the message from approved fields. English translation of the fixed Russian wire format:

   ```text
   Task test-2: Test task 2
   Folder: AP100/integration/2
   ```

5. Three windows: `ready_timeout_ms`, `send_timeout_ms`, `confirm_timeout_ms`.
   Each is an integer from 1 to 30000 ms. The port's local limit is the shortest of the three;
   actual phase, task, binding and approval limits may be stricter.
   The confirmation window starts at `Pending` and includes the interval
   between passes. Allow time for SQLite and thread scheduling.
6. Only for a **new** approved series, separately prepare the following once:
   `receiver_db` with `watcher.receiver_host.RECEIVER_DDL` (v2). Load
   `cfg = watcher.config_live.load_config(path)`, where `path` is the absolute
   `pathlib.Path` of the private plan. Validation requires an existing root, lock
   directory and private receiver database file. For a new series, create the journal
   via `watcher.controller.initialize_journal(cfg.journal, cfg.roots, cfg.tasks)`
   and `coordinator/coordinator.sqlite3` with `watcher.coordinator.COORDINATOR_DDL`
   (v3). `routes` requires approved `(token, task.author)` pairs **for both**
   tasks; `approvals` requires separate `(token, "syntax-utf8-v1", task.next_id,
   expires)` entries with an integer Unix UTC cutoff; the second task's `next_id` is SQL NULL.
   The plan and route entry alone do not authorize verification or sending.
   Do not change the schemas or history. See [INSTALL.md](INSTALL.md) and
   [RECEIVER.md](RECEIVER.md) for the original R5 contracts, not for root selection.

**Check-only** example with a sample path to an already prepared copy:

```text
python3 -E -S -B -m watcher.launch --check-config /etc/watcher3/live.json
```

`CHECKED / CONFIG_ONLY` does not verify database contents, the journal, approvals, RUN,
chat readiness or the lock. It does not call the driver. For both checks,
exit code 0 means the corresponding check passed; 2 means it failed.

## 3. X11 contract and launch restrictions

Only after independent acceptance may the operator pass a **ready-made object**
from trusted code via `watcher.live.run(path, driver=driver, once=True)`
or `watcher.launch.main(["--once", str(path)], driver=driver)`. Without `--once`,
processing runs in a loop. No CLI option selects or imports a driver.
Running the module normally with a path but no object returns `HOLD / ACCESS_ERROR`
and exit code 2. **A single pass with a driver is not a dry run**: ISSUE may be irreversible.

The driver must run on the same thread and implement `watcher.transport.Driver`:

- `observe(deadline)` only reads a consistent `Snapshot(lane, pin, busy,
  draft, has_draft, row)`. It independently verifies the actual window, full pin,
  title and selected plugin in full, not by prefix. `draft` excludes
  the plugin label. `row` is the most recently saved user row
  `Row(seq, message_id, "user", text)` with stable increasing sequence numbers starting at 1;
  use `None` only if the history is known to be empty. Loss of focus, ambiguity
  or inability to observe must result in refusal, not guesswork.
- Before input, require `busy=False`, `draft=""` and `has_draft=False`, with no change
  to the snapshot between readiness and send. `paste(expected, text, deadline, allowed)`
  inserts exactly the supplied text without sending it and must return exactly `True`.
  Before the single call to `press_return(expected, deadline, allowed)`, the only changes
  are `draft=text` and `has_draft=True`. The method returns the stable ID of the
  actual row, not a click ID: `[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,47}`.
- **At the point of each action**, the driver atomically verifies the full snapshot and
  requires `allowed() is True` before the absolute monotonic `deadline`.
  During issuance, the check also covers approval for the second task. If the driver
  does not call the check, the result does not count. Do not queue operations,
  retry them, correct the recipient or clear the draft. If the
  driver cannot guarantee this, do not connect it. A timeout does not prove
  that the action was actually canceled or has not already changed the window.
- Only new, exactly matching `user` text with a higher `seq` than the original, the same ID,
  the same binding and an empty input field with no draft can confirm acceptance.
  The receiver's reply may already have made the chat busy. `confirm` reads **one**
  snapshot; there is no further polling. The composite `x11v2` ID binds the original
  counter, row ID, text, context, full `Request` and reservation source
  `_OFFER.source`. Do not replace this check with a direct transport call.

[watcher-live.service.example.txt](watcher-live.service.example.txt) is an inactive text
template without an install section or automatic restart. The account
and paths shown are examples. `ExecStartPre` checks only the configuration;
`ExecStart` deliberately has no driver. This is not a working service. Do not enable
or install it as is. Separately verify the operator's entry
point, local X11 context, permissions and writable directories.

## 4. States, shutdown and recovery

Only the exact four bytes `RUN\n` in a private `RUN.state` next to the plan
authorize processing. A missing file or read error means pause. Pausing does not cancel
an action already underway or suspend deadlines. `flock` serializes access to the lane;
on `BUSY`, do not start a competing process or remove the lock.

- Each R3 pilot submission starts with `START.txt` containing the ASCII slot number,
  followed by the exact `files/` set and a nonempty `REPORT.md`, then finally `DONE.txt`
  or `BLOCKED.txt`. The tree must not change after the terminal marker.
  `PASS` means a limited snapshot check without executing the submission.
- After PASS on the first task, one ISSUE is possible. `outbox` and `INTENT` block
  retries but do not constitute an ACK. `HOLD / DISPATCH_PENDING` with `once=True`
  returns 2 and skips scanning the second slot. On the next pass, while
  both `confirm_by` and `confirm_cutoff` still allow it, one check
  of the saved PENDING is permitted under the original key, without new input.
  In loop mode, the watcher runs the next pass itself.
- Only a verified `CONFIRMED` binding and a `receipts.status = ACCEPTED` receipt
  for the same ISSUE unlock the second slot. Checking the second submission does not generate
  a third task. An early DONE in the second slot does not authorize the transition.
- Check `root, slot, status, code, key` in the JSONL event stream. A general failure
  may include only `status, code`. In live mode, 0 means both tasks are DONE, 3 means
  an incomplete pass (WAITING/START/PAUSED) or BUSY, and 2 means HOLD, FAIL,
  BLOCKED, an error or an unconfirmed issuance in single-pass mode.

If an ACK is lost, `DISPATCH_UNCERTAIN` occurs, `CHECKING` remains after a crash, a deadline expires or
there is any doubt, stop new issuances. Do not retry send, change the key or plan,
or clear the journal, queue or registry. On the same host, preserve the originals of
both JSON files, the journal with its markers, both databases and their sidecar files. Reconcile
`outbox`, `issue_windows`, `receipts` and `intents` by full request and key:
the final HOLD may refer to SIGNAL rather than ISSUE. Even `CONFIRMED` without
a receipt does not unlock the second task. After an OS reboot, clock change,
data substitution or data loss, automatic resumption is prohibited.
