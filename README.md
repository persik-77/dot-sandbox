# Dot Sandbox Starter

[![smoke](https://github.com/persik-77/dot-sandbox-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox-starter/actions/workflows/ci.yml)

Run [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) against a disposable Git workspace in a restricted Linux container. This is a deployment template, not an inference gateway or an official OpenAI project. The default transport is **local stdio** and opens no network port.

The build and smoke test were exercised on a clean Debian 12 host (Docker 20.10, no system Docker install required for the trial) and run in CI on GitHub-hosted Ubuntu.

## What this adds

This is a small companion template around Coding Tools MCP, not a fork or an extension of it. Upstream already supports remote MCP, bearer/OAuth and tunnels; this repository adds four deployment details:

- a pinned image (base digest, hashed Python dependencies) so tool schemas do not drift between releases;
- hardened run flags: non-root, read-only container root, no external network, one bind mount, no Docker socket;
- `smoke.py` — an executable proof that the boundary exists (patch/test/diff plus denied outside reads and writes);
- a checklist for what must never be mounted or published.

## Build and smoke-test

Prerequisites: Linux x86-64, Docker Engine, Git, Python 3.11+, and permission to use Docker. Building pulls a pinned base image and pinned Python wheels. It also installs Git and ripgrep from Debian; the build is not byte-for-byte reproducible. Internet access is needed for the build, not for the executor.

```sh
docker build -t dot-sandbox-starter:local .
sudo python3 -I -B smoke.py
```

The smoke test creates a temporary Git repository, reads through MCP, demonstrates a failing test, fixes it through MCP, reruns the test, and independently checks the exact Git diff. It also checks denial of read/write outside the workspace, non-root UID, a read-only container root, loopback-only networking, and absence of the Docker socket. The fixture is discarded automatically. It does not configure or use a ChatGPT account.

## Launch against your disposable copy

Copy only the files and Git history the agent may see. Do not mount your home directory, live checkout, production state, credentials, or the Docker socket. The workspace is writable by container UID/GID `65532:65532`; set permissions on the **copy only**. Never share that mount between mutually untrusted jobs.

```sh
sh run.sh /absolute/path/to/disposable-copy
```

Point a local stdio MCP client at that command. The container runs with no external network; tests that need dependencies should use a deliberately built image or an approved offline fixture.

If the Docker daemon runs with `--bridge=none` (for example a hardened host), build with `docker build --network=host`. The build needs the network; the executor still gets `--network=none`.

## About ChatGPT Dot

ChatGPT is a remote MCP client, so it cannot launch the stdio command above. It needs an authenticated HTTPS MCP endpoint. Use the upstream [remote MCP guide](https://coding-tools-mcp.github.io/docs/) for connector details. Do not publish a direct unauthenticated container port or give the executor an external interface simply to make the connector work. Put authentication in front of a dedicated relay and verify an unauthorized request is rejected before connecting Dot. Remote HTTPS ingress and ChatGPT onboarding are not part of this starter's smoke test.
