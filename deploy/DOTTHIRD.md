# Dot 3: unprivileged dotthird profile without user systemd

**STOP.** This is a verification plan for Hermes, not an installed service or authorization to start.
Neither system Python 3.10 nor the user unit
from [HOST.md](../HOST.md) is suitable for this host. Do not run its installation, activation or
service management commands. Do not run watcher directly in a terminal instead.
The general HOST requirements for data protection, build verification, separate approvals,
one-time execution and handling uncertain outcomes remain mandatory.

[dotthird-session.plan.json.in](dotthird-session.plan.json.in) is a declarative
checklist, not a command or watcher configuration. The program does not read it;
it isolates, starts and dispatches nothing on its own. Leave `activation=false`,
`live_command=null`; do not load it as a unit or job. Without an independently
approved equivalent to the original unit's protections, the profile remains on **HOLD**.

## Before state setup

1. Use only a previously approved, isolated local Linux x86-64 session owned by
   `dotthird`. The real, effective and saved UIDs must match and must not be 0.
   Require local username resolution without network access and trusted paths.
   Do not change UID, groups, X11 permissions or host policies. Do not read
   keys, authorization files, other users' environments, chat content or private
   parameters. Do not copy session data into the template, logs or reports.
2. Choose **one preconfigured absolute path** `PYTHON` to CPython
   3.11+ with PyGObject, Atspi 2.0 type descriptions and python-xlib for that exact
   interpreter. System packages for 3.10 are not proof.
   A trusted standalone runtime or venv is acceptable only with verified
   native modules using the same ABI, no user site, no added
   import paths, no untrusted .pth files and no modules copied from
   3.10. Do not change system Python. No ready setup means HOLD, no installation.
   Verify the same path at every step: watcher launches an isolated
   child checker via `sys.executable`.
3. The boundary is **one dedicated dbus-run-session for the entire session**. It must
   contain the previously approved X11 client, AT-SPI
   and control process from the outset. Checks inherit the same context. Do not start
   a separate or nested bus just for watcher, transfer addresses
   from another shell or join the shared user bus.
   If the required client is already outside this tree or the boundary cannot be proven,
   stop. Do not restart the client or change the session to pass
   the check. Once the bus owner exits, the previous context is invalid.
4. Independently of the template, confirm that the approved **unprivileged**
   supervisor keeps the process in the foreground without autostart or retries,
   can stop the entire tree and its descendants, closes standard input,
   and prevents dumps and log leaks. Check all `supervision` restrictions
   against the actual isolation: no new privileges or capabilities, a private
   user namespace, local AF_UNIX only, system call
   filtering, read-only home directory and filesystem. For watcher,
   **only** four distinct state areas are writable: JOURNAL,
   COORDINATOR, RECEIVER_DIR, LOCK_DIR. CODE, CONTROL and ROOT are read-only,
   operator.json is inaccessible. Paths are physical and separate; private directories
   0700, files 0600. Only the operator controls RUN separately. Separate
   submission authors' permissions from watcher's; a shared UID alone provides no isolation.
   An ordinary shell and dbus-run-session do not enforce these restrictions.

## Diagnostics only, no RUN

After verifying the authenticity of the release, interpreter, approved local
context and isolation, Hermes may check dependencies. `CODE` is the root of
the immutable build; `DISPLAY_NUMBER` is the independently verified dedicated
display number without a colon (do not infer it from the current environment). These are two separate
steps; stop on a nonzero exit code, warning or unexpected response.

```bash
cd -- "${CODE:?}"
"${PYTHON:?}" -I -B "$CODE/deploy/dotthird_preflight.py" --check ":${DISPLAY_NUMBER:?}"
"${PYTHON:?}" -E -s -B -m watcher.launch --check
```

The first check returns 0 and `CHECKED / RUNTIME_IMPORTS_ONLY` only after
checking the version and flags, account, exact local DISPLAY,
syntax of single local D-Bus addresses and availability of the required
GI/Atspi and Xlib symbols. The second returns 0 and `CHECKED / IMPORTS_ONLY` for project
modules. Lowercase `-s` keeps the interpreter's trusted packages available.
Do not change how the isolated child checker is launched.
The first check does not call Display, Atspi.init or get_desktop. Neither
response confirms the bus's presence or origin, an X11 connection,
document availability, build integrity, effective permissions or delivery.

If the first check fails: code 2, `HOLD` and only a reason label. `BAD_ARGUMENTS` means
wrong mode or display; `PYTHON_311_REQUIRED`, `PLATFORM`, `INTERPRETER_FLAGS` mean
wrong runtime; `IDENTITY` means not the designated owner; `DISPLAY`, `SESSION_BUS`,
`ATSPI_BUS` mean mismatched, nonlocal or ambiguous context; `GI_ATSPI`,
`XLIB` mean a required import or API is missing; `RUNTIME_ERROR` means the check is unavailable.
Do not fix an unsupported format by substitution. Any other failure also means HOLD.

## Limits on further Hermes actions

- First, independently verify the combined release and recovery with no
  skips. Confirm local filesystem, flock, fsync, SQLite, memfd with seals,
  seccomp, threads and an isolated child process. Only an authorized operator
  may prepare state for a new series under HOST section 3; issuing grants
  requires a separate decision. These instructions are not that decision.
- Outside RUN, separately confirm state, configuration and readiness
  for a fresh run (`PILOT15H_OFFLINE`, `CONFIG_ONLY`, `PILOT_READY`). These
  do not replace independent read-only AT-SPI observation in the same context.
  Incomplete history, a negative count, an ambiguous window, an unverified
  binding or an inconsistent result means HOLD. Do not substitute test data
  for observation. Dot 3 and Dot Sandbox 3 only, AP100/pilot15h, two tasks.
- Even after these checks, this template cannot launch the process. For a **separately**
  authorized operator launch, the supervisor must recheck the context
  and configuration, verify the exact existing RUN, persist the one-shot latch
  `LOCK_DIR/pilot15h.once` by atomic creation without replacement before the single
  entry into the standard watcher, and retain the shared `dot3.lock`.
  The latch does not replace the lock or receipt. Without one-shot enforcement
  or emergency stop capability, do not issue even the first task.
- On failure, bus loss or completion, the operator atomically closes RUN
  with the prepared PAUSE and independently stops the entire tree via the
  supervisor, even if closing failed. Verify both outcomes.
  Do not remove the latch or lock, restart or resend.
  Preserve logs, configuration, inputs, submissions and the database with all auxiliary
  files for manual reconciliation. Lack of confirmation does not prove that no
  action occurred. Do not restore RUN or a previous database snapshot.
