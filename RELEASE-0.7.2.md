# Dot Sandbox 0.7.2 — Provider compatibility

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

Use the full source for Provider and Autopilot. The Core update ZIP is not a full installation. Verify the signature and source digest using the [installation guide](README.md) before extracting:

```sh
tar -xzf dot-sandbox-v0.7.2-source.tar.gz
cd dot-sandbox-v0.7.2
./dot-sandbox --version
```

- Hermes: separate Dot Thinking catalog on `/hermes/v1`, alongside the seven `/v1` presets. On stock custom OpenAI profiles choose the explicit Astra or Sol Ultra preset, not the Ultra menu item. No client patches or global effort overrides.
- Structured history no longer loses lines based on keywords. Oversize non-compressible messages fail before dispatch. Extracted document sampling is unchanged. Backslashes are escaped in the browser copy only; upstream dispatch errors return redacted 422 responses.
- OpenCode JSON wrapper: **behavior change**. An incomplete final step is an error by default. Opt in before the run with `DOT_OPENCODE_RECOVER=export` to check a single public CLI export. No database access or prompt replay. This does not fix or certify native 1.15.12 stdout.

See the [compatibility matrix, migration and owner checks](docs/provider072.md). Offline tests check request selection and stream framing, not the execution model, actual client UI or authenticated Dot.
