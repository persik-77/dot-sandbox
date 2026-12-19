# Dot Sandbox 0.7.2 — Provider compatibility

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

See [Provider setup](README.md#set-up-dot-provider). Use the full source for Provider and Autopilot. The Core update ZIP is not a full installation. Verify the signature and source digest using the [installation guide](README.md) before extracting:

```sh
tar -xzf dot-sandbox-v0.7.2-source.tar.gz
cd dot-sandbox-v0.7.2
./dot-sandbox --version
```

- Hermes: separate Dot Thinking catalog on `/hermes/v1`, alongside the seven `/v1` presets. On stock custom OpenAI profiles choose the explicit Astra or Sol Ultra preset, not the Ultra menu item. No client patches or global effort overrides.
- Structured history no longer loses lines based on keywords. Oversize non-compressible messages fail before dispatch. Extracted document sampling is unchanged. Backslashes are escaped in the browser copy only; upstream dispatch errors return redacted 422 responses.
- OpenCode JSON wrapper: **behavior change**. An incomplete final step is an error by default. Opt in before the run with `DOT_OPENCODE_RECOVER=export` to check a single public CLI export. No database access or prompt replay. This does not fix or certify native 1.15.12 stdout.
- A silent OpenCode JSON client is stopped after 300 seconds without initial stdout. Linux `/usr/bin/setpriv`, when available, ties the child to its wrapper. This does not cancel a remote turn. Never retry an uncertain operation automatically.
- `DOT_OPENCODE_DIAGNOSTICS=1` adds first-occurrence stderr milestones for a new wrapped JSON run. Empty stdout or nonzero exit (including 124) cannot qualify for export. The wrapper preserves the child failure, not a guessed HTTP status. Recovery rejects malformed timestamps and only copies event-specific fields.
- `provider connect --cline` and `provider disconnect --cline` guide a separate IDE profile. The owner controls the UI and secret. Dot checks a one-use receipt for the selected preset and remembers only the namespace, port and preset privately. No global effort, IDE storage edit, CLI automation or automatic key rotation in the extension.

## Support and migration

Managed setup targets Linux amd64, Python 3.11+ and Chrome Stable. The existing isolated CLI launchers use uv and Python 3.11. Hermes needs the custom Chat Completions provider format and an explicit Thinking selector. OpenCode 1.15.12 is the reported target; export requires `export --pure`. Cline IDE needs an isolated profile, OpenAI Compatible, secure storage and custom headers. No specific Hermes or Cline build is certified. Cline CLI is not covered. Native tool results require a unique per-task binding, stored state and exact history/settings. No Responses API or automatic fallback.

Keep the previous verified full tree and private state separate. Do not mix a running old provider with a new setup client. For existing managed Hermes entries disconnect with the owning version before reconnecting to add Thinking; undo the new entries with the new version before reverting. Restore the prior IDE profile manually. No Core updater, schema, dependencies, transport or rollback changes in this finishing delta.

See [short owner smoke](README.md#short-owner-smoke) and [compatibility and migration](docs/provider072.md). Offline checks exercise the handler, schema validation, streamed tool calls and bound results, not the execution model, actual clients or authenticated Dot. The cause of the last reported OpenCode timeout remains unknown.
