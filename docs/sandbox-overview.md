# Dot Sandbox 0.11.0 additions

New product modules live in `sandbox/`; Provider and Trusted Autopilot integrations are isolated in the separate
wiring patch. Project memory remains off unless `DOT_SANDBOX_MEMORY` is configured and the Provider request opts
in with `X-Dot-Memory-Project`.

## First task: `quickstart`

```sh
./dot-sandbox quickstart              # shows what is ready and missing; writes nothing
./dot-sandbox quickstart --yes        # local first task: fixes a bundled fixture in a private copy
./dot-sandbox quickstart --mode sandbox --yes   # the same task in an isolated container (Docker + image)
./dot-sandbox quickstart --mode provider        # Provider checks; sign-in stays your own step
./dot-sandbox quickstart --undo | --uninstall
```

Windows: `.\dot-sandbox.ps1 quickstart` or `dot-sandbox.cmd quickstart`. Without the wiring patch run
`python3 -I -B sandbox/quickstart.py` directly. It needs only Python 3.8+, never uses sudo, installs nothing and
does not use the network. Steps are labeled `[download]`, `[admin]`, `[manual]` and `[sign-in]`.

The local mode is **not container-isolated**: the bundled tests run with your Python. It shows the export
format (`changes.patch`, `tests.log`, `result.json`). Use Sandbox mode or Trusted Autopilot for your projects.
Quickstart refuses root and Administrator shells (in WSL, `adduser NAME`, then `wsl -u NAME`). State lives in `~/.local/share/dot-sandbox/quickstart` (Linux), `~/Library/Application Support/dot-sandbox/quickstart`
(macOS) or `%LOCALAPPDATA%\DotSandbox\quickstart` (Windows). Use `--recover` to preserve an interrupted run separately.

## Project memory (opt-in)

```sh
python3 -B -m sandbox.memory --store ~/.dot-memory init
python3 -B -m sandbox.memory --store ~/.dot-memory add --project . constraint "Keep the public API stable."
python3 -B -m sandbox.memory --store ~/.dot-memory search --project . "public API"
python3 -B -m sandbox.memory --store ~/.dot-memory export --project .
python3 -B -m sandbox.memory --store ~/.dot-memory forget --project . ID
python3 -B -m sandbox.memory --store ~/.dot-memory wipe [--project .]
```

Categories: requirement, decision, constraint, command, attempt, checkpoint, open, fact. Memory is data: it never
grants a permission, and retrieved text is fenced as untrusted. Secrets, cookies, private URLs and patches are
refused. Owner entries win over agent entries; an agent cannot mark its own entry verified.

With the wiring patch applied, Provider adds the selected project's active notes as a separate fenced `user`
message immediately before the last user message. Configure `DOT_SANDBOX_MEMORY` to the private store directory. Run
`python3 -m sandbox.memory --store ~/.dot-memory register --project .` and pin the resulting opaque ID in
`DOT_SANDBOX_MEMORY_PROJECT` on the Provider. Only expose this instance to users authorized for that project.
The header selects a project, not a filesystem path. Send
`X-Dot-Memory-Project: <registered-project-id>` to opt in. Trusted Autopilot reads the registered project matching
the task source and journals the selected IDs and digest; it does not grant tools or permissions. Neither adapter saves raw chats to memory. Set `DOT_SANDBOX_MEMORY_RECEIPTS=1` separately to record
a verified Native MCP export checkpoint (check count, revision and patch digest, 30 days). Only the operator
records decisions and corrections. To edit, use `edit --project . ID VERSION BODY`; to supersede, `add --supersedes ID`.
Without a new selection, changed or revoked memory cannot be used to retry a cached response.
Windows privacy is enforced with owner-only ACL checks: allowed access is limited to the current user, SYSTEM,
Administrators and OWNER RIGHTS (which maps to the owner, restricted to the current user or Administrators); the
current user must have an Allow ACE. The owner may be the current user or Administrators (accepted for elevated
tokens). Reparse points are refused; POSIX modes are not used. Each memory/context CLI invocation spends about 2 s
on the ACL check (one PowerShell start per process; cached within a process). The quickstart state folder inherits
its parent ACL; the default under `%LOCALAPPDATA%` is user/SYSTEM/Administrators only.

## Context budget and retrieval

`sandbox.context` measures the final serialized request in UTF-16 units (the composer limit is 45,000), keeps
system, developer and user messages verbatim, keeps recent tool call/result pairs together, turns old bulky
tool output into scoped digest references, and refuses before sending when owner text alone cannot fit.
`RepoIndex` is a local SQLite FTS index of a project with symbol extraction, stale-read refusal and incremental
sync. `SyncSession` sends a base digest plus deltas and resyncs in full on mismatch. `Checkpoints` records
executed tool calls so that a resumed job never repeats a side effect.

Benchmark (offline, no model): `python3 -B -m sandbox.bench_context --files 1200 --lines 400 --runs 3`.

## Recipes on Trusted Autopilot

`python3 -B -m sandbox.recipes --image sha256:IMAGE [--only NAME]` runs six recipes end to end with a
**scripted reference program** (not a model): `regression_fix`, `bounded_feature`, `review_readonly`,
`integrate`, `optimize`, `recover`. Each has a negative control that must be refused. For model work use
`"executor": "mcp"` in the same plan and connect a client with `./dot-sandbox autopilot mcp TASK_ID`
(see `docs/autopilot/trusted.md`); Sandbox cannot start a model turn by itself.

The seventh recipe `issue_fix` uses a fixed responder unless `--agent-cmd` is explicitly supplied.
It is not a live model score. Run on a disposable, offline Trusted host, not a production Docker socket.
`sandbox.retrieval.prepare(..., enabled=True)` selects experimental multi-query retrieval; the default is unchanged.
Run `python3 -m sandbox.compare_search CLEAN_CORPUS TASKS.json` on Linux with trusted test inputs only:
task documents contain executable tests. Keep all tasks and solutions outside the indexed corpus.

## Dashboard view model and prototypes

`python3 -B -m sandbox.dashboard_model --state "$DOT_SANDBOX_AUTOPILOT_ROOT"` prints a read-only view model
(`dot-sandbox.dashboard/1`) built from `status`, `progress` and export receipts. Review, deployment and live checks
are shown as `not_recorded` because local receipts do not prove them. Run `python3 -m sandbox.dashboard_panel --state /absolute/private/state` for the combined view.
Keep it on private loopback. `--owner-project NAME` additionally requires an interactive temporary owner key
and grants a 15 minute lease limited to 12 changes. Restrict can only reduce the remaining actions and budget.
Optional `--owner-diff-sha HEX` permits a reviewed patch of at most 128 KiB with that exact digest;
`--owner-memory-id ID` binds project notes to this lease. Inspect to load 30 notes at a time; set Search notes or Page and inspect again.
Create an owner note by choosing its type and entering text (4096 UTF-8 bytes maximum). Edit your own selected note or forget a selected project note. Other sources retain their provenance: create an owner correction rather than editing a verified receipt. On conflict inspect again and merge your changes. No task-private notes are shown.
After inspection, uncheck actions and lower the remaining write count to restrict this lease. Zero leaves inspection and revocation. Restrictions cannot be undone inside the session. Changes require a preview, confirmation and a fresh key entry. The local audit records actions without saving note bodies or keys.
This mapping is chosen by the local operator. Do not share the page or key. Preview and confirm each local operation. Resume is restricted to
empty queue phases. Revoke ends this session only. Runner permissions and budget changes require a fresh
owner plan; there is no shell, approval or permission elevation via HTTP. Unknown delivery requires inspection.

## Provider client lab

`python3 -B -m sandbox.client_lab --out report.json` starts the real Provider app on loopback with a transport
double (not Dot) and checks each client's wire shape: auth, models, tool loop with a fresh local value,
duplicates, streaming, concurrency, cancellation, scoped unknown delivery, unsupported parameters, bindings and
the size limit. Submitted turns continue draining after a client disconnect; a confirmed terminal result can be
replayed from the same idempotency key without a second send.

## Wiring overlays

`python3 -B -m sandbox.overlay_check --target OWNER_CHECKOUT --patch wiring.patch --manifest wiring-manifest.txt
--json` checks whole-file and individual hunk applicability without changing the target. `--map` renders the
layer/function conflict map into repository-root `CONFLICTS.md`.

## Rollback

Stop the candidate and return to the previous checkout and its separate state. Preserve unresolved claims;
never reuse a stale pre-send database after a real turn. Inspect the original conversation before any retry.
For code only, use `git apply --reverse --check complete.patch` before reversing in a clean checkout.
Bare quickstart and `--check` do not recover or delete partial runs. `--recover` or a new `--yes`
moves interrupted artifacts to `recovered-*` in the same private state directory for manual inspection.
A lost or damaged checkpoint HEAD or receipt requires manual reconciliation; never resume an older copy.
Quickstart `--undo` needs an earlier, different configuration. Use a fresh private directory for this
candidate; older unmarked fixture directories are not adopted or removed. Back up memory privately before a schema migration.
