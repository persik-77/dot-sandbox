# Autopilot pilot15h: host procedure

**Initial state: STOP.** The [autopilot-pilot15h.service.in](deploy/autopilot-pilot15h.service.in) template is not installed and activates nothing. Only the operator may run the commands below, with the appropriate approval. Read “Stopping” before setup. Do not run these instructions as a script.

Pilot scope: Dot 3 only, **Dot Sandbox 3** already selected, a fresh `AP100/pilot15h`, two distinct challenges. The operator issues #1 manually. Only after independent verification of #1 may Autopilot issue #2 once via R5. The process ends after confirmed receipt and verification of #2. No third task is issued. Do not use the old `integrate46r3`, examples in `watcher/` for earlier releases, or direct transport calls. Use `watcher.launch` only from the **approved build with Autopilot integrated**. Stop if that integration is missing.

## 1. Prerequisites for approval

- A verified, immutable release and a separate, disposable, byte-for-byte copy for testing. Linux x86-64, system CPython **3.11+**, SQLite with `trusted_schema`, a local filesystem with `flock`, fsync and atomic rename, and accurate UTC and monotonic clocks. Threads, child processes, seccomp, `memfd_create` and `F_ADD_SEALS` are required.
- Only the unprivileged owner of an approved, dedicated X11 session and their running systemd user manager. No sudo, user switching, new groups or keys, X11 access grants or isolation policy changes. User namespaces and the template's filesystem and system call restrictions must work. If the host does not enforce them, **HOLD**; do not remove restrictions.
- System Xlib, PyGObject, AT-SPI 2 and a local D-Bus session bus are required. The user manager must already have the correct `DISPLAY=:<number>` and `DBUS_SESSION_BUS_ADDRESS` (a single local `unix:path=` or `unix:abstract=`, not a list); `AT_SPI_BUS_ADDRESS`, if set, must also be local. The terminal environment alone is not proof. Do not dump the environment, copy credentials or put the private pin, chat text or secrets in the unit, arguments, logs or reports.
- Independently verify that the client under the same PID exposes an unambiguous window and document, the full DocURL, exact chat title, selected plugin with the description `Isolated code-only workspace for Dot 3`, editor, and busy, input and send states via AT-SPI. Require a complete ordered history, authorship, stable row IDs and positions, delivery status and exact text. Prefer one top-level window per PID. For multiple windows, require consistent decimal AT-SPI `window-id`/`xid` attributes for the selected window itself. The editor must have exactly `AccessibleId=prompt-textarea` and each message a stable UUID. Before any action, the empty editor must have focus and no draft may be present. X11 and AT-SPI do not share a transaction with the client. If exclusive access, synchronous actions or any required evidence cannot be guaranteed, **do not start**.
- Work one line at a time in a private Bash session. Stop on any unexpected error, mismatch, skipped test or uncertainty. If RUN has already been created, follow “Stopping” first. Never substitute a test stub, manual receipt or retry for missing evidence.

The operator sets only verified paths in their shell. `PYTHON` and `EDITOR` are absolute paths to the system interpreter and a local editor with no history, backups or data transmission. `TEST_COPY` is the disposable copy; `CODE` is the verified release root above `watcher/` and `autopilot/`. `CONTROL` is a new, empty, private control directory. `ROOT` is the Dot 3 root **above** `AP100`. Set `JOURNAL`, `COORDINATOR`, `RECEIVER_DIR` (only for the receiver database and its auxiliary files) and `LOCK_DIR` (the sole shared Dot 3 lock directory) separately. Do not use overlapping directories.

Use physical, absolute paths without links, `..`, spaces, systemd parameters or metacharacters: use only components matching `[A-Za-z0-9._-]` for substitutions. Exclude other Dots' names and standalone `1`/`2` components from base paths. Control directories owned by the process owner must be strictly 0700, files 0600, with no extra links; all parents must be trusted. Submission authors must have no write access to code, controls, state or locks. Dot Sandbox 3 may only read its task's approved inputs and write to its `out/`, with no access to controls. A shared UID alone does not provide this separation. If the previously approved isolation does not enforce it, **HOLD**.

```bash
umask 077
set -u
set -o noclobber
UNIT=autopilot-pilot15h.service
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
id -u
test -x /usr/bin/test
test -x /usr/bin/mkdir
"$PYTHON" --version
systemctl --user --version
systemd-analyze --user unit-paths
```

Verify that the UID is not 0 and `UNIT_DIR` is on the user unit search path. On dpkg systems, check local status: each package must show `install ok installed`:

```bash
dpkg-query -W -f='${binary:Package} ${Status}\n' python3-xlib python3-gi gir1.2-atspi-2.0
```

An installed package does not prove that the selected Python can see it or that the UI is usable.

## 2. Offline checks before state setup

In a clean disposable copy, without connecting the real driver, network, chat or production data:

```bash
cd -- "${TEST_COPY:?}"
"$PYTHON" -E -S -B -m unittest -v watcher.test_r3_acceptance watcher.test_r3_failures
"$PYTHON" -E -S -B -m unittest discover -s watcher/tests -p 'test_*.py' -v
"$PYTHON" -E -S -B -m unittest -v tests.test_stage_selector tests.test_live15 tests.test_transport15
"$PYTHON" -E -S -B -m unittest -v tests.test_pilot15h_config
"$PYTHON" -E -S -B -m unittest -v tests.test_deploy15h_scope tests.test_deploy15h_transition
"$PYTHON" -E -S -B -m unittest -v tests.test_deploy15h_acceptance
cd -- "${CODE:?}"
"$PYTHON" -E -s -B -m watcher.launch --check
```

Verify that test discovery in `watcher/tests` also ran `test_driver15h.py`. Check the release contents, full run and test count against the acceptance report. Zero tests, errors, skips or an unverified combined release rule out approval. `--check` checks imports only (`CHECKED / IMPORTS_ONLY`). For the live run, keep lowercase `-s`, not `-S`: system packages are required. A mock UI never proves delivery.

## 3. Only with approval for a new series and two tasks

Verify that no other process is using the lane. Do not modify or remove an existing `dot3.lock`. `ROOT/AP100`, `LOCK_DIR`, `RECEIVER_DIR` and the parent directories for the new journals must already exist. The parents of `journal` and `coordinator` must be 0700. None of the following may exist yet: `journal`, `coordinator`, the `receiver_db` file and its auxiliary files, `pilot15h.sqlite3` and its sidecars, `pilot15h.once`, `RUN.state` or the `AP100/pilot15h` tree. Do not delete or reuse existing state or traces of earlier attempts.

```bash
cd -- "${CODE:?}"
stat --format='%a %u %F %n' -- "${CONTROL:?}" "${LOCK_DIR:?}" "${RECEIVER_DIR:?}" "${ROOT:?}/AP100"
ls -A -- "$CONTROL" "$LOCK_DIR" "$RECEIVER_DIR"
test ! -e "${JOURNAL:?}"
test ! -L "$JOURNAL"
test ! -e "${COORDINATOR:?}"
test ! -L "$COORDINATOR"
test ! -e "$ROOT/AP100/pilot15h"
test ! -L "$ROOT/AP100/pilot15h"
cp -T --no-clobber -- watcher/pilot15h.operator.example.json "$CONTROL/operator.json"
"$EDITOR" "$CONTROL/operator.json"
stat --format='%a %u %h %F' -- "$CONTROL/operator.json"
```

Follow the template exactly, outside both the release and `ROOT`, with no commands, secrets or fields from submissions:

- `root`, `journal`, `coordinator`, `lock_dir` match the verified directories. `receiver_db` points to a new file directly inside `RECEIVER_DIR`.
- `window`: `X11:<display number>:<decimal XID>:<decimal PID>:<exact _NET_WM_NAME>`. `pin` is the full private HTTPS URL of the approved chat on `chatgpt.com`, with no query or fragment. `chat_title` is the exact full chat name. The operator confirms all values, including `author`, independently of the results.
- `deadline`, `expires` are integer Unix seconds in UTC, now < expires ≤ deadline. `timeout` is a duration in whole seconds. `ready_timeout_ms`, `send_timeout_ms`, `confirm_timeout_ms` are integers in the range 1…30000 ms. Agree on deadlines and budgets before release; pausing does not extend them.

Generation creates inputs without grants or RUN:

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --generate "$CONTROL/operator.json"
wc --bytes -- "$ROOT/AP100/pilot15h/1/challenge" "$ROOT/AP100/pilot15h/2/challenge"
```

Expect `GENERATED_NO_GRANTS`. Check two new, distinct challenges (each 64 lowercase hex digits plus LF, 65 bytes), both `TASK.md` files and the private `live.json` and `receiver.json`. Independently verify lane 3, authors, deadlines, manifests, the single 1 → 2 transition and no transition after 2. Verify unchanged permissions and isolation before issuing grants. Both `out/` directories must be **absent** at this step.

**Separate authorization required:** the next command actually grants access for two tasks and creates one-time state. Proceed only with explicit approval of this exact plan. Do not repeat the command, even after a partial failure.

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --provision "$CONTROL/live.json" --approve-two-tasks
```

Require `PROVISIONED_NO_RUN`. Do not change input contents, permissions, inode or ctime. If the existing isolation requires empty `out/` directories in advance, prepare only those after provisioning and before preflight:

```bash
mkdir -m 0700 -- "$ROOT/AP100/pilot15h/1/out" "$ROOT/AP100/pilot15h/2/out"
```

Controls, release and inputs must remain protected. Before the first task, **without RUN** and with no results:

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --check "$CONTROL/live.json"
"$PYTHON" -E -s -B -m watcher.launch --check-config "$CONTROL/live.json"
"$PYTHON" -E -s -B -m watcher.launch --preflight "$CONTROL/live.json"
```

Require exit code 0 and `PILOT15H_OFFLINE`, `CONFIG_ONLY`, `PILOT_READY`, respectively. These are distinct checks: state and grants, configuration, and readiness for a fresh run. Before approval, verify that this release's `--preflight` actually checks inputs, empty outputs, journal and database, grants, write-sealed `memfd_create` and the standard isolated `runner._check` on synthetic bytes. The process acquires `dot3.lock` at startup; preflight does not guarantee a free lane. None of these checks invokes the UI or confirms live delivery. Stop on `HOLD`, `PILOT15H_ERROR`, a missing required mode or an expected legacy path.

## 4. Only after approval for operator installation

Use a **new** user unit name with no prior service, third-party dependencies, drop-ins, timers, path units or other activation sources. If the name is taken, do not replace the service. Before installation, require `LoadState=not-found`, `ActiveState=inactive` and empty `FragmentPath` and `DropInPaths`. When checking for absence, accept a nonzero exit code only with explicit `not-found` confirmation, never on a manager connection error.

```bash
systemctl --user show "$UNIT" -p LoadState -p ActiveState -p FragmentPath -p DropInPaths
cp -T --no-clobber -- deploy/autopilot-pilot15h.service.in "$CONTROL/$UNIT"
"$EDITOR" "$CONTROL/$UNIT"
```

In a private copy, manually replace all `@NAME@` placeholders with verified literals: `OPERATOR_UID` (nonzero UID from `id -u`), `DISPLAY_NUMBER` (decimal number without a colon), `PYTHON`, `CODE`, `CONTROL`, `ROOT`, `JOURNAL`, `COORDINATOR`, `RECEIVER_DIR`, `LOCK_DIR`. Leave `${DISPLAY}` and `${DBUS_SESSION_BUS_ADDRESS}` literal: the manager expands them. Do not substitute the entire environment. Compare every line with the template. The service has read-only access to the code, controls and root; `operator.json` is hidden. Keep only the four state directories in `ReadWritePaths` for pilot data. Do not add paths or privileges. The grep check must return **1 with no output** (no unfilled fields).

```bash
grep -nE '@[A-Z_]+@' -- "$CONTROL/$UNIT"
systemd-analyze --user verify "$CONTROL/$UNIT"
```

Any unrecognized or ignored parameter blocks installation. Verify that `UNIT_DIR` and its parents are trusted. Only if the directory does not yet exist, create it under the installation approval:

```bash
mkdir -p -m 0700 -- "${UNIT_DIR:?}"
```

Install **only** the verified unit. Ensure the user manager has no unrelated pending changes before reloading its configuration. The following commands do not start the pilot:

```bash
test ! -e "$UNIT_DIR/$UNIT"
test ! -L "$UNIT_DIR/$UNIT"
cp -T --no-clobber -- "$CONTROL/$UNIT" "$UNIT_DIR/$UNIT"
cmp --silent -- "$CONTROL/$UNIT" "$UNIT_DIR/$UNIT"
stat --format='%a %u %h %F' -- "$UNIT_DIR/$UNIT"
systemctl --user daemon-reload
systemctl --user show "$UNIT" -p LoadState -p ActiveState -p UnitFileState -p FragmentPath -p DropInPaths -p Triggers -p TriggeredBy -p Restart -p NoNewPrivileges -p ProtectSystem -p ReadWritePaths
systemctl --user list-dependencies --reverse --plain "$UNIT"
```

Require an owner-controlled 0600 file with one link, `loaded`, `inactive`, `static`, the exact verified path with no overrides or external activation, `Restart=no`, `NoNewPrivileges=yes`, `ProtectSystem=strict` and only the four approved writable paths. Do not enable autostart. The obsolete `watcher-live.service.example.txt` template does not apply. Unit verification does not prove that the UI works.

## 5. Separate approval for a live run

Before the first message, recheck time limits, both empty outputs, absence of RUN and competing processes, and the correct window and chat. Prepare an emergency pause file in the private control directory in advance:

```bash
test ! -e "$CONTROL/RUN.state"
test ! -L "$CONTROL/RUN.state"
test ! -e "$CONTROL/STOP.ready"
test ! -L "$CONTROL/STOP.ready"
printf 'PAUSE\n' > "$CONTROL/STOP.ready"
stat --format='%a %u %h %F' -- "$CONTROL/STOP.ready"
```

**Only the operator**, with separate approval for live dispatch, manually sends the following exactly once to the verified chat:

> Run TASK.md in AP100/pilot15h/1 via Dot Sandbox 3.

Confirm that the exact new user row appears. If in any doubt, do not repeat it or open RUN. The first slot may already have START or a complete submission after dispatch. The second output must remain empty until normal dispatch. Wait until idle and leave the target editor empty and focused. Run subsequent commands from an independent local control terminal without stealing X11 focus. Any concurrent input, other automation or ambiguity bars startup.

Verify sufficient time remains, bindings and inputs are unchanged, `STOP.ready` is protected and the shell retains `umask 077` and `noclobber`. Only now authorize this run with the four bytes `52 55 4e 0a` in a regular 0600 file with one link:

```bash
test ! -e "$CONTROL/RUN.next"
test ! -L "$CONTROL/RUN.next"
test ! -e "$CONTROL/RUN.state"
test ! -L "$CONTROL/RUN.state"
printf 'RUN\n' > "$CONTROL/RUN.next"
stat --format='%a %u %h %F' -- "$CONTROL/RUN.next"
od -An -tx1 -v -- "$CONTROL/RUN.next"
mv -T --no-clobber -- "$CONTROL/RUN.next" "$CONTROL/RUN.state"
test ! -e "$CONTROL/RUN.next"
```

**The next command may actually dispatch #2.** Do not start a second process, invoke `--live` directly or use `--live-once` as a probe. Issue the start command only once:

```bash
systemctl --user start "$UNIT"
systemctl --user show "$UNIT" -p ConditionResult -p ActiveState -p SubState -p Result -p MainPID -p ExecMainStatus
journalctl --user -u "$UNIT" --no-pager -o cat
```

Inspect events for the current run locally only. `ConditionResult=no` means skipped, not successful. `ExecStartPre` repeats only the configuration check, not `--preflight`: RUN is already open and #1 may be ready by then. After checking configuration, the service atomically creates `LOCK_DIR/pilot15h.once` without reuse. This prevents unit reactivation even after a crash; it does not replace `flock`, the journal, Autopilot checks or R5. Entering `--live` does not mean delivery.

## 6. Stopping, verification and rollback

**Stopping** on any incident or at completion: atomically close RUN with the prepared PAUSE file, then stop the unit. If rename fails, still run stop immediately; do not consider authorization closed until verified. If `STOP.ready` is missing, do not try to recreate RUN.

```bash
mv -T -- "$CONTROL/STOP.ready" "$CONTROL/RUN.state"
systemctl --user stop "$UNIT"
systemctl --user show "$UNIT" -p ActiveState -p SubState -p MainPID -p Result -p ExecMainStatus
od -An -tx1 -v -- "$CONTROL/RUN.state"
```

Verify that the process and active workers are gone, `MainPID=0`, the state is inactive or failed, and the bytes are `50 41 55 53 45 0a`. Pausing does not undo an action already started or extend the deadline. Do not remove the lock or clear the one-shot latch. On failure, lost ACK, timeout, `BUSY`, `HOLD`, `FAIL`, `BLOCKED`, clock or window change, partial write, reboot or uncertainty, do not restart automatically or repeat dispatch manually.

On normal completion, verify separately:

1. In each fresh submission, `START.txt` came first and matches its `challenge` byte for byte, `REPORT.md` is nonempty and `DONE.txt` was written last. The sole result `files/watcher/result.txt` is exactly 64 lowercase hex digits without LF, the SHA-256 of all 65 bytes of its challenge. Trees remain unchanged after the terminal marker. Check only regular files in immutable, link-free trees. For an independent local comparison without printing values (each command must return 0):
   ```bash
   cd -- "$ROOT/AP100/pilot15h"
   cmp --silent -- 1/challenge 1/out/START.txt
   cmp --silent -- 2/challenge 2/out/START.txt
   wc --bytes -- 1/challenge 2/challenge 1/out/files/watcher/result.txt 2/out/files/watcher/result.txt
   set -o pipefail
   sha256sum -- 1/challenge | cut -d ' ' -f1 | tr -d '\n' | cmp --silent -- - 1/out/files/watcher/result.txt
   sha256sum -- 2/challenge | cut -d ' ' -f1 | tr -d '\n' | cmp --silent -- - 2/out/files/watcher/result.txt
   ```
2. The journal and Autopilot state confirm independent verification of #1, **one** ISSUE for #2 and its match to the sole new user row in the same chat. Verify the original key, binding, authorization window, `intents.state=CONFIRMED` and `receipts.status=ACCEPTED` for the same ISSUE, not SIGNAL. An outbox entry, INTENT, PENDING, text in the editor and a keypress do not prove receipt. During normal operation, PENDING may allow checking the original dispatch without new input; after interruption, recovery requires separate reconciliation.
3. Only then may #2 be verified, both DONE records appear in order for root 3, and the process exit normally with code 0 and stop on its own without further action. A zero exit code from an individual check, successful `systemctl start` or manual stop does not prove pilot success.

**Rollback** only after stopping: keep private originals on the same host of the configuration, inputs, results, journal with markers, `coordinator.sqlite3`, receiver database, `LOCK_DIR/pilot15h.sqlite3`, all sidecar files, lock and latch. Do not edit SQLite, revert the database to an earlier version, restore an old RUN or reissue grants. Rollback does not retract a sent message.

Only for the new unit installed here, if the path, owner and bytes still match and there are no unrelated overrides, move it off the search path without deleting history. The archive directory below must not be a systemd load path:

```bash
systemctl --user show "$UNIT" -p FragmentPath -p DropInPaths -p ActiveState -p MainPID
cmp --silent -- "$CONTROL/$UNIT" "$UNIT_DIR/$UNIT"
test ! -e "$CONTROL/$UNIT.retired"
test ! -L "$CONTROL/$UNIT.retired"
mv -T --no-clobber -- "$UNIT_DIR/$UNIT" "$CONTROL/$UNIT.retired"
test ! -e "$UNIT_DIR/$UNIT"
systemctl --user daemon-reload
systemctl --user show "$UNIT" -p LoadState -p ActiveState -p FragmentPath -p MainPID
```

Verify that no loadable unit, process or active RUN remains. On any discrepancy, leave it stopped and refer it for manual reconciliation. The previous release was not modified; enabling it, migrating state, restarting or resuming after an uncertain outcome falls outside this approval.
