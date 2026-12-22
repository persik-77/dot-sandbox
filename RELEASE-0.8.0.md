# Dot Sandbox 0.8.0

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

### Signing key change for 0.8.0

The release key has changed. **Stop before updating** if you cannot authenticate the new fingerprint independently. This is a manual trust change, not a transition signed by the old key. Keep your previous key and installation for rollback. The SHA-256 of the exact new `public.pem` file is:

`12196ff6163ec6686a2cee559e7ee0ede90fb42a71b34b003bb8893ca92b6af4`

Confirm this value with the maintainer through a separate trusted channel, not just this page or the release download. Download `public.pem` into a fresh directory, then run there on Linux:

```sh
set -eu
printf '%s  public.pem\n' '12196ff6163ec6686a2cee559e7ee0ede90fb42a71b34b003bb8893ca92b6af4' | sha256sum --strict -c -
export TRUSTED_KEY="$PWD/public.pem"
export TRUSTED_KEY_SHA256='12196ff6163ec6686a2cee559e7ee0ede90fb42a71b34b003bb8893ca92b6af4'
```

For an existing Linux Core installation, put `manifest.json`, `manifest.sig` and the matching `dot-sandbox-linux-ARCH.zip` in that directory (ARCH is amd64 or arm64). Use the installed launcher and the same state directory. Run the first command without `--apply` and check the version before activating:

```sh
dot-sandbox update --from-dir "$PWD" --key "$TRUSTED_KEY"
dot-sandbox update --from-dir "$PWD" --key "$TRUSTED_KEY" --apply
dot-sandbox --version
```

To go back, run `dot-sandbox rollback --apply` and check the version again. The Core update does not install Provider or Autopilot. For those, verify the full source below and extract it alongside the old directory. Do not overwrite your old checkout or private state.

## Verify the signed source release

Download the source tarball, SHA256SUMS and SHA256SUMS.sig together. Set TRUSTED_KEY to the path of the independent, previously verified publisher PEM. Do not trust a new key just because it is beside the archive. For a subset download, verify only the selected entry:

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
test "$(grep -Ec '^[0-9a-f]{64}  dot-sandbox-v0\.8\.0-source\.tar\.gz$' SHA256SUMS)" = 1
grep -E '^[0-9a-f]{64}  dot-sandbox-v0\.8\.0-source\.tar\.gz$' SHA256SUMS | sha256sum --strict -c -
test ! -e dot-sandbox-v0.8.0 && test ! -L dot-sandbox-v0.8.0 || exit 1
tar -xzf dot-sandbox-v0.8.0-source.tar.gz
cd dot-sandbox-v0.8.0
./dot-sandbox --version
```

## Changes and limitations

Register a local Git checkout or folder, check a proposed Python change against its original revision and review a syntax-checked diff without running the proposal. Supplied test digests are not approval. See [owner commands](sandbox_next/README.md). Use the full source distribution, not the Core updater. Trusted execution is not enabled.

The Linux owner-only `run-copy` command checks original and proposed Python code in separate restricted containers against an owner-supplied output digest. The opt-in `autopilot trusted-copy` queue checks submitted replacements in sequence. It quarantines interrupted tasks on the next drain and rechecks the grant before export. See [the queue guide](sandbox_next/README.md#linux-autopilot-queue-a-single-file-fix). This is not a general-purpose Trusted broker.

`projects STATE doctor` reports host prerequisites independently from runtime enforcement. An unavailable broker blocks Trusted even on a capable host.

Linux VPS login now uses a temporary Cloudflare Quick Tunnel and a paired noVNC screen, or SSH forwarding. See [Provider setup](provider061/README.md) for disclosure and prerequisites. An interactive sign-in may be necessary.

The opt-in fast route recognizes the current default Hermes introduction. It does not discard tools for speed. For CLI file tasks use `-t file` and a unique binding per conversation. Large tool catalogs can exceed the 45,000 UTF-16 unit Browser budget. A local tool result requires the same binding on continuation.

Windows and macOS remain Preview. Native browser checks did not cover authenticated Docker workflows. Windows needs WSL2 and Docker for the Linux workflow. On macOS, sign in interactively and initialize the login keychain first. Provider latency and incremental delivery depend on the session; no live speed guarantee.
