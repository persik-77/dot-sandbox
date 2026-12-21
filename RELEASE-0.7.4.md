# Dot Sandbox 0.7.4 — Native MCP and Adaptive Auto

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

## Linux quick start

Use a new directory as an ordinary user. Do not overwrite an existing profile.

```sh
git clone --branch v0.7.4 --depth 1 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
./dot-sandbox --version
./dot-sandbox autopilot --help
```

- Adaptive Auto, CSV routing and desktop paste checks. Incremental streaming depends on the source.
- Optional [Native MCP](docs/native-mcp074.md) with a single-owner [local relay](docs/private-relay.md) and persistent queue. Existing connectors are not migrated. No automatic application of patches.
- macOS arm64 preview: small plain documents up to 64 KiB if the worker memory ceiling is unavailable; no MP4. Windows preview: private profile checks, setup and locking. Windows 11 and full client integration are not certified. Use Linux for isolated workers and MP4.
- Core updater ZIPs do not upgrade Provider, Native MCP or the complete checkout. Keep your previous checkout for rollback.

## Verify a source download

Download the source tarball, SHA256SUMS and SHA256SUMS.sig together. Set TRUSTED_KEY to the path of the independent, previously verified publisher PEM. Do not trust a new key just because it is beside the archive. For a subset download, verify only the selected entry:

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
test "$(grep -Ec '^[0-9a-f]{64}  dot-sandbox-v0\.7\.4-source\.tar\.gz$' SHA256SUMS)" = 1
grep -E '^[0-9a-f]{64}  dot-sandbox-v0\.7\.4-source\.tar\.gz$' SHA256SUMS | sha256sum --strict -c -
test ! -e dot-sandbox-v0.7.4 && test ! -L dot-sandbox-v0.7.4 || exit 1
tar -xzf dot-sandbox-v0.7.4-source.tar.gz
cd dot-sandbox-v0.7.4
./dot-sandbox --version
```
