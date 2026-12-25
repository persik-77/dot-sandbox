# Configured projects in 0.7.1

Use the full checkout or preview tarball, Linux, Python 3.11+, Git and a trusted local Docker Engine with cgroup limits. No model or account is required for the offline example. There is no host command fallback. A task has one ordered plan: freeze selected Git inputs, optionally reproduce the failure, run an executor, check its changes, replay the patch and repeat the checks. The original is never written by the runner.

## Source modes

The default is `"source_kind": "git"`. For a normal folder without `.git`, set `"source_kind": "folder"` and use an absolute path outside the queue, config and temporary directory. The same file grants, image, limits, executor and independent replay apply. Only selected files are checked for changes, never the entire folder. Review the patch against those same inputs. See the [plain folder instructions](../../README.md#use-a-plain-folder-without-github-or-a-source-repository).

## Run the offline example

From the top of the extracted archive, after building the base image as described in the [quick install](../../README.md#quick-install), use a fresh directory. This example creates its own tiny repository. The command executor below is a deterministic edit, not an AI model.

```sh
set -eu
umask 077
demo=$(mktemp -d "$HOME/dot-project.XXXXXXXX")
export DOT_SANDBOX_AUTOPILOT_ROOT="$demo/state"
git init -q "$demo/source"
printf '%s\n' 'print("old")' > "$demo/source/app.py"
git -C "$demo/source" add app.py
git -C "$demo/source" -c user.name=Example -c user.email=example@example.invalid commit -qm base
image=$(docker image inspect --format '{{.Id}}' "${DOT_SANDBOX_IMAGE:-dot-sandbox:local}")
python3 - "$demo" "$image" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
plan = {
    'source': str(root/'source'), 'image': sys.argv[2],
    'files': ['app.py'], 'editable': ['app.py'], 'create': [],
    'prepare': [], 'build': [], 'timeout': 300, 'attempts': 2,
    'executor': ['python', '-c', 'from pathlib import Path; p=Path("app.py"); p.write_text(p.read_text().replace("old","new"))'],
    'regression': True,
    'checks': [{'id': 'greeting', 'argv': ['python', 'app.py'], 'stdout': 'new\n'}]
}
(root/'plan.json').write_text(json.dumps(plan))
PY
./dot-sandbox autopilot start demo --config "$demo/plan.json" --goal 'Change the greeting in app.py and verify the resulting output.' --json
./dot-sandbox autopilot run --all --json
./dot-sandbox autopilot status --json
git -C "$demo/source" status --porcelain
```

Expect `CREATED`, then `COMPLETED`, then an unchanged repository. Use `./dot-sandbox autopilot run TASK_ID` instead of `--all` to process just one local job. `--all` takes the current configured offline queue in creation order, not plain saved goals or direct tasks. It runs in the foreground. Nothing installs a daemon. Only one runner can drain a state root at a time.

## Define another stack

Keep the trusted JSON file and private state outside the project. Reject repository-supplied configuration. The file must be owned by you and not writable by others (maximum 16 KiB). Use Standard or Custom mode. Commands are argument vectors, not host shell strings. Pin the full local `sha256:` image ID. Use a reviewed, credential-free image containing `python`, GNU `timeout` and the tools you need, with no volumes or external services. If Docker or the image is unavailable, inspect the task and supply a working configuration in a new task. There is no automatic pull or network preparation.

- `source`: absolute, non-aliased path to the checkout or plain folder. `files`: exact UTF-8 paths (committed in Git mode), up to 256 and 4 MiB total. No hidden paths, credentials, links, opaque files or dirty selected files. Review each path and its contents yourself; secret patterns are not exhaustive. Only `editable` files may change. `create` lists optional new regular files. No deletions, renames or mode changes.
- `executor`: an offline argv runs in a writable tmpfs copy. It receives JSON on stdin (`goal`, `attempt`, `attempt_id`, `editable`, `create`, `failed` check IDs). Each correction starts from the original snapshot. Keep build artifacts outside this tree. Use an image with your own offline tool to interpret free-form goals.
- `prepare`: up to 8 offline commands before the executor and each check. `build`: up to 8 before each check. Checks run separately with a read-only candidate; write outputs under `/tmp`. All commands run without host environment, Docker socket or network access, with one CPU, 512 MiB memory, 128 processes, and a shared `timeout` of at most 300 seconds per job. A clean container is used for each run. Provision dependencies in the trusted image first.
- `checks`: 1–16 distinct named probes with an `argv` and exact nonempty `stdout` including final newline. Require exit 0. Optional `failure` specifies the exact expected stdout of an exit-1 assertion failure. Unknown exits stop the job. With `regression: true` the original must fail a check. Use a protected test adapter that asserts exact test identities and counts and rejects skipped tests before reporting its fixed output. Matching text alone does not authenticate a project-supplied test runner. Expected answers stay outside the executor. `attempts` defaults to the profile ceiling (1 Conservative, 2 Standard, 3 Extended) and can only be lowered.
- TypeScript example: `build: [["tsc","--outDir","/tmp","app.ts"]]`, check `argv: ["node","/tmp/app.js"]` in a TypeScript image. For mixed projects add a separate `python` check. For another stack use its own argv, e.g. `["awk","{print $1}","label.txt"]` and the appropriate image. No core edits.

## Trusted project task (Preview)

A Trusted task is off by default and applies to one task or one plan. See [Trusted tasks](trusted.md).

## Optional direct task (experimental)

Use a separate dedicated paired Chrome display, never a busy chat. Requires Linux AT-SPI, system Python with PyGObject, xclip, xdotool and the [provider pairing prerequisites](../../provider061/README.md). Pair manually as the display owner; do not run the provider concurrently. Only on that machine, set `executor` to the string `direct` and `display_hash` to the exact 64-character digest from the private pairing file `display` in the provider state directory. Never include a key. The task must be submitted individually with `./dot-sandbox autopilot run TASK_ID --share-with-dot`. This grants sharing of **all selected files**, goal, allowed paths, attempt identity and failing check IDs for that task and its configured corrections. Only use sanitized inputs. A direct message asks Dot for text edits, not a helper model or shell actions. No automatic switch to a different display, executor, or profile. Unknown layouts, unconfirmed sends and malformed replies stop execution. The direct prompt is bounded to 45,000 characters; the chat can retain data. Live behavior requires separate acceptance.

## Inspect and recover

Use `autopilot inspect TASK_ID`, `history TASK_ID` and `report TASK_ID` with the same state root. Each intent is recorded before execution. If interrupted, inspect the existing attempt before doing anything else. An uncertain run moves to `NEEDS_INPUT` when rechecked, never to a second submission. Pause/cancel are local controls; they do not prove a remote action stopped. No export is authoritative without `COMPLETED` and a passing report. A changed or missing artifact invalidates the report. Review `changes.patch`, `tests.log` and `result.json` under `$DOT_SANDBOX_AUTOPILOT_ROOT/autopilot/exports/TASK_ID/`. Check the recorded commit, run `git apply --check` in a clean copy, and review the patch manually. No automatic push, merge, or deployment.
