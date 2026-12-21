# Compatibility

For the current release, see [platform requirements](../README.md#requirements) and the [installation guide](agent-install.md). The Core updater does not install Provider, Native MCP or Autopilot.

| Host | Provider | Native MCP worker | MP4 decoding |
| --- | --- | --- | --- |
| Linux | Managed | Yes | Yes |
| Windows | Preview | No | No |
| macOS | Preview | No | No |

## Historical Core workflow (v0.4.0)

The following environment and archive notes describe the older Core workflow, not current Provider support.

|Environment|Status|
|---|---|
|Linux amd64, arm64|The v0.4.0 workflow targets all 13 images on native runners. Check the run for your exact revision; a workflow definition is not a test result.|
|Other Linux CPUs|No release selection|
|macOS and Windows|No native validation. Use a separate Linux host.|

Host Python 3.11+, Git, Docker with BuildKit. OpenSSL is required for signed updates. Portable checks ran under Python 3.11. No external client compatibility is certified.

The source build resolves the web dependency lock inside the image. Direct versions do not freeze transitive dependencies across builds. Debian packages, the Node image tag and the extra Python and npm packages are not all digest-locked. Reuse an inspected image ID for comparable measurements. The web cache matches the example manifests, not arbitrary package graphs.

Go and Cargo run offline fixture tests during build. Runtime probes execute those prebuilt test binaries from the image. The standard sandbox keeps `/tmp` non-executable. Native project checks that need to execute binaries built in scratch space may fail with permission denied; this is an environment limitation, not a passing test. Do not relax the sandbox flags.

## Optional offline archives

If available, get the v0.4.0 source and core Docker archives for your host plus their independently authenticated `SHA256SUMS`. Checksums alone do not authenticate a publisher. Use a clean directory per set and a dedicated Docker daemon; loading and tagging can replace existing tags. The following Bash example uses amd64; use `arm64` on native ARM64.

```bash
set -euo pipefail
arch=amd64
sha256sum --strict -c SHA256SUMS
tar xzf dot-sandbox-v0.4.0-source.tar.gz
gzip -dc "dot-sandbox-v0.4.0-linux-$arch.tar.gz" | docker load
base=ghcr.io/persik-77/dot-sandbox:v0.4.0
docker image inspect -f '{{.Os}}/{{.Architecture}} {{json .Config.Labels}}' "$base"
```

Check Linux, the native architecture and the OCI version (`0.4.0`) and revision (trusted commit SHA) before continuing. The core archive includes the base tag plus `-python-tests` and `-pdf-ocr`. Fork builds use the fork's lowercase repository name.

```bash
docker tag "$base" dot-sandbox:local
cd dot-sandbox-v0.4.0
sh ./dot-sandbox setup --smoke
```

Optional `web` (javascript, typescript, frontend, browser, fullstack) and `tools` (python, telegram, go, rust, database) sets are numbered chunks of a single gzip stream each. In a clean directory containing only the matching set and its source and checksum files, verify every part first. For example, with the same Bash settings and `arch`:

```bash
sha256sum --strict -c SHA256SUMS
cat "dot-sandbox-v0.4.0-linux-$arch-web.tar.gz".part-* | gzip -dc | docker load
```

Substitute `tools` for `web` as needed. Inspect each `v0.4.0-PROFILE` tag as above. These images do not populate a project's private environment cache.

## Managed installation

This route updates **Core only**. For Autopilot use the [checkout launcher](autopilot/install.md) with a dedicated prefix and private state. To change Autopilot versions, verify the next complete checkout independently and use a separate prefix and state directory. Keep the previous pair for rollback. Never open a newer database with older code.

Run `sh install.sh` as a user to create a fresh ~/.local/bin/dot-sandbox pointing at this trusted checkout. Keep it in place. Use the installed command with a consistent DOT_HOME. Existing setup launchers remain checkout-bound. Use a direct, user-owned bin directory on a local filesystem with hard links for `setup --install-cli`; the wrapper is published only after the write succeeds and never replaces an existing command. Use full flag names.

Run `dot-sandbox update --from-dir DIR --key TRUSTED_PUBLIC_PEM` to verify, then repeat with --apply. --online explicitly selects GitHub latest instead of local files. Obtain the public key independently. The release directory needs manifest.json, its raw OpenSSL SHA-256 detached manifest.sig and dot-sandbox-linux-ARCH.zip with files at archive root. The signed JSON has version (numeric x.y.z), settings_schema 1 and sha256 keyed by amd64 or arm64. No private key belongs here. No signed release is bundled. Use only a compatible Core ZIP: the current packer ships the 49 Core files plus `install.sh`. The updater also accepts the legacy source archive with `release_pack.py`. Additional modules, repeated metadata keys and conflicting archive paths are refused.

Activation replaces one private selector atomically. Keep the bootstrap checkout, version trees and state directory private and immutable during updates. The selector binds the 49 Core files, not unrelated additions. The lock coordinates cooperating commands; it does not protect against a writer with your privileges. Use `dot-sandbox rollback` to inspect and add --apply to switch back. Interrupted staging can leave an inactive directory. Inspect it before retry. Settings are retained. The installer does not migrate unsupported schemas.

Set `DIR` to the verified release directory and `KEY` to the independently pinned public PEM path. Check the expected version and provenance before applying; signature verification alone does not prevent a downgrade.

```sh
~/.local/bin/dot-sandbox update --from-dir "$DIR" --key "$KEY"
~/.local/bin/dot-sandbox update --from-dir "$DIR" --key "$KEY" --apply
~/.local/bin/dot-sandbox --version
```

To revert, inspect `~/.local/bin/dot-sandbox rollback`, then run `~/.local/bin/dot-sandbox rollback --apply` only after a successful preview. Verify `~/.local/bin/dot-sandbox --version` again. Recovery checks the earlier tree against its saved digest; damage to the current tree is not accepted as a new baseline. A reverse rollback to those damaged bytes will fail. If the selector is malformed or a digest changes, stop and inspect the original records and verified trees. Do not edit the hashes or remove the selector to force a switch.

## Reproduce the unsigned files

From a trusted Git checkout at the final v0.4.0 commit, run `python3 -IB release_pack.py "$(git rev-parse HEAD)" unsigned` with a new output directory. The packer reads allowlisted Git blobs, not pending edits. Both architecture names carry identical portable launcher and Python code; Docker images are separate. `manifest.json` binds the revision and both ZIP digests. The release operator signs those exact bytes outside GitHub Actions. No workflow signs or publishes these files.
