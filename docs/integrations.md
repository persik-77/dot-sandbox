# Connect a client

These are **MCP client settings**, not an adapter for sending a goal to Dot. For the offline candidate see [Autopilot](autopilot/README.md), the [Public Bridge](public-bridge/README.md) and [Hermes Tools](hermes-tools/README.md). Neither optional integration is enabled by installing the Autopilot launcher.

For Dot use `dot connect` and the printed OpenAI settings links. Add the custom tunnel plugin, select it in a chat and request the displayed random path with read_file. A matching MCP response confirms transport access. It cannot establish the identity of the person using the client. Review stays read-only and uses a selected source read instead.

Run `dot integrate CLIENT NAME` after preparing a local task. Use --task PATH for a particular disposable task. --output FILE creates a new file exclusively. Inspect and manually merge the snippet into the client's local settings. No credentials are embedded.

|Client|Format|
|---|---|
|claude, cursor|JSON mcpServers|
|codex|TOML mcp_servers|
|hermes|JSON object usable as YAML mcp_servers|
|vscode|JSON servers|
|dot|Tunnel instructions|

Review launches review.py serve. Writable profiles launch run.sh. Use a local account with access to the disposable workspace and Docker. Check the client version and trust prompts. No external client was exercised by the offline suite.
