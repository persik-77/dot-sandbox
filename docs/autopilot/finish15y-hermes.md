# Hermes: verify pilot15h integration before deciding on approval

**STOP.** These instructions do not authorize startup. Goal: check code, state and one UI snapshot separately without dispatch. Profile: Dot 3 / Dot Sandbox 3 only, `AP100/pilot15h`, two slots, one 1 → 2 transition. Do not use the old R3 plan or call the transport directly. Do not mix versions or resume an old PENDING with another release.

Run one line at a time in the specified context. Stop on any error, unverified prerequisite, skip or unexpected output. If a step is unavailable, mark it **NOT_RUN**, not PASS. Do not lift restrictions to resolve a failure.

## 1. Acceptance without a real UI

Require a clean disposable copy of the agreed final tree (`CHECKOUT`), an independent SHA-256 manifest by path (`MANIFEST`) and a preverified absolute path to CPython 3.11+ (`PYTHON`). Also verify the **full inventory**, including the absence of extra files and links: sha256sum alone will not detect extra paths. The reviewer owns the temporary fixture directory. Synthetic data only, Linux x86-64, working threads, SQLite with trusted_schema, flock, memfd seals, isolated child checker with seccomp. Do not install dependencies or open a real session for these tests.

```bash
cd -- "${CHECKOUT:?}"
sha256sum --strict --check --quiet -- "${MANIFEST:?}"
"${PYTHON:?}" -E -S -B -m watcher.launch --check
"$PYTHON" -E -S -B -m unittest -v tests.test_finish15y_watcher
"$PYTHON" -E -S -B -m unittest -v tests.test_transport15 watcher.tests.test_driver15h tests.test_j3_1_imports tests.test_j3_2_atspi_preflight tests.test_deploy15h_driver_join
"$PYTHON" -E -S -B -m unittest -v tests.test_deploy15h_scope tests.test_deploy15h_transition tests.test_deploy15h_acceptance tests.test_j3_3_live tests.test_j3_6_recovery
```

The import check verifies module origins, now including `watcher.atspi_preflight`; it does not attest to the bytes. Require code 0 and `CHECKED / IMPORTS_ONLY`, then a normal PASS for every method without skips. Also require the full integration check of the final build and [two separate recovery phases](j3-operator.md#2-independent-synthetic-checks) in the same disposable copy: a second interpreter using the returned selector, within the original 30 seconds. Do not resume with an old selector.

Synthetic checks simulate only the screen. Expect one paste/confirm pair in the mockup, with no repeated input during recovery. After PENDING, reordering or replacing preceding IDs/roles rules out a receipt, even with the same last user text and ID. A new assistant reply **after** the row being confirmed is acceptable. The database needs no PIN, text or history list: the x11v2 identifier binds their context via a hash. This neither compares all previous message bodies nor constitutes a digital signature.

## 2. Prerequisites for separate acceptance on dotthird

Only authorized Hermes, the [dotthird profile](../../deploy/DOTTHIRD.md) and the immutable `CODE` tree of the same build. One previously approved isolated local session owned by dotthird, with the X11 client and AT-SPI together inside one dedicated dbus-run-session. Require a verified independent unprivileged supervisor enforcing the [plan](../../deploy/dotthird-session.plan.json.in) restrictions, including no autostart/restart, AF_UNIX, no writes outside four state directories, closed input and the ability to stop the entire tree. An ordinary shell and the checks themselves do not provide this. Do not connect to a shared bus, transfer environment variables, install a unit or change policies. Without independent confirmation of isolation or an atomic one-shot latch, HOLD.

The supervisor runs the checks within that same boundary, without RUN. The operator verifies `DISPLAY_NUMBER`, without a colon. Use the same absolute Python path; native imports require lowercase `-s`, not `-S`.

```bash
cd -- "${CODE:?}"
"${PYTHON:?}" -I -B "$CODE/deploy/dotthird_preflight.py" --check ":${DISPLAY_NUMBER:?}"
"$PYTHON" -E -s -B -m watcher.launch --check
```

Require `RUNTIME_IMPORTS_ONLY` and `IMPORTS_ONLY`, respectively, with code 0. This does not prove that the UI itself can provide the required evidence.

## 3. Independent operator decisions, not a single launch script

For a new series, only after a separate decision, the operator prepares private physical paths and `operator.json` under [HOST section 3](../../HOST.md). Files 0600, directories 0700, no links; isolate controls, databases, journal, inputs and lock from submission authors. The operator sets `CONTROL` and other variables from independently verified data. Binding: exact window, PID, XID, DocURL, title, plugin and author; no private values in reports. Setup runs separately from the observer process, which cannot access `operator.json`.

**New series only, operator only, do not repeat.** Generating inputs does not itself issue grants:

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --generate "${CONTROL:?}/operator.json"
```

After `GENERATED_NO_GRANTS`, verify two distinct challenges (65 bytes each including LF), both TASK.md files, both bindings, deadlines and two absent out/ directories. The next separate step actually issues grants for both tasks. **Only after explicit approval of these two tasks**:

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --provision "$CONTROL/live.json" --approve-two-tasks
```

Require `PROVISIONED_NO_RUN`. For an already prepared series, do not repeat either step. Do not add RUN or reissue permissions. Continue only under the verified supervisor, before the first submission, with no RUN.state, no old pilot15h.once and a free lane:

```bash
"$PYTHON" -E -s -B -m watcher.pilot15h --check "$CONTROL/live.json"
"$PYTHON" -E -s -B -m watcher.launch --check-config "$CONTROL/live.json"
"$PYTHON" -E -s -B -m watcher.launch --preflight "$CONTROL/live.json"
```

Require `PILOT15H_OFFLINE`, `CONFIG_ONLY`, `PILOT_READY` with code 0. These commands do not access the UI.

**Separate permission for read-only access to the pinned UI.** In the same isolated context, without taking focus, make one call:

```bash
"$PYTHON" -E -s -B -m watcher.launch --observe "$CONTROL/live.json"
```

The command acquires the shared dot3.lock (creating the lock file if absent), verifies both grants, state and control files, repeats the cold check and reads the UI once via the standard X11/AT-SPI ports. It does not start the watcher loop, obtain a readiness ticket, write RUN, change the chat or create an ISSUE. Only code 0 and `CHECKED / SNAPSHOT / OBSERVATION_ONLY` prove a successful read. Stop on code 2, `HOLD`, `CHILD_COUNT_MINUS_ONE`, negative or ambiguous counts, `TREE_BUDGET`, `DEADLINE`, `DRAFT` or `BUSY`. Do not replace an unknown count with zero, change focus or clear input.

## 4. Stopping point

Give the operator the UTC time, inventory SHA-256, individual phase results, return codes and exact redacted blocker. Live actions and delivery verification remain **NOT_RUN** pending a separate decision. Do not launch watcher from a terminal: the profile requires an independent supervisor. These instructions neither create one nor open RUN. Observation does not replace confirmation of exclusive access and synchronous UI behavior. X11 and AT-SPI alone do not guarantee atomicity.

If the outcome of a separately authorized series is unclear, the operator closes RUN with the prepared PAUSE and independently stops the entire tree via the supervisor. Verify both outcomes. Do not remove the latch, lock, logs, inputs or database with sidecars. INTENT, outbox, a click and PENDING do not mean delivery. Only a single original PENDING within its window allows the standard check without input. CHECKING, window expiry or a lost response does not authorize a retry. Do not consider slot 2 open until CONFIRMED, ACCEPTED and ACKNOWLEDGED all hold for the same ISSUE. Never create a third slot.
