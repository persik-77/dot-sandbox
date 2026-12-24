# Advanced features

Run these examples from the folder containing `./dot-sandbox`. [Back to setup](../README.md#local-setup).

Run `sh ./dot-sandbox --help` for all commands. In an interactive terminal the bare launcher opens the dashboard.

|Mode|Agent access|Operator decision|
|---|---|---|
|Review|Read selected snapshot files only|Check findings and evidence|
|Fix|Edit a disposable copy|Review minimal patch and protected checks|
|Build|Edit and add within approved export scope|Check new behavior and contracts|
|Optimize|Measure and change a disposable implementation|Compare performance and correctness|

The agent cannot modify the original checkout through these mounts. Writable tasks can execute untrusted code inside the offline container. Export scope controls what can be accepted. Never include secrets. Inspect all artifacts before sharing or applying them.

## Setup and verification

If `python3` is 3.10, the launcher selects an available newer Python (for example `python3.11`). On Debian/Ubuntu, `sh ./dot-sandbox setup --install` explicitly opts in to installing prerequisites. To build and check separately, run `sh ./dot-sandbox setup --build`, then `sh ./dot-sandbox setup --check`. Run `sudo python3 -I -B smoke.py` to repeat the demo.

For signed upgrades and rollback, read [Verify the source archive](../README.md#verify-the-source-archive). Never trust a signing key just because it came with a download.

For new tasks, export applies the patch to a fresh copy of the prepared baseline and runs the saved check in an offline, read-only snapshot. The snapshot contains source files, not project Git metadata or task notes. If a test needs to write temporary files, use `/tmp`.

Run `sudo sh ./dot-sandbox export ./my-task --resume` to reuse a passing test suite if the inputs and artifacts still match. Otherwise, export runs the check again. Older tasks can still be exported; prepare a new task for snapshot verification and resume.

## Keep control tests separate

Use `--check-include` when the final test itself should not be editable by Dot. For example, with a committed `test_sums.py` that imports `sums`:

```sh
sudo sh ./dot-sandbox prepare /path/to/source ./my-verified-task \
  --include sums.py --check-include test_sums.py \
  --operator-gid "$(id -g)" --task 'Fix the addition regression' \
  --check 'cd /checks && PYTHONPATH=/workspace python -B -m unittest -q test_sums'
```

Those files are not visible to the agent during editing. Export mounts them read-only at `/checks`; the check command must use them from there. This prevents edits to the test files themselves, not all ways for a bad patch to pass a test. Review the patch and log before applying them. `TASK.md` and `output/` are excluded from patches.

Do not mount host home, a live checkout, production state, credentials, or the Docker socket. Give UID/GID `65532:65532` write access to the copy only. Never share that mount between mutually untrusted jobs.

## Named project shell, scopes and checkpoints

Register a repository with explicit committed paths, protected checks, scopes and a task. A trailing slash on a scope means descendants; without it the scope matches one exact path. `--profile` selects a local image family; override the tag with `--image`. Run the following in the project shell of this checkout, substituting your absolute repository path:

```sh
sh ./dot-sandbox shell
# Inside the project-only shell:
dot project add my-bot /absolute/path/to/repo \
  --include src/bot.py --edit src/bot.py --new src/helpers/ \
  --check-include tests/test_bot.py --check 'PYTHONPATH=/workspace/src python -B -m unittest discover -s /checks/tests -q' \
  --profile base --mode fix --task 'Reproduce and fix the reported behavior'
dot project list
dot start my-bot --local
```

Exit the shell to return to your original command resolution, including Graphviz `dot`. Nothing changes your login shell, its startup files, or a global alias. To opt in to an independent user command, run `sh ./dot-sandbox setup --install-cli` without sudo. It installs only `dot-sandbox` in your user bin, never overwrites an existing file, and does not edit PATH. Then `dot-sandbox shell my-bot` opens at the saved checkout; use `dot start my-bot` inside it.

`start --local` prepares a new protected copy; other starts open its named connector session. Prepare uses sudo when needed to set the isolated UID. Fix/Build/Optimize/Research provide mode-specific task rules. Review uses `--mode review --review-profile PROFILE` and no edit or creation scopes; see [Review](review.md). Legacy `prepare`, `demo`, `connect`, `workspace`, `doctor` and `export` remain available.

Scope checks at export are authoritative; they do not prevent an agent from editing its disposable worktree during a task. Export does not apply the agent's changes to your repository. Private token formats and obvious credential assignments are checked before sharing; there is no guarantee of finding every secret. Review selected committed bytes and stop the editor before reconnecting or checkpointing.

## Sessions, checkpoints and receipts

Use distinct names and distinct tunnels for simultaneous tasks. See the [remote guide](../remote/README.md) for private onboarding and recovery. No credentials are needed to prepare, checkpoint, or review locally.

```sh
sudo sh ./dot-sandbox checkpoint save /absolute/task first
sudo sh ./dot-sandbox checkpoint history /absolute/task
sudo sh ./dot-sandbox checkpoint restore /absolute/task first /absolute/new-task
sudo sh ./dot-sandbox export /absolute/task
sudo sh ./dot-sandbox compare /absolute/task/result-A /absolute/other-task/result-B --verify
sudo sh ./dot-sandbox branch /absolute/task/result-A /absolute/repo review-fix --confirm review-fix
```

Restore requires a new disposable path. Reopen the restored task and read `output/RESUME.md` and the saved progress, tasks, results and report notes if present. Notes are not a test receipt. `compare --verify` replays each saved patch in its own protected candidate with equivalent inputs, image, test command and verifier. `branch` checks the protected passing receipt and uses an isolated Git index; it creates a new local ref only after exact confirmation. It does not check out the branch or push. Use privileged task commands only as a trusted operator.

Export produces `changes.patch`, `tests.log` and `result.json`. Read automatically recorded relay measurements with `dot-sandbox metrics --session my-bot`. Use `export --metrics-session my-bot` for standard configuration, or pass `--metrics` the path printed by `dot-sandbox metrics --session my-bot --path` (use this for a custom XDG directory under sudo). No metric is fabricated if no validated record is supplied. Response bytes are not tokens or billing data.


## Review a project without edits (optional)

Use the [read-only Review guide](review.md) to let Dot list, read, and search a manually approved Git snapshot of one project. Review does not expose the live checkout, file edits, or command execution.

## Use Dot Sandbox with Hermes (optional)

Tell Hermes: “Fix the failing parser test using Dot Sandbox. Give me the verified patch and don’t modify my checkout.”

With this workflow configured, Hermes prepares a disposable copy of the selected files, sends the task to your Dot, and independently verifies the returned patch. You review the diff and test results in Hermes. No need to open ChatGPT yourself for each task.

**One-time setup:** connect Dot Sandbox in ChatGPT, sign in through a browser Hermes can control, and select the Dot chat and sandbox plugin Hermes should use. Hermes sends the message through the browser, not through a Dot API. This repository does not install or configure the Hermes browser workflow for you.

## Build from source

```sh
docker build -t dot-sandbox:local .
```

The build downloads Git and ripgrep from Debian and installs Python wheels pinned by version and hash. Debian packages are not pinned, so builds are not byte-for-byte reproducible. If Docker runs with `--bridge=none`, add `--network=host` to **the build only**.

## Local checks and other MCP clients

A client on the same machine can launch the sandbox directly. No ChatGPT account, tunnel ID, or OpenAI key is needed for the sandbox itself.

```sh
sudo python3 -I -B smoke.py
sudo sh ./dot-sandbox demo ./demo-task
sudo sh ./dot-sandbox doctor ./demo-task/workspace
```

Point a local stdio MCP client at `sh /absolute/path/to/run.sh /absolute/path/to/demo-task/workspace`. The client must be able to traverse the host path and run Docker. Ask it to read `TASK.md`, fix the addition bug, and run the test. Then run `sudo sh ./dot-sandbox export ./demo-task` to get the patch and test log.

The smoke test checks read → failing test → patch → passing test → exact Git diff. It also checks denied reads and writes outside the workspace, a non-root UID, a read-only container root, loopback-only networking, and absence of the Docker socket. It does not configure a ChatGPT account.

## Offline profiles

Run `sh ./dot-sandbox env list` to see local targets. For a saved project use `sh ./dot-sandbox env auto NAME` to preview the selection, then add `--build` on a trusted build machine with registry access. This builds a toolchain, not arbitrary dependencies from your checkout. The named project uses the inspected image ID only after offline checks. Review keeps its read-only runner.

|Source build target|Additional tools|
|---|---|
|python / telegram|pytest, Ruff and mypy / also aiogram, Pyrogram and Redis client|
|javascript / typescript|Node, npm and pnpm / also TypeScript, ESLint and Vitest|
|frontend / browser / fullstack|React, Next and Vite / also Playwright and Chromium / combined with Python tests|
|go / rust / database|Go / Rust and Cargo / SQLite CLI|

The web profiles include a read-only dependency tree for both bundled examples. See the [offline build commands](../examples/fullstack/). Native build and runtime limitations are listed in [compatibility](compatibility.md). The following original profiles remain available:

| Profile | Extra tools | Image tag suffix |
|---|---|---|
| `base` | Git, ripgrep, Python standard library | none |
| `python-tests` | pytest and its pinned Python dependencies | `-python-tests` |
| `pdf-ocr` | Poppler and English Tesseract OCR | `-pdf-ocr` |

Use the loaded profile image with `DOT_SANDBOX_IMAGE`, e.g. `sudo env DOT_SANDBOX_IMAGE=dot-sandbox:python-tests sh run.sh /absolute/path/to/workspace`. For a source build, use `docker build --target python-tests -t dot-sandbox:python-tests .` and substitute that tag. The executor never installs dependencies at runtime. CI runs a real pytest test and renders and recognizes a fixture PDF with networking disabled. The native CI workflow exercises both amd64 and arm64; use a native image on your machine.

### Offline project dependency image

Point `sh ./dot-sandbox build-env --lock LOCK --wheel WHEEL --image my-bot:local` at an already available exact SHA-256 lock and explicit wheel files (repeat `--wheel` as needed). The build uses a temporary wheel-only context, an already loaded base, disabled build networking, no index and no project checkout or credentials. Select the image via `project add --image my-bot:local`. Runtime remains offline.
