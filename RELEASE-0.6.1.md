# Dot Sandbox 0.6.1 preview

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

This is a local release candidate, not a published stable tag. See [README](README.md) for the new setup.

## Upgrade from 0.6.0

Keep your 0.6.0 directory and task folders intact. Stop any previous provider that uses the same browser or port before live use. Verify the archive next to SHA256SUMS in a new directory, then run:

```sh
sha256sum -c SHA256SUMS
tar -xzf dot-sandbox-0.6.1-preview.tar.gz
cd dot-sandbox
./dot-sandbox --version
./dot-sandbox setup --check
```

The check expects a previously built sandbox image. For a fresh install use the README quick start. No automatic migration of private profiles, API keys, pending turns or MCP receipts is performed. Keep using the matching 0.6.0 launcher for unfinished 0.6.0 work. To roll back, stop the preview and return to your original launcher. Never replay a turn with uncertain delivery.

## Changes

- [Configured Autopilot projects](docs/autopilot/project061.md): offline queue, pinned source files and images, disposable builds, required output checks, bounded correction and clean patch replay. Direct sharing is experimental, explicit and limited to one task. It is not enabled by queue drain.
- The full preview tarball includes the provider and Autopilot. The two architecture ZIPs are **Core-only** updater payloads for the existing strict file inventory. They are not standalone installations of these optional packages. Use the full tarball side by side for the new features.

- Optional loopback Dot Provider with seven selectable request profiles. No logo override. Separate client configurations for Hermes and OpenCode.
- Desktop pairing and draft checks, incremental observation of replies, bounded history, replay protection, local cancellation and continuation for a matching history prefix.
- OpenCode JSON wrapper checks the matching completed step if the CLI omits its final text. Recovered events are labelled.
- Optional single-source arithmetic repair trial with isolated Docker checks. It is not a general-purpose automatic reviewer. A new task is required after an interrupted trial.

## Earlier desktop observations (not acceptance of these bytes)

All seven selectable profiles returned the expected initial text and recalled the test code. A separate Astra Ultra → Sol Ultra request preserved the code via the supplied history. The 451-character sample arrived in one chunk after 20.59 seconds. This is not a token-streaming benchmark. The underlying model is not independently attested.

## Limits

Model names are requested, not attested. A live answer may arrive as a single chunk. An exclusive signed-in display is required for the tested desktop route. Do not mix it with an active job queue. The regular local Autopilot queue remains separate. No silent production deployment or account migration is included.
