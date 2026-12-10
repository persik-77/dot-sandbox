# Dot Sandbox

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)

Run [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) in a Docker container with a disposable copy of your Git workspace. The default setup uses stdio and opens no network port.

## What’s included

- A Dockerfile that pins the base image by digest. The lockfile pins Python packages by version and hash.
- `run.sh` launches a non-root container with a read-only root filesystem, no outbound network access, and one writable workspace mount. It does not mount the Docker socket.
- `smoke.py` tests the setup against a disposable Git fixture.

## Build and smoke-test

You need Linux x86-64, Docker Engine, Git, Python 3.11+, and permission to use Docker. The build downloads dependencies, including Git and ripgrep from Debian. Those Debian packages are not pinned, so builds are not byte-for-byte reproducible.

```sh
docker build -t dot-sandbox:local .
sudo python3 -I -B smoke.py
```

The smoke test reads a temporary Git repo through MCP. It runs a failing test, patches the code, reruns the test, and independently checks the exact Git diff. It checks that MCP rejects reads and writes outside the workspace. It also checks the runtime UID, read-only root, loopback-only networking, and absence of the Docker socket. Tested on Debian 12 and in GitHub Actions on Ubuntu.

If Docker runs with `--bridge=none`, build with `docker build --network=host -t dot-sandbox:local .`. This changes networking for the build only; the executor still runs with `--network=none`.

## Run with a local MCP client

Copy only the files and Git history the agent may see. Do not mount your home directory, live checkout, production state, credentials, or the Docker socket. Give UID/GID `65532:65532` write access to the copy only. Never share that mount between mutually untrusted jobs.

Point a local stdio MCP client at:

```sh
sh run.sh /absolute/path/to/disposable-copy
```

If tests need dependencies, build them into the image or provide them in the offline workspace.

## Connect ChatGPT Dot

Dot needs an authenticated HTTPS MCP endpoint. This repo only sets up local stdio. Follow the [Coding Tools MCP remote setup guide](https://github.com/xyTom/coding-tools-mcp/blob/main/docs/remote-mcp.md) for transport and auth. Keep the executor offline, use an authenticated relay, and verify that it rejects unauthenticated requests before connecting Dot. Do not publish a direct unauthenticated container port.

The smoke test does not use a ChatGPT account or cover HTTPS ingress or ChatGPT onboarding.
