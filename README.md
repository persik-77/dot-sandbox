# Dot Sandbox

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)

Let ChatGPT Dot read, edit, and test a copy of your code on your Linux PC or VPS. Review the patch and test results before applying any changes to your original files.

[Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in an offline Docker container; OpenAI Secure MCP Tunnel connects ChatGPT without opening an inbound port.

> **Tested with ChatGPT Dot:** In one run, Dot fixed a bug through MCP without launching Codex. All four tests passed on an independent rerun. The shared 5-hour and weekly usage limits showed no visible change. [See the test notes](docs/dot-mcp-usage.md).

## Requirements

- **PC or VPS:** Linux x86‑64, Docker, Git, and Python 3.11+.
- **Small VPS:** 1 vCPU, 2 GB RAM, and a 10 GB SSD is a suggested starting point for small Python projects. No GPU needed: the model runs in ChatGPT.
- **ChatGPT:** You need a [ChatGPT Plus or Pro subscription with Dot access](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot). Your workspace must also allow custom MCP servers.

## Connect ChatGPT Dot to your project

**Before installing anything:** Open [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels) and check that you can create a tunnel or use an existing one linked to your ChatGPT workspace. If you see **Tunnels access required**, first make sure you’ve selected the right organization in OpenAI Platform. If you’re not the owner, ask the owner for access. If you are the owner and still see the error, [contact OpenAI Support](https://help.openai.com/en/articles/6614161-how-can-i-contact-support).

Want to check the connection without sharing any code? [Run the optional demo](#test-your-dot-connection).

### Install Docker

Use an account that can run Docker and can use `sudo` to prepare a disposable task if needed. Docker access is effectively host admin access.

Run `docker info` without `sudo`. If it already works, skip the installation. For a fresh install on Ubuntu 24.04, run:

```sh
sudo apt update
sudo apt install docker.io
sudo systemctl enable --now docker
```

`docker.io` is the Ubuntu package for Docker Engine. Run `docker info` again without `sudo` to check that Docker works. If you get `permission denied`, see [Docker’s access setup](https://docs.docker.com/engine/install/linux-postinstall/#manage-docker-as-a-non-root-user).

### Install OpenAI’s tunnel client

1. **Download.** Open [Releases → Assets](https://github.com/openai/tunnel-client/releases/latest) and download `tunnel-client-v…-linux-amd64.zip` for Linux x86‑64. Do not select a ZIP with `runtime` in its name.
2. **Extract.** Unzip it on the Linux machine that will run the sandbox, then open a terminal in the extracted folder.
3. **Install.** Run:

   ```sh
   sudo install -m 755 ./tunnel-client /usr/local/bin/tunnel-client
   ```

4. **Check.** Run `tunnel-client --version`. If it prints a version, continue to **Clone the repository**.

### Clone the repository

Use the same release tag for the source and images.

```sh
git clone --branch v0.2.0 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
```

### Download the Dot Sandbox Docker image

No build or registry login is needed for the download.

Download the [Linux x86‑64 image bundle](https://github.com/persik-77/dot-sandbox/releases/download/v0.2.0/dot-sandbox-v0.2.0-linux-amd64.tar.gz) and [SHA256SUMS](https://github.com/persik-77/dot-sandbox/releases/download/v0.2.0/SHA256SUMS) into the checkout. The bundle contains all three profiles. If you also downloaded the release source archive, verify its entry the same way.

```sh
grep -F '  dot-sandbox-v0.2.0-linux-amd64.tar.gz' SHA256SUMS | sha256sum -c -
sudo docker load -i dot-sandbox-v0.2.0-linux-amd64.tar.gz
sudo docker tag ghcr.io/persik-77/dot-sandbox:v0.2.0 dot-sandbox:local
```

To build the image yourself, see [build from source](#build-from-source).

### Prepare the OpenAI tunnel

1. **Get a tunnel ID.** In OpenAI Platform, create a [Secure MCP Tunnel](https://platform.openai.com/settings/organization/tunnels) linked to your ChatGPT workspace and copy its ID.
2. **Create a runtime key.** In [API keys](https://platform.openai.com/settings/organization/api-keys), create a restricted key with **Tunnels Read + Use**. Do not use an admin key.

Enter both values in the terminal the first time you run `dot.py connect`, not in ChatGPT.

## Test your Dot connection

Try the demo before sharing your own code. Finish the Docker, image, and tunnel setup above first.

1. **On your PC or VPS**, open a terminal in the `dot-sandbox` folder and run:

   ```sh
   python3 -I -B dot.py connect
   ```

   On the first run, enter your tunnel ID and runtime key **in the terminal**, not in ChatGPT. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In [ChatGPT Plugins](https://chatgpt.com/plugins)**, choose **Add → Add custom MCP server → Tunnel** and select your tunnel. If the plugin is already connected, skip this step.

3. **In your Dot chat**, type `@`, select your plugin, and send:

   > Read `sums.py` and run `python -B -m unittest -q`. Fix the bug in `sums.py`, then run the test again. Do not edit the test.

4. **Check the result.** On a fresh demo, the first test run should fail. Dot should change `return a - b` to `return a + b`, and the second run should report `OK`. Press **Ctrl+C** in the terminal when you’re done.

For reconnecting, replacing a key, or troubleshooting, see the [remote guide](remote/README.md). The managed connection was verified on Linux x86‑64 with one personal ChatGPT workspace that allowed custom MCP access. The sandbox does not create that access for you.

## Try Dot on your own repo (optional)

### Prepare a task from your own repo

```sh
sudo python3 -I -B dot.py prepare /path/to/source ./my-task \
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
   python3 -I -B dot.py connect --task ./my-task
   ```

   Pass the prepared task directory, not your original repo or the `workspace/` subdirectory. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **Connect the plugin.** In [ChatGPT Plugins](https://chatgpt.com/plugins), choose **Add → Add custom MCP server → Tunnel** and select your private tunnel. Skip this step if the plugin is already connected.
3. **Send the task.** In Dot, type `@`, select the plugin, and ask Dot to read `TASK.md`. Review the instructions, then ask Dot to fix the issue in the copy.

### Export and verify the patch

Press **Ctrl+C** in the terminal to stop the tunnel. Make sure nothing else is writing to the task, then run:

```sh
sudo python3 -I -B dot.py export ./my-task
```

The command prints the results directory. It contains:

- `changes.patch` — what Dot changed.
- `tests.log` — output from the verification command.
- `result.json` — the result, source commit, patch SHA-256, check command, and image ID.

For new tasks, export applies the patch to a fresh copy of the prepared baseline and runs the saved check in an offline, read-only snapshot. The snapshot contains source files, not project Git metadata or task notes. If a test needs to write temporary files, use `/tmp`.

Run `sudo python3 -I -B dot.py export ./my-task --resume` to reuse a passing result if the inputs and artifacts still match. Otherwise, export runs the check again. Older tasks can still be exported; prepare a new task for snapshot verification and resume.

### Keep control tests separate

Use `--check-include` when the final test itself should not be editable by Dot. For example, with a committed `test_sums.py` that imports `sums`:

```sh
sudo python3 -I -B dot.py prepare /path/to/source ./my-verified-task \
  --include sums.py --check-include test_sums.py \
  --operator-gid "$(id -g)" --task 'Fix the addition regression' \
  --check 'cd /checks && PYTHONPATH=/workspace python -B -m unittest -q test_sums'
```

Those files are not visible to the agent during editing. Export mounts them read-only at `/checks`; the check command must use them from there. This prevents edits to the test files themselves, not all ways for a bad patch to pass a test. Review the patch and log before applying them. `TASK.md` and `output/` are excluded from patches.

Do not mount host home, a live checkout, production state, credentials, or the Docker socket. Give UID/GID `65532:65532` write access to the copy only. Never share that mount between mutually untrusted jobs.

## Build from source

```sh
docker build -t dot-sandbox:local .
```

The build downloads Git and ripgrep from Debian and installs Python wheels pinned by version and hash. Debian packages are not pinned, so builds are not byte-for-byte reproducible. If Docker runs with `--bridge=none`, add `--network=host` to **the build only**.

## Local checks and other MCP clients

A client on the same machine can launch the sandbox directly. No ChatGPT account, tunnel ID, or OpenAI key is needed for the sandbox itself.

```sh
sudo python3 -I -B smoke.py
sudo python3 -I -B dot.py demo ./demo-task
sudo python3 -I -B dot.py doctor ./demo-task/workspace
```

Point a local stdio MCP client at `sh /absolute/path/to/run.sh /absolute/path/to/demo-task/workspace`. The client must be able to traverse the host path and run Docker. Ask it to read `TASK.md`, fix the addition bug, and run the test. Then run `sudo python3 -I -B dot.py export ./demo-task` to get the patch and test log.

The smoke test checks read → failing test → patch → passing test → exact Git diff. It also checks denied reads and writes outside the workspace, a non-root UID, a read-only container root, loopback-only networking, and absence of the Docker socket. It does not configure a ChatGPT account.

## Offline profiles

| Profile | Extra tools | Image tag suffix |
|---|---|---|
| `base` | Git, ripgrep, Python standard library | none |
| `python-tests` | pytest and its pinned Python dependencies | `-python-tests` |
| `pdf-ocr` | Poppler and English Tesseract OCR | `-pdf-ocr` |

Use the loaded profile image with `DOT_SANDBOX_IMAGE`, e.g. `sudo env DOT_SANDBOX_IMAGE=ghcr.io/persik-77/dot-sandbox:v0.2.0-python-tests sh run.sh /absolute/path/to/workspace`. For a source build, use `docker build --target python-tests -t dot-sandbox:python-tests .` and substitute that tag. The executor never installs dependencies at runtime. CI runs a real pytest test and renders and recognizes a fixture PDF with networking disabled. ARM64 is not tested or published.