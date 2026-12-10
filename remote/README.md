# Connect from ChatGPT

Start with the demo, not a real project. The tool catalog can edit files and run commands. Neither remote option grants the executor Internet access, a host shell, or access to connector credentials.

## ChatGPT: use OpenAI Secure MCP Tunnel

Use this path when your ChatGPT workspace supports custom MCP servers and your Platform account has **Tunnels Read + Use**. You need a configured tunnel associated with the right ChatGPT workspace and a Platform runtime key. A ChatGPT subscription alone does not provision either. See [OpenAI's setup and permissions guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) and install [tunnel-client](https://github.com/openai/tunnel-client/releases/latest) outside the sandbox.

### Guided setup (demo or prepared task)

After loading the Base image and putting the official full `tunnel-client` on `PATH`, run this from the current source checkout in an interactive terminal:

```sh
python3 -I -B dot.py connect
```

The wizard checks Docker and the image, creates a disposable demo, and asks for the existing tunnel ID and **runtime** key without echoing either. For a non-root Docker operator, it uses `sudo` only to set up demo file ownership. It waits for the local readiness endpoint **and** a successful OpenAI poll, then prints the connector settings link and a demo prompt. Keep the terminal open while using the connector. Press Ctrl-C to stop the tunnel. This does not sign in to ChatGPT or create a tunnel on Platform.

Run the same command again to reuse the saved tunnel and demo. Use `dot.py connect --reconfigure` to replace the ID or key; new settings are saved only after successful startup. The key stays in an owner-only file (`$XDG_CONFIG_HOME/dot-sandbox/settings.secret`, or `~/.config/dot-sandbox/settings.secret`) outside the checkout. It is not sent to the MCP process or mounted into Docker. Keep it out of backups you share. The previous `v0.1.0` image is sufficient; the wizard is in the host-side Python source.

To switch to [a prepared task](../README.md#prepare-a-task-from-your-own-repo), stop the current wizard and run `python3 -I -B dot.py connect --task ./my-task`. This uses the same saved tunnel for the selected task. In Dot, start by reading `TASK.md` instead of `sums.py`. A new wizard does not change who can use an existing ChatGPT connector; use a private connector for tasks you do not intend to share.

### Manual setup (demo or another disposable task)

1. Create a demo with `sudo python3 -I -B dot.py demo ./demo-task`. Give the trusted non-root Docker operator traverse access to the demo task directory if needed, e.g. `sudo setfacl -m "u:$(id -un):--x" ./demo-task`. Keep the manifest private.
2. Load `CONTROL_PLANE_API_KEY` from your private secret store and set `DOT_TUNNEL_ID` to your tunnel ID. Run `sh remote/tunnel.sh /absolute/path/to/demo-task/workspace`. The helper configures, checks, and starts the official client. It uses `run.sh` locally over stdio; no public VPS port is opened. Reuse an existing configured profile with `tunnel-client run --profile dot-sandbox` rather than initializing it again.
3. In ChatGPT Plugins add a custom MCP server, choose **Tunnel**, and select the tunnel. Follow your workspace policy. If choosing **No authentication** for the *local stdio server*, the managed tunnel still authenticates the connection and controls workspace access. Do not paste the Platform key into ChatGPT.
4. In a new demo chat, select the plugin and ask Dot to read `sums.py` and report the exact return line. Confirm the tool call actually returned `return a - b`. Then ask it to fix the function and run `python -B -m unittest -q`. Read back the patch with `dot.py export`. ChatGPT workspace admission and tool selection are separate from transport tests.

## HTTPS relay: for clients that can send a bearer header

This standalone sample uses Caddy TLS on the host and a Unix socket to reach MCP inside the container's private loopback. A static bearer header is **not OAuth**. If your ChatGPT connection cannot set it, use Secure MCP Tunnel above. Do not put credentials in the URL or publish the backend without authentication.

Requirements: rootful local Docker on Linux, `nsenter`, `setpriv`, `socat`, Caddy 2.10+ and a dedicated DNS hostname. Run the proxy as an unprivileged user (by default group `caddy`, or pass its nonzero numeric GID as `DOT_RELAY_GID`). For public HTTPS, that process needs permission to bind the HTTPS port and a writable private Caddy data dir for certificates. Use a separate listener rather than replacing an unrelated active proxy.

1. Start the demo executor and Unix relay in one terminal: `sudo sh remote/serve.sh /absolute/path/to/demo-task`. It uses `/run/dot-sandbox-mcp/relay/mcp.sock`; the socket is not mounted into the executor. Stop the foreground launcher to stop the container and remove the socket.
2. Generate a bearer file outside the repo, **as the proxy user**: `(umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(36))' > /private/path/bearer.token)`. Run `sh remote/caddy.sh mcp.example.com /private/path/bearer.token` as that user. The example disables Caddy's admin API and persisted config to avoid exposing the token. Do not enable credential-bearing request logs.
3. Verify from a trusted host that can access the private token file: `python3 -I -B dot.py doctor --url https://mcp.example.com/mcp --token-file /private/path/bearer.token`. It checks TLS, rejects missing and invalid credentials, initializes MCP, lists tools and reads the demo file. It does not print the token or file contents. For a different workspace, supply an innocuous `--file` and an `--expect` substring.
4. Use that `/mcp` endpoint and the bearer header in your client. Rotate the token when access changes; stop Caddy and the relay when not in use. If the relay stops unexpectedly, check the exact process/container before removing any stale `/run/dot-sandbox-mcp` state.

Local acceptance of the relay: `sudo python3 -I -B tests/integration.py --remote`. It uses a throwaway certificate and loopback port, sends no requests to ChatGPT, and verifies the executor has no external network, proxy credentials, or extra mounts.
