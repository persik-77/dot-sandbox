# Review a committed snapshot in ChatGPT Dot

Review exposes a manually published, read-only snapshot of **one** Git project. It exposes `list_dir`, `read_file`, and `search_text` only. It cannot run commands, edit files, or see your live checkout. An answer is limited to the snapshot and the paths and lines actually read.

## 1. Publish the tiny demo locally

Start with a fresh checkout that contains `review.py` and `run.sh`. Follow the [README](../README.md#download-the-dot-sandbox-docker-image) to verify and load the published Linux x86-64 image as `dot-sandbox:local`. You need Git, Python 3.11+, and Docker access as your local operator. The runner mounts only the published snapshot and its own server script, read-only, with networking disabled inside the container.

From the checkout root, check the exact files and bytes at the current commit:

```sh
git rev-parse --show-toplevel
git rev-parse HEAD
git ls-tree -r --name-only HEAD -- examples/demo
git show HEAD:examples/demo/sums.py
git show HEAD:examples/demo/test_sums.py
```

If your release uses different demo filenames, use the exact committed Python paths listed by `git ls-tree` and inspect their committed bytes with `git show` before proceeding. Review the selected files for credentials and private data before every publish. File filtering is not secret detection.

Create a local JSON file outside the checkout, for example `/home/you/dot-review/profile.json`. Create its parent first with `mkdir -m 700 /home/you/dot-review` (or use an existing private directory). Substitute the real checkout path, the exact approved demo paths, and the full `git rev-parse HEAD` value:

```json
{
  "repo": "/home/you/src/dot-sandbox",
  "include": ["examples/demo/sums.py", "examples/demo/test_sums.py"],
  "store": "/home/you/dot-review/snapshots",
  "approved_revision": "PASTE_THE_FULL_REVIEWED_HEAD_REVISION"
}
```

Publish and verify locally from the checkout root:

```sh
python3 -I -B review.py update /home/you/dot-review/profile.json
python3 -I -B review.py --self-test-docker
```

The update prints the snapshot revision and file count. The self-test uses its own disposable fixture and does not upload your demo. To inspect your actual profile locally with an MCP stdio client, use `python3 -I -B /home/you/src/dot-sandbox/review.py serve /home/you/dot-review/profile.json`; call `list_dir` with `{"path":"examples/demo"}`, then `read_file` with `{"path":"examples/demo/sums.py","start_line":1,"limit":8}`. Confirm the listed files and committed contents before connecting a tunnel.

## 2. Open a separate tunnel for Review

Use one personal ChatGPT account/workspace with custom MCP access. In [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), create a **new** Secure MCP Tunnel linked to that workspace. Do not reuse a writable sandbox tunnel. In [API keys](https://platform.openai.com/settings/organization/api-keys), create a dedicated restricted runtime key with **Tunnels Read + Use** only. Do not use an admin key, change authentication modes, or open a public port.

Install the supported **full** official [OpenAI tunnel-client release](https://github.com/openai/tunnel-client/releases/latest), not the `runtime`-only archive. Confirm `tunnel-client --version`. Run the following in a local interactive Bash terminal, editing only the two paths. Embedded paths must be absolute and use only ASCII letters, digits, `/`, `.`, `_`, `-`, `:`, or `@`; the client splits the command string, so do not use spaces, commas, quotes, or shell punctuation. The key is prompted without echo. It is not put in arguments, a saved profile, shell history, screenshots, logs, or ChatGPT.

```bash
(
  set +x
  set -euo pipefail
  umask 077
  app=/home/you/src/dot-sandbox
  profile=/home/you/dot-review/profile.json
  safe='^/[A-Za-z0-9_./:@-]+$'
  [[ "$app" =~ $safe && "$profile" =~ $safe && -f "$app/review.py" && -f "$profile" ]] || {
    printf '%s\n' 'Set valid shell-safe absolute paths first.' >&2; exit 2;
  }
  state=$(mktemp -d "${TMPDIR:-/tmp}/dot-review-tunnel.XXXXXXXX")
  trap 'unset runtime_key; rm -rf -- "$state"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  read -r -p 'New Review tunnel ID: ' tunnel_id </dev/tty
  read -r -s -p 'Restricted runtime key (hidden): ' runtime_key </dev/tty
  printf '\n' >/dev/tty
  [[ -n "$tunnel_id" && -n "$runtime_key" && "$runtime_key" != sk-admin-* ]] || exit 2
  mcp_command="env -u CONTROL_PLANE_API_KEY DOT_SANDBOX_IMAGE=dot-sandbox:local python3 -I -B $app/review.py serve $profile"

  CONTROL_PLANE_API_KEY="$runtime_key" tunnel-client init \
    --sample sample_mcp_stdio_local --profile dot-review --profile-dir "$state" \
    --tunnel-id "$tunnel_id" --mcp-command "$mcp_command" \
    --health-listen-addr 127.0.0.1:0 >/dev/null 2>&1 || {
      printf '%s\n' 'Tunnel init failed; check the supported full client and tunnel ID.' >&2; exit 1;
  }
  CONTROL_PLANE_API_KEY="$runtime_key" tunnel-client doctor \
    --profile dot-review --profile-dir "$state" >/dev/null 2>&1 || {
      printf '%s\n' 'Tunnel doctor failed; check Docker access, tunnel ID, and key permissions.' >&2; exit 1;
  }
  printf '%s\n' 'Preflight passed. Keep this terminal open while testing the new connector.'
  CONTROL_PLANE_API_KEY="$runtime_key" tunnel-client run \
    --profile dot-review --profile-dir "$state" --health.listen-addr 127.0.0.1:0 \
    --health.url-file "$state/health.url" --control-plane.poll-channel=main \
    --control-plane.exit-on-required-upgrade --log.level warn >/dev/null 2>&1 || {
      printf '%s\n' 'Tunnel client stopped; check client compatibility and tunnel access.' >&2; exit 1;
  }
)
```

The profile directory is temporary and owner-only. The runtime key is passed only in the official client's environment, stripped from the MCP child, and not saved by this setup. Keep the listener on loopback; the official tunnel handles the outbound connection.

## 3. Verify in ChatGPT and stop

1. In [ChatGPT Plugins](https://chatgpt.com/plugins), choose **Add → Add custom MCP server**, set **Connection → Tunnel**, and select the new Review tunnel. Set **Authentication → No authentication** for this tunneled stdio target: the private Secure MCP Tunnel already authenticates the connection and the local target has no HTTP endpoint or OAuth layer. Do not use this setting for a public Server URL. Name the connector distinctly (for example **Dot Sandbox Review**), confirm the warning, choose **Create as a plugin**, then **Connect** if prompted. Do not edit the existing writable connector.
2. In your private Dot chat, select only that connector and ask: “List `examples/demo`, read up to eight lines of `examples/demo/sums.py`, and search that file for `return`. Quote only the return line and give its path, line number and snapshot revision. Do not edit or run anything.” Compare the response to `git show` and the published revision. Only `list_dir`, `read_file` and `search_text` should be available.
3. When finished, disable or disconnect the test connector, press **Ctrl+C** in the terminal to stop the client and its stdio session, and revoke the dedicated test key in Platform. Remove the test connector/tunnel if no longer needed. No persistent local key file needs to be kept.

To refresh Review, commit the intended source, inspect the exact selected bytes, set `approved_revision` to that full commit hash, and run `update` again. The running process will not switch snapshots. Stop and restart the tunnel client to make a new session use the newly published revision; use a new dedicated restricted key if you revoked the old one.
