# Dot Sandbox

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)

Connect ChatGPT Dot to a disposable Git workspace on your PC or VPS. [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in an offline Docker container; OpenAI Secure MCP Tunnel connects ChatGPT without opening an inbound port.

## Connect ChatGPT Dot

### Before you start

- **On your machine:** Linux x86‑64, Git, and Python 3.11 or newer. Use an account that can run Docker and can use `sudo` to set ownership on the disposable demo if needed. Docker access is effectively host admin access.
- **In ChatGPT:** sign in to a workspace that allows custom MCP servers. A ChatGPT subscription alone does not set up the tunnel.

### Install Docker

Run `docker info` without `sudo`. If it already works, skip the installation. For a fresh install on Ubuntu 24.04, run:

```sh
sudo apt update
sudo apt install docker.io
sudo systemctl enable --now docker
```

`docker.io` is the Ubuntu package for Docker Engine. Run `docker info` again without `sudo` to check that Docker works. If you get `permission denied`, see [Docker’s access setup](https://docs.docker.com/engine/install/linux-postinstall/#manage-docker-as-a-non-root-user).

### Install OpenAI’s tunnel client

Open [Releases → Assets](https://github.com/openai/tunnel-client/releases/latest) and download the Linux x86‑64 ZIP named `tunnel-client-v…-linux-amd64.zip` (not a `runtime` ZIP). Extract it on the same Linux machine, open a terminal in the extracted folder, and run:

```sh
sudo install -m 755 ./tunnel-client /usr/local/bin/tunnel-client
tunnel-client --version
```

If it prints a version, continue to **Clone the repository**.

### Clone the repository

Use the current checkout: the `v0.1.0` image works, but the `v0.1.0` source tag does not include the wizard.

```sh
git clone https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
```

### Get the base image

No build or registry login is needed for the download.

Download the [Linux x86‑64 image bundle](https://github.com/persik-77/dot-sandbox/releases/download/v0.1.0/dot-sandbox-v0.1.0-linux-amd64.tar.gz) and [SHA256SUMS](https://github.com/persik-77/dot-sandbox/releases/download/v0.1.0/SHA256SUMS) into the checkout. The archive contains all three profiles:

```sh
sha256sum -c SHA256SUMS
sudo docker load -i dot-sandbox-v0.1.0-linux-amd64.tar.gz
sudo docker tag ghcr.io/persik-77/dot-sandbox:v0.1.0 dot-sandbox:local
```

To pull the image from GHCR or build it yourself, see [alternative ways to get the image](#alternative-ways-to-get-the-image).

### Prepare the OpenAI tunnel

In OpenAI Platform, create a [Secure MCP Tunnel](https://platform.openai.com/settings/organization/tunnels) linked to your ChatGPT workspace. Copy its **tunnel ID** and create a [runtime API key](https://platform.openai.com/settings/organization/api-keys) with **Tunnels Read + Use**. The wizard does not need an admin key.

### Run the setup wizard

Run this in an interactive terminal on the PC or VPS running Docker:

```sh
python3 -I -B dot.py connect
```

The wizard creates a disposable demo. Enter the tunnel ID and runtime key at the hidden prompts. Keep the terminal open while you use the tunnel.

### Connect the plugin in ChatGPT

Once the wizard reports that the tunnel is ready, open [ChatGPT Plugins](https://chatgpt.com/plugins) and choose **Add → Add custom MCP server → Tunnel**. Select your tunnel and connect the plugin. In Dot, select the plugin with `@` and ask: “Read `sums.py` and quote the return line.” The demo starts with `return a - b`.

To reconnect later, run the same command; it reuses the saved credentials. Use `connect --reconfigure` to replace them. See the [remote setup guide](remote/README.md) for credential storage, manual setup, or using a different disposable workspace.

**Verified in ChatGPT:** On one personal workspace with custom MCP access and a Linux x86‑64 VPS, Dot used the managed tunnel to read `sums.py`, reproduce the failing test, and fix the addition. `dot.py export` confirmed the passing test and that only `sums.py` changed.

### Alternative ways to get the image

If you have access to the [GHCR package](https://github.com/users/persik-77/packages/container/package/dot-sandbox), you can pull `ghcr.io/persik-77/dot-sandbox:v0.1.0` instead and tag it the same way.

#### Or build from source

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

Use the loaded profile image with `DOT_SANDBOX_IMAGE`, e.g. `sudo env DOT_SANDBOX_IMAGE=ghcr.io/persik-77/dot-sandbox:v0.1.0-python-tests sh run.sh /absolute/path/to/workspace`. For a source build, use `docker build --target python-tests -t dot-sandbox:python-tests .` and substitute that tag. The executor never installs dependencies at runtime. CI runs a real pytest test and renders and recognizes a fixture PDF with networking disabled. ARM64 is not tested or published.

## Prepare a task from your own repo

```sh
sudo python3 -I -B dot.py prepare /path/to/source ./my-task \
  --include sums.py --include test_sums.py \
  --task 'Fix the addition regression' --check 'python -B -m unittest -q'
```

Each `--include` must name one regular file in the selected commit (`--revision` defaults to `HEAD`). This copies committed bytes, not your working tree, and creates a fresh Git baseline, `TASK.md`, and `output/`. The source commit and frozen check are recorded out of reach of the executor. Common credential paths, Git metadata, symlinks, and submodules are rejected. **Read the selected files before sharing**: a credential in an ordinary source file will still be copied.

Run against `my-task/workspace`, not the original. `dot.py export ./my-task` produces `changes.patch`, `tests.log`, and `result.json` in a new result directory. It compares with the original baseline (including added files) and runs the check in an offline container with a read-only workspace. Checks that need temp files should use `/tmp`. Stop the worker before exporting for a consistent snapshot. `output/` and `TASK.md` are excluded from the patch; notes stay in `workspace/output/`. Review patches and logs before applying or sharing them.

Do not mount host home, a live checkout, production state, credentials, or the Docker socket. Give UID/GID `65532:65532` write access to the copy only. Never share that mount between mutually untrusted jobs.
