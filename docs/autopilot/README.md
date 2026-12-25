# Dot Sandbox Autopilot

**Offline candidate.** Record a goal, follow its state and review its history on one machine. `start` saves a local task. It does **not** send a message to Dot, copy your project, start a background worker, run a test suite or export a fix. You can close the terminal and reopen the saved record. Nothing continues working on it merely because it was queued.

Use the [launcher guide](install.md) for requirements, installation and removal. The pinned v0.6.0 [Core quick start](../../README.md#try-a-local-demo) is a separate workflow. Neither the old demo nor a local CLI test establishes a live connection.

## Try a local task

Start in a complete reviewed checkout on Linux with Python 3.11+. Use a **fresh private directory** outside Git, sandbox mounts and synced folders. Stop if the directory already exists or cannot be created.

```sh
export DOT_SANDBOX_AUTOPILOT_ROOT="$HOME/dot-sandbox-46-state"
mkdir -m 700 "$DOT_SANDBOX_AUTOPILOT_ROOT"
```

Use the same absolute state root and user for subsequent commands, including after opening another terminal. If unset, the default is `~/.local/state/dot-sandbox`. Set the Autopilot variable explicitly; do not rely on Core’s `DOT_HOME`. Even `status` can initialize the local database under `autopilot/state.sqlite3`. This is private application data: the task journal and the separately stored goal can be sensitive. Do not copy the state directory into the task or send it to an agent.

```sh
sh ./dot-sandbox autopilot status --json &&
  printf '%s\n' 'Fix the addition error in sums.py. Keep the public API unchanged. Run the existing addition tests.' |
  sh ./dot-sandbox autopilot start my-bot --profile Standard --mode Standard --json
```

Read the returned `task_id` and `state`. An accepted goal can be `CREATED` (queued) or `NEEDS_INPUT` (clarification required). Inspect the reason before proceeding. A project name is a local identifier, **not** permission to access a directory. Use 1–48 lowercase ASCII letters, digits or hyphens, starting with a letter or digit.

If the goal needs clarification, use `inspect` to read the question. The local CLI has no command to answer or approve it. Do not edit the database, overwrite the saved goal or try to clear the hold with pause and resume. If a start was interrupted, look for the recorded task in `status` and `history` before deciding what to do. Starting again creates a **new ID**, not a retry of the original request.

For interactive entry run `sh ./dot-sandbox autopilot start my-bot` and type a single line. For a reviewed UTF-8 file use `sh ./dot-sandbox autopilot start my-bot --goal-file ./goal.txt`. Use a private regular file you own (mode 0600), without links or parent traversal. The CLI refuses files writable by the group or by others, even if you own them. The limit is 16,384 UTF-8 bytes. `--goal TEXT` and `--goal-file FILE` are mutually exclusive. Command arguments may appear in process listings and shell history. Keep credentials and personal data out of **all** inputs.

For multi-file work, plans, checkpoints and Native MCP, see [Trusted tasks](trusted.md).

## Inspect and control a task

The examples use the optional private `dot-sandbox` launcher. If it is not on PATH, use its exact installed path or substitute `sh ./dot-sandbox`. Replace `TASK_ID` with the returned 32-character lowercase hexadecimal ID. These commands are choices, not a script to run in sequence.

| Command | What it tells you or changes |
| --- | --- |
| `dot-sandbox autopilot start my-bot` | Read a goal from the terminal or stdin and save a new local task. |
| `dot-sandbox autopilot status` | List tasks in this state root. |
| `dot-sandbox autopilot inspect TASK_ID` | Check state, version, route, policy, effective limits and blocking reason. |
| `dot-sandbox autopilot pause TASK_ID` | Pause eligible work. A queued task can move from CREATED to PAUSED. |
| `dot-sandbox autopilot resume TASK_ID` | Reconcile paused work. For a paused new task, RECOVERING leads to ANALYZING, not a send. |
| `dot-sandbox autopilot cancel TASK_ID` | Cancel eligible local work. CANCELLED is terminal, not a successful result. |
| `dot-sandbox autopilot history TASK_ID` | Read the ordered event sequence without raw event bodies. |
| `dot-sandbox autopilot report TASK_ID` | Read report status. NOT_RUN means no check ran; UNAVAILABLE means the CLI cannot verify a result. Neither is a pass. |

Add `--json` after the action or its arguments for machine-readable output. Exit 0 means the command succeeded, **not** that the task is complete. Errors: 2 invalid input, 3 task not found, 4 state conflict, 5 unavailable. Check the user and state root for a missing ID; inspect state and history for a conflict. If a previous send has an unknown outcome, reconcile it before any retry. Do not submit a duplicate task or bypass a pending decision.

### When a command stops

A malformed reply or an unrecognized diagnostic returns `unavailable` instead of displaying private data. A local write may already have happened. Check `status`, then `inspect` and `history`; do not launch the goal again as a probe.

A coordinator, not the CLI, can use `Supervisor.reserve_prepared` to commit the RUNNING transition, the intent and the budget debit together. This requires an independently checked attempt binding, availability and any required approval. The operation does not send anything. If its result is uncertain, reconcile the existing intent before taking any action.

For an old `pre_send` stop with **no** reservation, ordinary `resume` is not a recovery shortcut. A trusted coordinator may use `Supervisor.cancel_unsubmitted` only with the matching attempt binding and independent evidence that writers stopped and nothing was submitted. This closes the attempt as CANCELLED. It neither restarts work nor refunds a budget. If any evidence is missing, keep the hold and ask the operator.

## Defaults and limits

The default is **Standard** mode, **Standard** profile, route **direct**. This is a routing policy, not a claim about a model, remaining quota or an active session. There is no automatic delegation or model fallback. Profiles cap work as follows; `inspect` shows effective values. One MiB is 1,048,576 bytes.

| Profile | Time (s) | Stages | Attempts per stage | Tool calls | Transfer (MiB) | Workspace (MiB) | Parallelism |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Conservative | 900 | 3 | 1 | 50 | 8 | 128 | 1 |
| Standard | 2700 | 8 | 2 | 150 | 32 | 256 | 1 |
| Extended | 7200 | 16 | 3 | 300 | 64 | 512 | 1 |

Quick, Standard, Deep, Research, Continuous and Custom are policies, not separate engines or permission grants. A mode cannot raise a ceiling. Research is for read-only work. Continuous does not start a live queue in this build. Missing usage evidence is not zero usage.

## Review and trust boundaries

The CLI saves tasks, but it does not dispatch a queue. A real run would need an approved committed selection, a disposable workspace, a separate authorized sender, stopped writers and independent checks against a fresh baseline. Never give an agent the original checkout, protected checks, credentials or Docker socket. MCP supplies tools, not message delivery.

A verified export must bind `changes.patch`, `tests.log` and `result.json` to the current source, task and attempt. Inspect the patch and test coverage yourself. Only PASSED for every required check can support completion. FAILED, UNAVAILABLE, INCONCLUSIVE and NOT_RUN do not. Recheck after any change. This local CLI does not create that evidence or merge, push or deploy code.

[Public Bridge](../public-bridge/README.md) and [Hermes Tools](../hermes-tools/README.md) are optional and off by default. Each needs its own review and approval. Clean Linux installation, a personal Dot session, external HTTP clients, live Hermes permissions, queue execution and crash recovery on a real project remain separate acceptance work.
