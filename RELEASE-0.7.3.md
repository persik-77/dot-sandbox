# Dot Sandbox 0.7.3 — Existing Chrome sessions and Auto routing

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

- **Keep Chrome open.** [Attach to a dedicated Dot chat](provider061/README.md#reuse-an-existing-dot-conversation-linux) on Linux without restarting Chrome or signing in again.
- **Choose Auto or Astra.** Auto answers greetings and selected short numeric questions directly. Explicit Astra requests stay on the helper route.
- **Continue a conversation.** Ask about a previous image without uploading it again when the conversation and helper still match.
- **Check uncertain sends.** If the connection drops, inspect the original turn before retrying. The Provider blocks automatic replay of ambiguous sends.

## Install

Use the full source for Provider and Autopilot. The Linux Core ZIPs are updater packages only. See [installation and live timings](README.md#provider-models). Download the named tarball, SHA256SUMS and SHA256SUMS.sig together. Set TRUSTED_KEY to the path of the independently verified publisher public key before extracting.

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
awk 'NF==2 && $2=="dot-sandbox-v0.7.3-source.tar.gz"{print;n++} END{if(n!=1)exit 1}' SHA256SUMS | sha256sum --strict -c -
tar -xzf dot-sandbox-v0.7.3-source.tar.gz
cd dot-sandbox-v0.7.3
./dot-sandbox --version
```

## Experimental Provider

Auto (6.2 Sol) is a routing label. The parent model is not independently verified. Replace old Sol IDs with `dot-auto` or select an explicit Astra preset. The default remains `astra-6.2-ultra`. Use manual Astra for image descriptions. Auto images require trusted child telemetry. Live replies were final-only. OpenCode 1.15.12 timed out after Provider completion; check your chat before retrying. Keep old profiles and state separate until the new setup is verified.
