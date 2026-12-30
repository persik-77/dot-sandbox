# Historical source installation and archive verification

Use native Linux (x86-64 or ARM64), Git, Python 3.11 or newer with SQLite, Docker Engine and sudo. Run these commands in a terminal as a regular user with access to a trusted Docker daemon. Docker access is privileged. Use a fresh directory, not an existing project or agent-writable checkout.

## Build and check Core

```sh
git clone --branch v0.6.0 --depth 1 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

Expect `Dot Sandbox 0.6.0` and a failing example test, a fix, a passing test and a diff. The build downloads dependencies. The example runs without network access inside the container. If Docker is unavailable, check `docker info` before repeating setup. See [troubleshooting](troubleshooting.md).

Next, [connect ChatGPT Dot](../README.md#connect-chatgpt-dot) if your workspace supports it. Use the private tunnel, not an open web port. Try the built-in task first, then [prepare selected files from your own Git repository](../README.md#use-your-own-project). Exclude secrets, production data and credentials. Inspect the exported patch before applying it.

## Download instead of cloning

Download `dot-sandbox-0.6.0.tar.gz`, `FILES.sha256`, `MODES` and `SHA256SUMS` from the [release](https://github.com/persik-77/dot-sandbox/releases/tag/v0.6.0) into one empty directory. Use the named asset, not GitHub's automatic source archives. Verify the release origin separately: checksums detect corruption, not an untrusted publisher.

```sh
sha256sum --strict -c SHA256SUMS
tar -xzf dot-sandbox-0.6.0.tar.gz
cd dot-sandbox-0.6.0
sha256sum --strict --quiet -c ../FILES.sha256
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

`MODES` records Git modes and paths. No signed auto-update, bundled dependencies or offline image downloads are provided for this release. For an offline runtime, build first on a compatible connected system and arrange trusted image transfer separately.

## Optional components and rollback

- [Local Autopilot](demo-source.md) needs no account or Docker. [Install or remove its launcher](autopilot/install.md) separately, without sudo.
- [Provider and Autopilot v2](../experimental/workspace/README.md) are developer previews. Neither setup command starts them.
- Upgrade side by side. Keep your previous checkout, images and private state separate. To roll back, stop the new connection and use your previous checkout with its matching image and state. Do not copy a live queue over another installation or repeat an uncertain task.
