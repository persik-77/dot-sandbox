# Connect from ChatGPT

Connect a prepared, disposable copy of your project; the demo is optional. The tool catalog can edit files and run commands. Neither remote option grants the executor Internet access, a host shell, or access to connector credentials.

## ChatGPT: use OpenAI Secure MCP Tunnel

Use this path when your ChatGPT workspace supports custom MCP servers and your Platform account has **Tunnels Read + Use**. You need a configured tunnel associated with the right ChatGPT workspace and a Platform runtime key. A ChatGPT subscription alone does not provision either. See [OpenAI's setup and permissions guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) and install [tunnel-client](https://github.com/openai/tunnel-client/releases/latest) outside the sandbox.

### Guided setup (demo or prepared task)

After building the [Dot Sandbox Docker image](../README.md#check-out-the-source-and-build-the-matching-image) and putting the official full `tunnel-client` on `PATH`, run this from the current source checkout in an interactive terminal:

```sh
sh ./dot-sandbox connect --task ./my-task
```

The wizard checks Docker and the image, opens the prepared copy, and asks for the existing tunnel ID and **runtime** key without echoing either. It waits for the local readiness endpoint **and** a successful OpenAI poll, then prints the connector settings link and a task prompt. Keep the terminal open while using the connector. Press Ctrl-C to stop the tunnel. This does not sign in to ChatGPT or create a tunnel on Platform.

Run the same command again to reuse the saved tunnel and task. Use `dot.py connect --reconfigure` to replace the ID or key; new settings are saved only after successful startup. The key stays in an owner-only file (`$XDG_CONFIG_HOME/dot-sandbox/settings.secret`, or `~/.config/dot-sandbox/settings.secret`) outside the checkout. It is not sent to the MCP process or mounted into Docker. Keep it out of backups you share. The local README explains how to build a native image from this checkout.

Prepare your project using the [quick start](../README.md#prepare-a-task-from-your-own-repo). To verify the connection without sharing your code, omit `--task` to create the demo. Stop the current wizard before switching tasks. A new wizard does not change who can use an existing ChatGPT connector; use a private connector for tasks you do not intend to share.

If the tunnel client exits, the wizard removes containers labeled for that invocation only. The task files stay on disk. Once the wizard has exited, run `dot.py export ./my-task --resume` to verify an already saved change without opening the tunnel or asking Dot again. Reconnect only when more editing is needed. If the wizard was killed, restart the same named session to recover its recorded process and label before opening another connection.

### Manual setup (demo or another disposable task)

1. Create a demo with `sudo sh ./dot-sandbox demo ./demo-task`. Give the trusted non-root Docker operator traverse access to the demo task directory if needed, e.g. `sudo setfacl -m "u:$(id -un):--x" ./demo-task`. Keep the manifest private.
2. Load `CONTROL_PLANE_API_KEY` from your private secret store and set `DOT_TUNNEL_ID` to your tunnel ID. Run `sh remote/tunnel.sh /absolute/path/to/demo-task/workspace`. The helper configures, checks, and starts the official client. It uses `run.sh` locally over stdio; no public VPS port is opened. Reuse an existing configured profile with `tunnel-client run --profile dot-sandbox` rather than initializing it again.
3. In ChatGPT Plugins add a custom MCP server, choose **Tunnel**, and select the tunnel. Follow your workspace policy. If choosing **No authentication** for the *local stdio server*, the managed tunnel still authenticates the connection and controls workspace access. Do not paste the Platform key into ChatGPT.
4. In a new demo chat, select the plugin and ask Dot to read `sums.py` and report the exact return line. Confirm the tool call actually returned `return a - b`. Then ask it to fix the function and run `python -B -m unittest -q`. Read back the patch with `dot.py export`. ChatGPT workspace admission and tool selection are separate from transport tests.

## HTTPS relay: for clients that can send a bearer header

This standalone sample uses Caddy TLS on the host and a Unix socket to reach MCP inside the container's private loopback. A static bearer header is **not OAuth**. If your ChatGPT connection cannot set it, use Secure MCP Tunnel above. Do not put credentials in the URL or publish the backend without authentication.

Requirements: rootful local Docker on Linux, `nsenter`, `setpriv`, `socat`, Caddy 2.10+ and a dedicated DNS hostname. Run the proxy as an unprivileged user (by default group `caddy`, or pass its nonzero numeric GID as `DOT_RELAY_GID`). For public HTTPS, that process needs permission to bind the HTTPS port and a writable private Caddy data dir for certificates. Use a separate listener rather than replacing an unrelated active proxy.

1. Start the demo executor and Unix relay in one terminal: `sudo sh remote/serve.sh /absolute/path/to/demo-task`. It uses `/run/dot-sandbox-mcp/relay/mcp.sock`; the socket is not mounted into the executor. Stop the foreground launcher to stop the container and remove the socket.
2. Generate a bearer file outside the repo, **as the proxy user**: `(umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(36))' > /private/path/bearer.token)`. Run `sh remote/caddy.sh mcp.example.com /private/path/bearer.token` as that user. The example disables Caddy's admin API and persisted config to avoid exposing the token. Do not enable credential-bearing request logs.
3. Verify from a trusted host that can access the private token file: `sh ./dot-sandbox doctor --url https://mcp.example.com/mcp --token-file /private/path/bearer.token`. It checks TLS, rejects missing and invalid credentials, initializes MCP, lists tools and reads the demo file. It does not print the token or file contents. For a different workspace, supply an innocuous `--file` and an `--expect` substring.
4. Use that `/mcp` endpoint and the bearer header in your client. Rotate the token when access changes; stop Caddy and the relay when not in use. If the relay stops unexpectedly, check the exact process/container before removing any stale `/run/dot-sandbox-mcp` state.

Local acceptance of the relay: `sudo python3 -I -B tests/integration.py --remote`. It uses a throwaway certificate and loopback port, sends no requests to ChatGPT, and verifies the executor has no external network, proxy credentials, or extra mounts.

## Named sessions (local 0.3)

Start from this source checkout and a matching locally built image; see the [README](../README.md). Use the official full `tunnel-client` for your native Linux architecture. A separate named task uses `sh ./dot-sandbox connect --task /absolute/task --session my-bot` (or `sh remote/tunnel.sh --task /absolute/task my-bot`). Give separate sessions distinct Secure MCP Tunnels, keep them in the same authorized personal account, and use only a restricted runtime key. The wizard prompts locally without echo; keep its private settings out of source, logs and chat. Review must use a separate read-only connector; see [Review](../docs/review.md).

A session holds a named lock and a local tunnel-ID lock. Reconnecting the same name (including after a crash) checks its saved journal and removes only containers with that session's unique label; unrelated sessions are not selected. Stop the old session before reconnecting or restoring. After an orderly MCP exit, its private `metrics.json` contains observed response and request bytes, not billed tokens. Show it with `dot-sandbox metrics --session my-bot` or include it with `export --metrics-session my-bot`. For custom XDG under sudo, use `metrics --session my-bot --path` as the operator and pass that path with `export --metrics`.
