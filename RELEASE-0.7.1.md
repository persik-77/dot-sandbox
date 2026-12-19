# Dot Sandbox 0.7.1 — Setup & Security

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

Use the full source for Provider and Autopilot. The Core update ZIP is not a full installation. Verify the detached signature and checksums as described in the [installation guide](README.md) before extraction.

```sh
tar -xzf dot-sandbox-v0.7.1-source.tar.gz
cd dot-sandbox-v0.7.1
./dot-sandbox --version
sh ./bootstrap071.sh
```

- Provider setup, profile management, local Chrome and temporary remote login. The HTTPS viewer depends on availability of its relay. SSH forwarding remains available.
- Fresh Dot pairing recognizes the standard English welcome. Existing conversations, drafts and ambiguous tabs are not eligible for automatic pairing.
- Long structured prompts preserve repeated spaces and protect link-like text from rich editor reformatting.
- Local file review before sharing, plus scoped MCP checks. Review the selected files before confirming.

See the [client guide](docs/clients071.md) for client-specific setup. Profile generation alone does not establish client compatibility. Model and effort labels identify requested profiles, not independent proof of the underlying model.
