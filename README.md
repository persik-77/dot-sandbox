# Dot Sandbox

Let an MCP client work on a disposable copy of selected Git files. Review the patch and test log before changing your checkout. The Docker executor runs offline; building images and connecting a remote client are separate networked steps.

## Quick start · v0.4.0

Open a terminal on your Linux PC or VPS (amd64 or arm64). You'll need Python 3.11+, Git, Docker and sudo. Start in a folder that doesn't already contain a `dot-sandbox` directory.

```sh
git clone --branch v0.4.0 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

**Run the remaining commands from inside the `dot-sandbox` folder** unless a step says otherwise. If you already downloaded the project, skip `git clone` and open that folder first. Git's `detached HEAD` message is normal when downloading a specific release.

The version command should print `Dot Sandbox 0.4.0`. [No output or “No such file or directory”?](docs/troubleshooting.md#check-your-folder)

The demo needs no account. It should show a failing test, a fix, a passing test and the Git diff. Docker access is privileged; inspect the source first. Prefer a prebuilt image? See [verified archive restore](docs/compatibility.md#optional-offline-archives) if matching files are available. For signed upgrades and rollback, read the [v0.4.0 release notes](RELEASE_NOTES.md). Never trust a signing key just because it came with a download.

![Dot Sandbox](docs/cover.svg)

**0.4.0 operator guide** · [First project](docs/quickstart.md) · [Architecture](docs/architecture.md) · [Commands](docs/reference.md) · [Client adapters](docs/integrations.md) · [Compatibility and updates](docs/compatibility.md) · [Troubleshooting](docs/troubleshooting.md)

Run `sh ./dot-sandbox --help` for all commands. In an interactive terminal the bare launcher opens the dashboard.

|Mode|Agent access|Operator decision|
|---|---|---|
|Review|Read selected snapshot files only|Check findings and evidence|
|Fix|Edit a disposable copy|Review minimal patch and protected checks|
|Build|Edit and add within approved export scope|Check new behavior and contracts|
|Optimize|Measure and change a disposable implementation|Compare performance and correctness|

The agent cannot modify the original checkout through these mounts. Writable tasks can execute untrusted code inside the offline container. Export scope controls what can be accepted. Never include secrets. Inspect all artifacts before sharing or applying them.

Try the [offline bot](examples/python-bot/), [React form](examples/react/) or [full-stack calculator](examples/fullstack/).

[Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Social preview artwork](docs/social-preview.svg)

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)

[Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in an offline Docker container; OpenAI Secure MCP Tunnel connects ChatGPT without opening an inbound port.

## Requirements

- **PC or VPS:** Linux amd64 or arm64, Docker, Git, and Python 3.11+.
- **Storage:** Allow room for Docker layers, build cache and task copies. Web profiles include substantial dependencies.
- **Optional ChatGPT connection:** Requires Dot access and a workspace that allows custom MCP servers and tunnels.

## Connect ChatGPT Dot to your project

[Build from the checkout](#check-out-the-source-and-build-the-matching-image) → [Run the demo](#run-the-local-demo) → [Connect Dot](#connect-dot)

The first three steps run on your machine, with no ChatGPT account or OpenAI key. If you want to use Dot, [check your tunnel access](#prepare-the-openai-tunnel) before installing dependencies so you can catch account restrictions early.

### Check out the source and build the matching image

Start from this repository's trusted source checkout on Linux amd64 or arm64. Verify Python 3.11+ is available and run:

```sh
sh ./dot-sandbox setup --build
sh ./dot-sandbox setup --check
```

If `python3` is 3.10, the launcher selects an available newer Python (for example `python3.11`). Use the preflight diagnostics; on Debian/Ubuntu, `sh ./dot-sandbox setup --install` explicitly opts in to installing prerequisites. See [Docker's access setup](https://docs.docker.com/engine/install/linux-postinstall/#manage-docker-as-a-non-root-user). Docker access is effectively host admin access.

`setup --check` also checks the local image, so it can fail before the first build. For an offline install, [load and tag the matching core image](docs/compatibility.md#optional-offline-archives).

### Run the local demo

From the `dot-sandbox` folder, run:

```sh
sudo python3 -I -B smoke.py
```

The smoke test creates a disposable example. It reads a file through MCP, reproduces a failing test, fixes the example, reruns the test, and checks the exact Git diff. It doesn't touch your project or ask for a tunnel ID or key. Look for `read -> failing test -> patch -> passing test -> Git diff` in the output.

### Connect Dot

Once the local demo passes, connect ChatGPT Dot to a fresh copy of the demo. This is the first step that needs the OpenAI tunnel client and a runtime key. If you prefer to work on your own code, [prepare a task copy](#try-dot-on-your-own-repo-optional) and use `connect --task` instead.

#### Prepare the OpenAI tunnel

Open [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels) and check that you can create a tunnel or use an existing one linked to your ChatGPT workspace. If you see **Tunnels access required**, first make sure you’ve selected the right organization in OpenAI Platform. If you’re not the owner, ask the owner for access. If you are the owner and still see the error, [contact OpenAI Support](https://help.openai.com/en/articles/6614161-how-can-i-contact-support).

1. **Get a tunnel ID.** In OpenAI Platform, create a [Secure MCP Tunnel](https://platform.openai.com/settings/organization/tunnels) linked to your ChatGPT workspace and copy its ID.
2. **Create a runtime key.** In [API keys](https://platform.openai.com/settings/organization/api-keys), create a restricted key with **Tunnels Read + Use**. Do not use an admin key.

Enter both values in the terminal the first time you run `dot.py connect`, not in ChatGPT.

#### Install OpenAI’s tunnel client

1. **Download.** Open [Releases → Assets](https://github.com/openai/tunnel-client/releases/latest) and choose the full Linux archive for your native amd64 or arm64 machine. Do not select the runtime-only ZIP.
2. **Extract.** Unzip it on the Linux machine that will run the sandbox, then open a terminal in the extracted folder.
3. **Install.** Run:

   ```sh
   sudo install -m 755 ./tunnel-client /usr/local/bin/tunnel-client
   ```

4. **Check.** Run `tunnel-client --version` to confirm it's on your `PATH`.

#### Test your Dot connection

This checks the live ChatGPT connection separately from the local smoke test.

1. **On your PC or VPS**, open a terminal in the `dot-sandbox` folder and run:

   ```sh
   sh ./dot-sandbox connect
   ```

   On the first run, enter your tunnel ID and runtime key **in the terminal**, not in ChatGPT. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In [ChatGPT Plugins](https://chatgpt.com/plugins)**, choose **Add → Add custom MCP server → Tunnel** and select your tunnel. If the plugin is already connected, skip this step.

3. **In your Dot chat**, type `@`, select your plugin, and send:

   > Read `sums.py` and run `python -B -m unittest -q`. Fix the bug in `sums.py`, then run the test again. Do not edit the test.

4. **Check the result.** On a fresh demo, the first test run should fail. Dot should change `return a - b` to `return a + b`, and the second run should report `OK`. Press **Ctrl+C** in the terminal when you’re done.

For reconnecting, replacing a key, or troubleshooting, see the [remote guide](remote/README.md). The sandbox does not grant account access.

## Try Dot on your own repo (optional)

### Prepare a task from your own repo

```sh
sudo sh ./dot-sandbox prepare /path/to/source ./my-task \
  --include sums.py --include test_sums.py \
  --operator-gid "$(id -g)" \
  --task 'Fix the addition regression' --check 'python -B -m unittest -q'
```

- **Files.** Each `--include` selects one regular file from the commit chosen by `--revision` (`HEAD` by default). Uncommitted changes are not copied.
- **Task copy.** `prepare` creates a fresh Git baseline, `TASK.md`, and `output/`. Dot cannot change the saved source commit or verification command.
- **Before sharing.** Common credential paths, Git metadata, symlinks, and submodules are rejected. Read the selected files anyway: a credential in an ordinary source file will still be copied.

The group in `--operator-gid` must be trusted. Omit the flag if you will only access the task as root.

### Connect Dot and run the task

1. **Start the tunnel.** As your normal Docker user, run:

   ```sh
   sh ./dot-sandbox connect --task ./my-task
   ```

   Pass the prepared task directory, not your original repo or the `workspace/` subdirectory. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **Connect the plugin.** In [ChatGPT Plugins](https://chatgpt.com/plugins), choose **Add → Add custom MCP server → Tunnel** and select your private tunnel. Skip this step if the plugin is already connected.
3. **Send the task.** In Dot, type `@`, select the plugin, and ask Dot to read `TASK.md`. Review the instructions, then ask Dot to fix the issue in the copy.

### Export and verify the patch

Press **Ctrl+C** in the terminal to stop the tunnel. Make sure nothing else is writing to the task, then run:

```sh
sudo sh ./dot-sandbox export ./my-task
```

The command prints the results directory. It contains:

- `changes.patch` — what Dot changed.
- `tests.log` — output from the verification command.
- `result.json` — the result, source commit, patch SHA-256, check command, and image ID.

For new tasks, export applies the patch to a fresh copy of the prepared baseline and runs the saved check in an offline, read-only snapshot. The snapshot contains source files, not project Git metadata or task notes. If a test needs to write temporary files, use `/tmp`.

Run `sudo sh ./dot-sandbox export ./my-task --resume` to reuse a passing result if the inputs and artifacts still match. Otherwise, export runs the check again. Older tasks can still be exported; prepare a new task for snapshot verification and resume.

### Keep control tests separate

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

`start --local` prepares a new protected copy; other starts open its named connector session. Prepare uses sudo when needed to set the isolated UID. Fix/Build/Optimize/Research provide mode-specific task rules. Review uses `--mode review --review-profile PROFILE` and no edit or creation scopes; see [Review](docs/review.md). Legacy `prepare`, `demo`, `connect`, `workspace`, `doctor` and `export` remain available.

Scope checks at export are authoritative; they do not prevent an agent from editing its disposable worktree during a task. Export does not apply the agent's changes to your repository. Private token formats and obvious credential assignments are checked before sharing; there is no guarantee of finding every secret. Review selected committed bytes and stop the editor before reconnecting or checkpointing.

## Sessions, checkpoints and receipts

Use distinct names and distinct tunnels for simultaneous tasks. See the [remote guide](remote/README.md) for private onboarding and recovery. No credentials are needed to prepare, checkpoint, or review locally.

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

Use the [read-only Review guide](docs/review.md) to let Dot list, read, and search a manually approved Git snapshot of one project. Review does not expose the live checkout, file edits, or command execution.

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

The web profiles include a read-only dependency tree for both bundled examples. See the [offline build commands](examples/fullstack/). Native build and runtime limitations are listed in [compatibility](docs/compatibility.md). The following original profiles remain available:

| Profile | Extra tools | Image tag suffix |
|---|---|---|
| `base` | Git, ripgrep, Python standard library | none |
| `python-tests` | pytest and its pinned Python dependencies | `-python-tests` |
| `pdf-ocr` | Poppler and English Tesseract OCR | `-pdf-ocr` |

Use the loaded profile image with `DOT_SANDBOX_IMAGE`, e.g. `sudo env DOT_SANDBOX_IMAGE=dot-sandbox:python-tests sh run.sh /absolute/path/to/workspace`. For a source build, use `docker build --target python-tests -t dot-sandbox:python-tests .` and substitute that tag. The executor never installs dependencies at runtime. CI runs a real pytest test and renders and recognizes a fixture PDF with networking disabled. The native CI workflow exercises both amd64 and arm64; use a native image on your machine.

### Offline project dependency image

Point `sh ./dot-sandbox build-env --lock LOCK --wheel WHEEL --image my-bot:local` at an already available exact SHA-256 lock and explicit wheel files (repeat `--wheel` as needed). The build uses a temporary wheel-only context, an already loaded base, disabled build networking, no index and no project checkout or credentials. Select the image via `project add --image my-bot:local`. Runtime remains offline.