# Dot Sandbox v0.6.0 — source release

Give ChatGPT Dot a copy of your code, then review the diff and test results before you apply anything. The local demo needs no ChatGPT account.

## New in this release

- **Dot Provider (experimental):** a reference adapter for file-based replies over MCP, with request matching, a persistent ledger and a subset of Chat Completions.
- **Autopilot v2 (experimental):** distribute text jobs across configured slots, recover confirmed replies without resending and return an incorrect answer for up to two corrections when an exact reference is supplied.
- **Hermes snapshot tools (experimental):** list, read, hash and search supplied files, inspect file statistics and list JSON keys without giving the model general filesystem access.

## Try Core on Linux

With Python 3.11+, Git, Docker and sudo:

```sh
git clone --branch v0.6.0 --depth 1 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

Expect `Dot Sandbox 0.6.0`, a failing example, a passing test after the fix and a Git diff. The build downloads dependencies. This is a source release, not a signed updater or a prebuilt image. For the attached tarball, download all four named assets and follow the [checksum and installation guide](https://github.com/persik-77/dot-sandbox/blob/v0.6.0/docs/install-060.md).

[Connect Dot](https://github.com/persik-77/dot-sandbox/blob/v0.6.0/README.md#connect-chatgpt-dot) · [Try the local queue](https://github.com/persik-77/dot-sandbox/blob/v0.6.0/docs/demo-source.md) · [Run the experimental checks](https://github.com/persik-77/dot-sandbox/blob/v0.6.0/experimental/workspace/README.md)

## Limits

The default installation does not start a live worker. The experimental adapters need separately prepared, authenticated browser sessions. They do not verify which model ran, provide token-by-token streaming, or automatically approve and deploy code. A second host was tested as a coordinator, not as a standalone browser installation. Keep your current setup and state separate when trying this version.
