# Dot Sandbox

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)

Run [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) in a Docker container with a disposable copy of your Git workspace. The default uses stdio and opens no port. For ChatGPT, see the [optional remote setup](remote/README.md).

Already have the image and the official `tunnel-client`? On the current main branch, run `python3 -I -B dot.py connect` to connect a disposable demo to ChatGPT through a private OpenAI tunnel.

## Quickstart (Linux x86-64)

You need Docker Engine, Git, and Python 3.11+. Docker access is effectively host admin access. These examples use `sudo` to set ownership on the disposable copy.

### Download the tested image — no build

Clone the release, or extract its source ZIP from [Releases](https://github.com/persik-77/dot-sandbox/releases/tag/v0.1.0) and open the extracted directory instead:

```sh
git clone --branch v0.1.0 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
```

Download `dot-sandbox-v0.1.0-linux-amd64.tar.gz` and `SHA256SUMS` from the release into this directory. The archive has all three profiles and needs no registry login:

```sh
sha256sum -c SHA256SUMS
sudo docker load -i dot-sandbox-v0.1.0-linux-amd64.tar.gz
sudo docker tag ghcr.io/persik-77/dot-sandbox:v0.1.0 dot-sandbox:local
```

If you have access to the [GHCR package](https://github.com/users/persik-77/packages/container/package/dot-sandbox), you can pull `ghcr.io/persik-77/dot-sandbox:v0.1.0` instead and tag it the same way.

### Or build from source

```sh
docker build -t dot-sandbox:local .
```

The build downloads Git and ripgrep from Debian and installs Python wheels pinned by version and hash. Debian packages are not pinned, so builds are not byte-for-byte reproducible. If Docker runs with `--bridge=none`, add `--network=host` to **the build only**.

### Try the demo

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
