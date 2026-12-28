# Trusted tasks (Preview)

A Trusted task lets one worker change several files of an approved project in a private copy, run the project's tests in containers and export a verified patch. Your project is never changed. The ordinary Sandbox and Autopilot work as before, and an update adds no permissions.

This mode needs Linux, the full source, a local Docker Engine with seccomp, and cgroup v2 with memory, swap, CPU and process limits. A live ChatGPT Dot session has not passed acceptance yet.

## Run a task

Keep the registry in a private directory (mode 0700) outside the project. `STATE` below is its absolute path.

1. **Register the project.** Use `add-git` for a clean local checkout or `add` for a plain folder. Name every file that the worker may read.

   ```sh
   ./dot-sandbox projects STATE init
   ./dot-sandbox projects STATE add settings /absolute/project settings/store.py settings/preferences.py tests/test_settings.py
   ```

2. **Check the host** with the image that will run the tests. It must be a local image ID. Exit 0 and `"trusted_ready": true` mean that a real container proved its isolation, limits and stop control.

   ```sh
   ./dot-sandbox projects STATE doctor sha256:IMAGE_ID
   ```

3. **Issue a grant.** It lasts up to 3600 seconds and serves one task or plan. New and deletable files need their own lists. To move a file, list the old path under `--delete` and the new one under `--create`.

   ```sh
   ./dot-sandbox projects STATE grant settings REVISION worker fix1 1800 edit-copy \
     settings/store.py settings/preferences.py tests/test_settings.py --create tests/test_restart.py
   ```

4. **Write a private plan file** (mode 0600) outside the project:

   ```json
   {
     "source": "/absolute/project", "source_kind": "folder", "image": "sha256:IMAGE_ID",
     "files": ["settings/store.py", "settings/preferences.py", "tests/test_settings.py"],
     "editable": ["settings/store.py", "settings/preferences.py"],
     "create": ["tests/test_restart.py"], "tests": ["tests/test_restart.py"],
     "checks": [{"id": "units", "profile": "python-unittest"}],
     "executor": "mcp",
     "trusted": {"state": "STATE", "project": "settings", "actor": "worker", "task": "fix1"}
   }
   ```

5. **Preview, then approve exactly that plan.** The preview lists the revision, readable and writable files, commands, network, limits, outbound data and the stop command. It starts nothing. Any later change to the plan, source or grant gives a different digest.

   ```sh
   ./dot-sandbox autopilot preview settings --config plan.json
   ./dot-sandbox autopilot start settings --config plan.json --approve DIGEST --goal 'Keep the theme after a restart.'
   ```

6. **Do the work** with one of the two executors below, then read `autopilot report TASK_ID`. The export in the Autopilot state directory has exactly `changes.patch`, `tests.log` and `result.json`. Review the patch and apply it yourself.

## Choose an executor

| `executor` | Who edits the code | How it starts |
| --- | --- | --- |
| `"mcp"` | A Native MCP client, or Dot through [your private tunnel](#connect-a-private-tunnel) | The client runs `./dot-sandbox autopilot mcp TASK_ID` |
| `["program", "argument"]` | Your offline program in a container | `./dot-sandbox autopilot run TASK_ID` or `run --all` |

**Native MCP.** The command is a stdio server for one client and one task. It opens no port. The first connection runs the baseline checks before it answers. The tools read, search, create, edit and delete within the grant, run the owner's checks, save and restore checkpoints, show the diff and status, cancel and export. A second client for the same task is refused. After a disconnect start the command again: the working copy is kept, and a repeated `operation_id` returns the first result. `run_checks` returns the recorded result for an unchanged copy; pass a new `operation_id` to run it again. A finished export is never made twice. Until a client connects, `inspect` says that the task waits for a session. The [existing one-task server](../native-mcp074.md) is unchanged and nothing switches to this one by itself.

**Offline program.** It receives JSON on stdin with the goal, scope, attempt number and sanitized output of the failed checks. Each attempt continues the last saved copy. The task fails early when an attempt repeats the same copy and the same failed checks.

## Connect a private tunnel

Start with a task whose `executor` is `"mcp"`. Stop any other tunnel client that uses the same tunnel ID: OpenAI supports only one per ID with a stdio server. Then create a separate profile, so the existing one stays available:

```sh
tunnel-client init --sample sample_mcp_stdio_local --profile dot-trusted --tunnel-id "$DOT_TUNNEL_ID" \
  --mcp-command "env -u CONTROL_PLANE_API_KEY $PWD/dot-sandbox autopilot mcp TASK_ID" --health-listen-addr 127.0.0.1:0
tunnel-client doctor --profile dot-trusted
tunnel-client run --profile dot-trusted
```

Wait until `autopilot inspect TASK_ID` shows `RUNNING`. Then refresh the tools of the connector in ChatGPT and start a new chat. ChatGPT can keep the tool list of the server that used this tunnel before. Such a call is refused without a change, and the answer says what to refresh.

Two protocols are accepted by default, each with its own rules:

| Protocol | Before the first tool call |
| --- | --- |
| MCP 2025-06-18 and 2025-11-25 | `initialize` and `notifications/initialized`, once per process |
| MCP 2026-07-28 | Nothing. Every request must carry its version and capabilities in `_meta` |

Everything else is refused with `Invalid lifecycle`. `projects STATE activity TASK_ID` then shows `call without initialize`. Tunnel clients before 0.0.15 can cause this after a reconnect: update the client first. If you cannot, add `--legacy-tunnel` before `TASK_ID` in the command above. The server then also accepts calls without `initialize`, a second `initialize` and reused request IDs. The option works only on private pipes and only for that process. The grant, file scope, expiry, revocation and limits are checked in every case. Everyone who can use the tunnel acts as the granted worker.

If a check takes longer than the tunnel waits, its result is recorded. Repeat the same call. While it still runs, the answer says so.

## Checks

| `profile` | Command | The image needs |
| --- | --- | --- |
| `python-unittest` | `python -m unittest discover -s tests` | Python |
| `python-pytest` | `python -m pytest tests` | Python and pytest |
| `node-test` | `node --test` | Python, for the runner, and Node.js |

A profile passes only if at least one test ran and none failed. Other languages can use a fixed `argv` and `stdout` check. Files in `tests` must fail without the fix and pass with it. With `"regression": true` an existing check must fail before the work starts. A Trusted plan needs at least one of the two. Leave existing tests out of `editable` so the worker cannot weaken them. Project code runs in the same process as its tests, so a pass is evidence, not proof against hostile code.

Containers have no network. Put dependencies in the image beforehand.

## Plans with several steps

Replace `editable`, `create`, `tests`, `checks` and `executor` with a `steps` list. Each step has its own `id`, `goal` and these fields. `after` names earlier steps.

```json
"steps": [
  {"id": "fix", "goal": "Keep the theme after a restart.", "editable": ["settings/store.py"], "...": "..."},
  {"id": "document", "after": ["fix"], "goal": "Describe the store.", "editable": ["settings/store.py"], "...": "..."}
]
```

```sh
./dot-sandbox autopilot preview settings --config steps.json
./dot-sandbox autopilot plan settings --config steps.json --approve DIGEST
./dot-sandbox autopilot run --all
./dot-sandbox autopilot progress PLAN_ID
```

One approval covers the whole plan. `run --all` then starts every eligible step without another command, except steps that need a client. A step starts only when every earlier step has a verified export that still matches its receipt. It works on their results, and its patch contains all changes since the original. To let it edit a file that an earlier step created, list that file in its `create`. A failed step blocks only the steps that depend on it. One grant covers the whole plan, is never renewed and must not expire before it ends.

These optional fields go next to `steps`. The preview shows them, and a later change needs a new approval:

| Field | Effect | Default |
| --- | --- | --- |
| `"parallel": 2` | Runs up to 1–4 independent steps at once. Their `editable`, `create` and `delete` lists must not overlap | 1 |
| `"recover": 1` | After a crash, or while Docker is unavailable, the next `run --all` continues an offline step from its saved copy up to 0–3 times. Each new attempt counts against `attempts`, so set at least 2 | 0 |
| `"integrate": {"id": "all", "checks": [...]}` | Adds a last step that joins the results, repeats these checks on the combined files and exports one cumulative patch. `after` can limit it to named steps | none |
| `"resources": "medium"` | [Limits](#limits) of every worker | `"small"` |

Each step has its own copy. The join follows the plan order, not the order in which steps finished. If unrelated steps changed one file in different ways, the join stops and lists the paths in `projects STATE activity`. Nothing is dropped or exported. Create a new plan where one step depends on the other. Review and apply the patch of the `integrate` step; the exports of single steps are receipts.

With `parallel` set, connected Native MCP sessions use the same places as the queue. One session serves one task, so steps for a client need one client each.

### What a step is waiting for

`progress` shows a status and the next command for every step, and the last verified step of the plan. It reads local state and does not ask the model.

| Status | Meaning |
| --- | --- |
| `working`, `queued` | Running now, or ready for `run --all` |
| `waiting_for_client` | A Native MCP client must connect or continue. Without a call for a minute an open session is also shown this way |
| `waiting_dependency` | An earlier step is not finished |
| `retry_delay` | An approved automatic continuation is due after a short delay |
| `ambiguous_delivery` | An attempt was interrupted. Inspect it, then use `recover` or `cancel` |
| `blocked` | The reason is in `inspect`, or an earlier step cannot finish |
| `paused`, `failed`, `cancelled` | Stopped by you, by the checks, or for good |
| `verified` | The export exists and matches its receipt |

### What continues by itself

| Interruption | Continues by itself | Your action |
| --- | --- | --- |
| Runner killed during an offline step | With `recover`, at the next `run --all` | Start `run --all`. Sandbox installs no background service |
| Docker unavailable before an attempt | With `recover`, after a delay | Restore Docker |
| Native MCP server or tunnel restarted | The copy, checks and receipts are kept. A repeated `operation_id` changes nothing | Restart the client if it does not reconnect |
| The model ended its turn | No | Ask it to continue. Sandbox cannot start a turn |
| Grant revoked or expired, source changed | No | Issue a new grant and create a new plan |

## Stop, restart and recover

| Command | Effect |
| --- | --- |
| `autopilot cancel TASK_ID` | Ends one task for good |
| `autopilot pause TASK_ID` | Stops the task. Continue with `recover` |
| `projects STATE stop task TASK` | Revokes the grant and removes its containers |
| `projects STATE stop executor ACTOR` or `stop all` | Revokes all matching grants and refuses new ones |
| `projects STATE allow executor ACTOR` or `allow all` | Allows new grants again. Revoked grants stay revoked |
| `projects STATE activity [TASK]` | Shows who did what, what was refused and why |
| `autopilot checkpoints TASK_ID [--restore N]` | Lists or restores the private copy, never your project |
| `autopilot recover TASK_ID` | Returns an interrupted task to the queue |

These commands do not need the model to respond. A running container is checked about twice a second against the grant and the registered files. Revocation, expiry, cancellation or a changed source stops it and blocks the export.

If Docker is unavailable, a queued task is held as `NEEDS_INPUT` before any attempt. Restore access and use `recover`. A Native MCP session is refused instead and its task does not change. A revoked or expired grant is reported as such, with or without Docker.

After a crash the next `run` removes leftover containers and holds the interrupted task as `NEEDS_INPUT`. It is never replayed by itself. `recover` checks that nothing still runs and that the grant and source are valid, then continues from the last checkpoint with the remaining attempts. If the runner is killed and nobody starts it again, its container can run until the task timeout.

The activity log keeps the last 5,000 events without file contents. The state directory holds source code. Keep it private.

## Limits

Every worker has finite limits. `resources` selects them for the whole plan or task:

| | `small` | `medium` | `large` |
| --- | --- | --- | --- |
| CPUs | 1 | 2 | 4 |
| Memory, no swap | 512 MiB | 2 GiB | 8 GiB |
| Processes | 128 | 256 | 512 |
| Temporary disk, part of memory | 128 MiB | 512 MiB | 2 GiB |
| Longest run | 300 s | 900 s | 1800 s |
| Check runs per session | 64 | 128 | 256 |
| Changes per session | 512 | 1024 | 2048 |

Output is limited to 4 MiB, and a task to 256 files and 4 MiB of source, in every profile. A custom profile is an object with any of `cpus`, `memory_bytes`, `processes`, `tmp_bytes`, `output_bytes`, `files`, `source_bytes`, `timeout_s`, `checks` and `edits`. The rest comes from `small`, and nothing can exceed `large`. `timeout` and `attempts` in the plan can only lower the result.

If you set `resources` or run steps in parallel, the host must have enough CPUs and total memory for all parallel workers together. Otherwise the task is held before any attempt. Free memory is not measured. No profile adds a network, a host folder, the Docker socket or privileges.

Text that looks like a secret is refused in inputs, edits, patches and logs, and check output that contains it is withheld. This is pattern matching, not a guarantee. Do not grant files with secrets.

Not supported: binary files, links, file mode changes, network access during a task, and writing to your project. On Windows this mode was tested only inside the WSL2 VM. On macOS it was not tested in a hardware-virtualized VM. It does not run natively on either.

## Upgrade and return to 0.9.0

Existing tasks, plans and receipts work unchanged. The database format is the same, and plans without the new fields keep their 0.9.0 form. Preview an unstarted plan again, because its approval digest now also covers the limits.

Before you return to 0.9.0, finish or cancel plans that use `parallel`, `integrate`, `recover` or `resources`. The older version does not know these fields. Back up the state directory first.
