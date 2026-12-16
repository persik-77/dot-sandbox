# Pilot #3: offline acceptance and handoff to Hermes

**Initial state STOP/HOLD.** Neither this document nor passing tests nor
`PILOT_READY` authorizes RUN or sending. Only Hermes performs live verification
after a separate decision. There are no live launch commands below.

## 1. Which package to verify

- One clean, frozen copy of the **final** file set. Verify exact
  paths and SHA-256 against the input manifest and approved full replacements.
  Record the SHA-256 of the final manifest, the `autopilot/release.py` under review,
  tests and profile files. Filenames alone do not prove the bytes are correct.
- A missing component, mixed import roots, a `release.py` conflict
  (only Dot #4, role 1, merges it), an unverified fix-candidate or a different
  file set between checks means **HOLD**. The baseline and alternatives
  do not replace the final build; never apply overlays on a last-writer-wins basis.
- The only profile here is **pilot15h, v2**: one physical Dot #3, Dot Sandbox 3,
  slots 1 and 2 in `AP100/pilot15h/`. Do not use the old instructions in
  `watcher/LIVE.md` for `integrate46r3`, the v1 plan or the old CLI runner.
  No active user systemd instance is assumed.
- Unprivileged `dotthird`, Linux x86-64, an absolute path to the selected
  CPython 3.11+ (not system 3.10), SQLite, threads, flock, fsync, memfd seals
  and standard checker isolation. Do not disable isolation or change import paths.
  Synthetic data only, no network, real display, keys or real data.

## 2. Independent synthetic checks

From the root of a separate test copy of the complete release. The `tests/` directory in this
copy must allow creation of a private fixture **only for temporary use**.
Substitute the same verified absolute Python path for `"$PYTHON"`.

```text
"$PYTHON" -E -S -B -m watcher.launch --check
"$PYTHON" -E -S -B -m unittest discover -s tests -p test_j3_6_recovery.py -v
```

The first command checks imports only. The second must yield **5/5** without
skips: PAUSE and reopening objects/database; incorrect SHA-256 of the first
response despite REPORT; substituting the first for the second; wrong ID at confirmation;
lost ID after the action took effect. The native driver is prohibited. The UI is synthetic,
but the standard generator, provision, checker, Autopilot, R5, SQLite and journal
are not mocked. This is still **one process**.

### Two distinct processes: a separate mandatory gate

Make two successive **independent** calls to the same interpreter in
one test copy, on the same machine and filesystem, without a nested
fork. The first command must exit with code 0. From the single line
`PENDING ... selector=j3_resume_...`, take only the value after `selector=`
in full, without angle brackets, and immediately substitute it in the next call:

```text
"$PYTHON" -E -S -B -m unittest discover -s tests -p test_j3_6_recovery.py -v -k j3_issue
"$PYTHON" -E -S -B -m unittest discover -s tests -p test_j3_6_recovery.py -v -k <selector-value>
```

- Phase 1: exactly one `phase_issue` test, one synthetic paste/return pair,
  one ISSUE, PENDING in the receiver database, INTENT in Autopilot, no receipts.
  The fixture confirmation window is **at most 30 s from PENDING**, not from
  the second launch. After phase one, only the private synthetic
  fixture remains. Do not move it, edit files or adjust the clock.
- Phase 2: exactly one `phase_resume` test, code 0, a `COMPLETED` line with a different
  PID, the previous PID and the same `sources`. This is the SHA-256 of the manifest of 20 profile
  modules (lines of `sha256  relative/path` with LF, sorted by path), **not**
  the SHA of the entire package. Compare it with the current build manifest. Expect
  `resume_observations=1 resume_effects=0 issues=1 receipts=1`.
  exactly one row check without pasting/sending again, followed by
  CONFIRMED, ACCEPTED and ACKNOWLEDGED with the original binding. Checks cover
  both attempts, both artifacts, the sequence CHECKED → ISSUE_RESERVED →
  ISSUE_CONFIRMED → CHECKED and rereading DONE/DONE without a third task.
  After success, only this synthetic fixture is removed.
- Zero tests, a skip, identical PIDs, a SHA mismatch or a missing
  phase does not count as recovery. If a phase did not start, mark it
  **NOT_RUN**, save the exact error and do not bypass the failure. For any other failure,
  **HOLD** and preserve synthetic evidence for investigation. Do not resume
  with an old selector. Each check requires the standard isolated checker
  regardless of how the two top-level processes were launched.

This tests recovery after a normal exit of the first process, not a sudden
power loss, and does not prove that the real UI works. The same file set
also requires separate profile-specific regression tests for the other roles and
all previously agreed checks without relaxation. Do not retry a previously blocked
nested fork in an unsuitable environment.

## 3. Before a separate live check by Hermes

1. Verify the accepted `deploy/DOTTHIRD.md` profile and its artifacts. The
   native profile requires GI/AT-SPI and Xlib for the selected Python itself and
   one approved `dbus-run-session` with the same target X11 client.
   Dependency checks without the UI are `RUNTIME_IMPORTS_ONLY`; do not start
   the service automatically. Do not use `-S` to check GI availability.
2. The authorized operator separately confirms the purpose of private
   paths, exact window, focus, PID, chat binding, selected plugin, author,
   both grants and their respective expiration times. Directories 0700, files 0600, no links;
   one lock directory per lane. The working root, journal, queue,
   code and private controls must not overlap. Keep the following out of reports:
   PIN, window, paths, secrets, chat text, drafts and real documents.
3. Only for a new, preapproved series: separate preparation
   with the v2 generator and separate approval of two tasks; do not reuse
   existing directories, dispatches or databases. Check the cold-start plan **before**
   the first submission and without RUN. Do not replace the internal isolated checker.
   `watcher.pilot15h --check` checks setup, while
   `watcher.launch --preflight` checks the clean initial state and checker;
   neither command checks live message history.
4. Only after acceptance of artifact #2 may the trusted Hermes wrapper, under
   an exclusive lock, run separate read-only diagnostics via
   `watcher.atspi_preflight.preflight` on the same v2 binding.
   `CHECKED / SNAPSHOT / OBSERVATION_ONLY` does not authorize sending. For
   `CHILD_COUNT_MINUS_ONE`, negative text/selection counts or a negative PID,
   `TREE_BUDGET`, `DEADLINE`, `DRAFT`, `BUSY` or any ambiguity,
   **HOLD**. Do not treat −1 as empty history, remove bindings, change
   focus, clear a draft or look for another chat.
5. Assign the first task separately. Both submissions must have START as
   an exact copy of their own challenge with LF, `out/files/watcher/result.txt`
   as the SHA-256 of those bytes in 64 lowercase hex digits without LF, a nonempty REPORT and DONE
   last. Do not trust claims in REPORT. Allow at most one
   transition to slot 2; do not check the second slot before confirmed dispatch.
   Stop after two independent checks; there is no third task.

## 4. If the state is ambiguous

PAUSE/missing grant, a busy lock, INTENT without evidence,
unfinished CHECKING, a lost receipt, an ID/binding mismatch,
expiry or a corrupt database means stop, not an automatic retry.
Only a still-valid original PENDING allows the standard one-time
row check within the original window; this is not permission to resend.
Do not erase the lock, journals or databases, recreate a grant, append
ACK or send a task manually “to check.” Give Hermes only
anonymized statuses, inventory SHA-256, UTC, return codes and the exact blocker.
