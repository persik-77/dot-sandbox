# Dot Sandbox 0.7.0 — Multimodal Dot Provider & Universal Autopilot

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

These notes describe the 0.7.0 files, not proof of publication. See the [README](README.md#quick-install) for a fresh installation. Unsigned candidates are for isolated tests only.

## Upgrade from 0.6.0

### Full installation alongside 0.6.0

Keep your 0.6.0 directory and task folders intact. Use separate private state directories for the new version. Never share a browser or port with an active provider. For the signed release, place the source archive, SHA256SUMS and SHA256SUMS.sig in a new directory. Set `TRUSTED_KEY` to the absolute path of the public PEM key you already verified independently. Stop on any failure.

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
grep -E '^[0-9a-f]{64}  dot-sandbox-v0\.7\.0-source\.tar\.gz$' SHA256SUMS | sha256sum --strict -c -
test ! -e dot-sandbox-v0.7.0 && test ! -L dot-sandbox-v0.7.0 || exit 1
tar -xzf dot-sandbox-v0.7.0-source.tar.gz
cd dot-sandbox-v0.7.0
./dot-sandbox --version
./dot-sandbox setup --check
```

The check expects a previously built sandbox image. For a fresh install use the README quick start. No automatic migration of private profiles, API keys, pending turns or MCP receipts is performed. Keep using the matching 0.6.0 launcher for unfinished 0.6.0 work. To roll back, stop the preview and return to your original launcher. Never replay a turn with uncertain delivery.

### Managed Core only

Use this route only if you installed 0.6.0 with `sh install.sh`. Keep the original checkout and the same private Core `DOT_HOME`. Stop active operations and back up your data before switching. The checkout launcher `./dot-sandbox` does not follow the managed version selector. This update does not install Provider, Autopilot or Docker images.

In a new directory place the 0.7.0 `manifest.json`, its detached `manifest.sig` and the matching `dot-sandbox-linux-amd64.zip` or `dot-sandbox-linux-arm64.zip`. Use the independently verified public key as above. The first update command verifies and stages without switching. Continue only if it reports `Signed release 0.7.0` and the expected architecture.

```sh
set -eu
cli="$HOME/.local/bin/dot-sandbox"
test "$("$cli" --version)" = 'Dot Sandbox 0.6.0'
"$cli" update --from-dir "$PWD" --key "${TRUSTED_KEY:?}"
```

In the same terminal, with the same verified files:

```sh
"$cli" update --from-dir "$PWD" --key "$TRUSTED_KEY" --apply
test "$("$cli" --version)" = 'Dot Sandbox 0.7.0'
```

To roll back that switch, inspect the previous path first. Only apply if it is your original 0.6.0 installation. This switches code, not data. Never open newer databases with an older client.

```sh
"$cli" rollback
```

```sh
"$cli" rollback --apply
test "$("$cli" --version)" = 'Dot Sandbox 0.6.0'
```

## Changes

- [Configured Autopilot projects](docs/autopilot/project061.md): offline queue, pinned source files and images, disposable builds, required output checks, bounded correction and clean patch replay. Direct sharing is experimental, explicit and limited to one task. It is not enabled by queue drain.
- The full preview tarball includes the provider and Autopilot. The two architecture ZIPs are **Core-only** updater payloads for the existing strict file inventory. They are not standalone installations of these optional packages. Use the full tarball side by side for the new features.

- Optional loopback [Dot Provider](provider061/README.md) with seven legacy request profiles, separate reasoning fields, authenticated health and per-binding recovery. Local document extraction and browser-only image delivery. No native Office or PDF upload. Separate client configurations for Hermes and OpenCode; current live interoperability remains unverified.
- SSE streams observable text prefixes, including separable content with tools. Calls and structured output stay buffered. No speed or token delivery guarantee. See the [acceptance protocol](docs/provider070-acceptance.md).
- Desktop pairing and draft checks, incremental observation of replies, bounded history, replay protection, local cancellation and continuation for a matching history prefix.
- OpenCode JSON wrapper checks the matching completed step if the CLI omits its final text. Recovered events are labelled.
- Optional single-source arithmetic repair trial with isolated Docker checks. It is not a general-purpose automatic reviewer. A new task is required after an interrupted trial.

## Earlier desktop observations (not acceptance of these bytes)

All seven selectable profiles returned the expected initial text and recalled the test code. A separate Astra Ultra → Sol Ultra request preserved the code via the supplied history. The 451-character sample arrived in one chunk after 20.59 seconds. This is not a token-streaming benchmark. The underlying model is not independently attested.

## Limits

Model names are requested, not attested. A live answer may arrive as a single chunk. An exclusive signed-in display is required for the tested desktop route. Do not mix it with an active job queue. The regular local Autopilot queue remains separate. No silent production deployment or account migration is included.
