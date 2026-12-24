# Dot Sandbox walkthroughs

Run these from the [full source directory](../README.md#quick-install). Use the same version throughout.

### Manual foreground transport

Alternatively, for **text-only X11 desktop**, install `xdotool` and `xclip`. Use a dedicated 1600 × 1000 display with one focused English-language Chrome window titled `Dot - Google Chrome`. Sign in yourself, open a fresh Dot chat and leave the composer empty. Run commands over SSH or from a different display so Chrome stays focused:

```sh
./dot-sandbox provider setup
./dot-sandbox provider pair
./dot-sandbox provider serve --desktop
```

Keep this terminal open. Run `./dot-sandbox provider doctor` from another terminal. It lists profiles on the local server, not the availability of each model in your account. The server listens on `127.0.0.1:18861` by default. Keep it private. Do not share the browser or clipboard with another user or queue. If sending stops halfway, check the chat before retrying. Never repeat an uncertain send automatically.

### Short owner smoke

**Unverified on live clients.** Use a trusted disposable environment, no auto-approval or automatic retries. Check `./dot-sandbox provider doctor` first. Use the same `DOT_HOME` and `DOT_PORT` in two private terminals. Require current isolated Hermes/OpenCode configs and a separately connected Cline IDE. Run one case at a time from the source root:

```sh
python3.11 -IB examples/clients071/host_smoke.py hermes
python3.11 -IB examples/clients071/host_smoke.py opencode
python3.11 -IB examples/clients071/host_smoke.py cline
```

The [verifier](../examples/clients071/host_smoke.py) creates a disposable folder; **you** run the printed CLI command or IDE task and enter just the reply marker. Check Hermes Thinking High in the Dot parent, one OpenCode read followed by native text and stop, and one Cline read and edit with the temporary conversation header. Remove that header even on failure. Stop on unsupported controls, unexpected tools, timeout or mismatch. Inspect and discard each folder afterwards. Report only version, requested pair, marker match and tool counts, never logs, headers or keys.

### Use a plain folder without GitHub or a source repository

The runner needs local Git but never creates `.git` in the original folder. It snapshots only selected files, rejects unsafe paths and stops on drift. Review the selection for secrets. This JavaScript example uses a previously built local Node profile with `node` and `sed` (set `DOT_NODE_IMAGE` to its image name or ID). No GitHub, model or upload is needed. See also the [Git example](../docs/autopilot/project061.md).

```sh
set -eu
umask 077
work=$(mktemp -d "$HOME/js-demo.XXXXXXXX")
export DOT_SANDBOX_AUTOPILOT_ROOT="$work/state"
mkdir "$work/source"
printf '%s\n' 'console.log("old")' > "$work/source/app.js"
image=$(docker image inspect --format '{{.Id}}' "${DOT_NODE_IMAGE:?}")
python3 - "$work" "$image" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
plan = dict(source=str(root/'source'), source_kind='folder', image=sys.argv[2],
            files=['app.js'], editable=['app.js'], prepare=[], build=[],
            executor=['sed','-i','s/old/new/', 'app.js'], regression=True,
            checks=[dict(id='output', argv=['node','app.js'], stdout='new\n')])
(root/'plan.json').write_text(json.dumps(plan))
PY
./dot-sandbox autopilot start example --config "$work/plan.json" --goal 'Change the greeting in app.js and verify the new output.' --json
./dot-sandbox autopilot run --all --json
./dot-sandbox autopilot status --json
test ! -e "$work/source/.git"
printf '%s\n' 'console.log("old")' | cmp - "$work/source/app.js"
```

Expect `COMPLETED`; inspect the exported patch and replay log under `$work/state/autopilot/exports/` before applying anything.

### Prepare the OpenAI tunnel

1. **Browser:** open [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels). Select the organization linked to your ChatGPT workspace, create or select a tunnel and keep its ID handy. [Can't see Tunnels?](../docs/troubleshooting.md#tunnels-access-required)
2. **Browser:** open [API keys](https://platform.openai.com/settings/organization/api-keys). Create a restricted runtime key with **Tunnels Read + Use**. Don't use an admin key. Enter it only in the terminal prompt below, never in chat.

### Install OpenAI’s tunnel client

On the Linux machine, download the **full** client from [OpenAI's v0.0.23 release](https://github.com/openai/tunnel-client/releases/tag/v0.0.23), plus `SHA256SUMS.txt`. Use the result of `uname -m`:

| Machine | ZIP to download |
| --- | --- |
| `x86_64` | `tunnel-client-v0.0.23-linux-amd64.zip` |
| `aarch64` | `tunnel-client-v0.0.23-linux-arm64.zip` |

Don't choose a `runtime` ZIP. If you're on a VPS, the ZIP and checksums must be on the VPS. In a **second Linux terminal**, open a fresh folder containing just those two downloads. Run the following in Bash. If verification fails or the destination already exists, stop and check before replacing anything.

```bash
(
  set -e
  sha256sum --ignore-missing -c SHA256SUMS.txt
  unzip tunnel-client-v0.0.23-linux-*.zip -d client
  test ! -e /usr/local/bin/tunnel-client
  sudo install -m 755 client/tunnel-client /usr/local/bin/tunnel-client
  tunnel-client --version
)
```

Return to the first terminal, still in `dot-sandbox`.

### Test your Dot connection

1. **On your PC or VPS**, open a terminal in the `dot-sandbox-v0.7.3` folder and run:

   ```sh
   sh ./dot-sandbox connect
   ```

   On the first run, enter your tunnel ID and runtime key **in the terminal**, not in ChatGPT. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In [ChatGPT Plugins](https://chatgpt.com/plugins)**, choose **Add → Add custom MCP server → Tunnel** and select your tunnel. If the plugin is already connected, skip this step.

3. **In your Dot chat**, type `@`, select your plugin and ask it to read the random file path printed in the terminal. Look for `Confirmed MCP read through the tunnel`. Then send:

   > Use only the connected Dot Sandbox. Read `sums.py` and run `python -B -m unittest -q`. Fix the bug in `sums.py`, then run the test again. Do not edit the test.

4. **Check the result.** On a fresh demo, the first test run should fail. Dot should change `return a - b` to `return a + b`, and the second run should report `OK`. Press **Ctrl+C** in the terminal when you’re done.

For reconnecting, replacing a key, or troubleshooting, see the [remote guide](../remote/README.md). The sandbox does not grant account access.

## Run six subagents in parallel

**Try it on one bug first.** Each subagent looks at the same code from a different angle. You get six reports instead of six competing edits. This is a manual ChatGPT Dot workflow, not a feature that the local Autopilot queue starts for you.

<details>
<summary>Optional: ask six agents to investigate one bug</summary>

1. Follow [Quick start](../README.md#quick-install) and [Connect ChatGPT Dot](../README.md#connect-chatgpt-dot). The offline demo alone does not connect Dot.
2. [Prepare a task](../README.md#prepare-a-task-from-your-own-repo) with the relevant source and tests. In `TASK.md`, include the failing input, expected result and actual result. Allow the six `START-N.txt` and six `REPORT-N.md` files in the task copy only.
3. [Start the tunnel](../README.md#connect-dot-and-run-the-task), select your plugin with `@` in Dot and confirm it can read `TASK.md`. Leave the tunnel running. Paste this **in Dot**, not your terminal:

```text
Use only the connected Dot Sandbox. Read TASK.md first.
Start six built-in subagents in parallel. Request model=gpt-6.2-astra
and reasoning_effort=ultra for each. If unavailable, stop and say so. Do not launch Codex or Work.
If six subagents are unavailable, tell me how many started. Do not
simulate extra agents. Report unverified model settings as unknown.

Each agent N writes START-N.txt first, then reads the task copy.
Do not edit project files. Each agent writes only its own REPORT-N.md:
1. Trace the failing input to the relevant function.
2. Describe the expected behavior and cite the source.
3. Find the smallest input that would reproduce the issue.
4. Identify edge cases the existing tests miss.
5. Propose the smallest fix and explain the trade-off.
6. Look for a case where the proposed behavior would break a caller.

Cite files and lines. Label predictions as untested. Once all agents
finish, list the files actually present, summarize disagreements and
suggest one regression test. Do not apply a fix.
```

### Verify the run

- **Starts:** Ask Dot to list `START-1.txt` through `START-6.txt` while work is in progress. Six files alone don’t prove simultaneous execution. For evidence of overlap, compare the workers’ start and finish times if available.
- **Results:** Wait for the six reports. Open them and compare their claims against the cited code. A missing report is an incomplete task, not a successful check.
- **Usage:** Record the five-hour and weekly percentages before and after the run. Note any limit message and whether a reset occurred. Unchanged percentages alone don’t prove zero consumption.
- **Finish:** [Stop the tunnel and export](../README.md#check-what-changed). Check the verification log and make sure only the expected report files were added. Don’t apply the reports as a code patch.

</details>

### 1. Check your Linux machine

Open a terminal as your **regular user**. If you're on a VPS, use the SSH window you opened for that server.

```sh
uname -m
git --version
python3 --version
docker info --format '{{.OSType}}/{{.Architecture}}'
```

Look for `x86_64` or `aarch64`, a Git version, Python 3.11 or newer and a Docker result beginning with `linux/`. If `python3` is older, a separate `python3.11` or newer can also work with the launcher.

<details>
<summary>Missing Git, Python or Docker?</summary>

On a fresh **Ubuntu 24.04** server, install Git, Python and the ZIP utility:

```sh
sudo apt update
sudo apt install git python3 python3-venv unzip tar openssl
```

Install [Docker Engine for Ubuntu](https://docs.docker.com/engine/install/ubuntu/) or [choose your distribution](https://docs.docker.com/engine/install/). If `docker info` only works with sudo, follow [Docker's access instructions](https://docs.docker.com/engine/install/linux-postinstall/#manage-docker-as-a-non-root-user), reconnect and repeat the check. Docker access grants administrator-level privileges. Only grant it to a trusted user.

</details>

## Example projects

Try the same task three ways: double a number.

- [Python bot](../examples/python-bot/): type `/double 21` in the terminal and check that the bot replies `42`. No account needed.
- [React form](../examples/react/): enter a number and calculate the result in the browser.
- [React form with a Python API](../examples/fullstack/): follow the request from the form to the server and back.

### VPS login from a PC or phone

1. Run the same command in your SSH terminal. Approve a private Xvfb desktop. The wizard checks for a usable saved session before requesting access to the display.
2. If sign-in is necessary, approve the one-time HTTPS viewer. Open the terminal link directly in your browser and choose **Open private Chrome**. No viewer install, domain or manual port forwarding is required for HTTPS. Do not copy the link into a messenger or share it.
3. Sign in **inside the VPS Chrome window**, not in the terminal. On a phone, tap the remote field, then **Keyboard**. Swipe to scroll, pinch to zoom. Open a new Dot on first use, or the previously paired Dot when reconnecting. No Enter or refocusing is needed. The viewer closes before the API starts. Cancel with Ctrl+C; after a disconnect or expiry (at most five minutes), use `./dot-sandbox provider login` for a new link.
4. The API remains on **the VPS's** `127.0.0.1`, not on the client device. To restore a valid session at VPS boot, use `./dot-sandbox provider up --autostart` or `./dot-sandbox provider autostart on` after setup. `provider stop` stops the current instance; `provider autostart off` removes boot registration. See [Provider lifecycle and trust boundaries](../provider061/README.md#managed-sign-in-and-recovery).

**Viewer test scope:** local synthetic TLS, screen/input and process recovery tests only. For current Linux VPS sign-in use [Cloudflare Quick Tunnel + noVNC](../provider061/README.md) or SSH. Public deployment, real Dot sign-in, a physical phone and an actual reboot are not attested. If HTTPS fails, the wizard offers a separately confirmed **SSH fallback**. To select it explicitly run `./dot-sandbox provider login --ssh`. Only in this fallback, forward the printed loopback port locally to that same port on the VPS, open the printed loopback URL and choose Connect. Remove the forward afterwards.

### Prompts to copy

**Find the cause first**

> Use only Dot Sandbox. Read TASK.md, run the project tests and explain the first failure. Show me the relevant code and wait before editing anything.

**Fix the bug**

> Use only Dot Sandbox. Read TASK.md and reproduce the bug. Make the smallest fix in the task copy. Leave the tests unchanged. Run them again and show me the changes and any failures.

### Check what changed

Press **Ctrl+C** in the terminal to stop the tunnel. Make sure nothing else is writing to the task, then run:

```sh
sudo sh ./dot-sandbox export ./my-task
```

The command prints the results directory. It contains:

- `changes.patch` — what Dot changed.
- `tests.log` — output from the verification command.
- `result.json` — the result, source commit, patch SHA-256, check command, and image ID.

Read `changes.patch` and `tests.log` before applying anything. If the fix looks wrong, leave your project as it is. Passing tests only cover what those tests check.

### Try a local task

From the `dot-sandbox-v0.7.3` directory on Linux, as your regular user:

```sh
umask 077
export DOT_SANDBOX_AUTOPILOT_ROOT=$(mktemp -d "$HOME/demo.XXXXXXXX")
sh ./dot-sandbox autopilot status --json
printf '%s\n' 'Fix the addition error in sums.py. Keep the tests unchanged.' | sh ./dot-sandbox autopilot start my-bot --profile Standard --mode Standard --json
sh ./dot-sandbox autopilot status --json
```

The first list should be empty. The second should show a task in `CREATED` state. **That means saved locally, not sent to Dot.** Keep this terminal open to reuse the same queue. [View history](../docs/demo-source.md) · [Install or remove the launcher](../docs/autopilot/install.md)

## How it works

Suppose your app says `2 + 3 = -1`. Ask Dot to reproduce the bug and fix it without changing the test. Here's the change you should see in the included demo:

```diff
 def total(a, b):
-    return a - b
+    return a + b
```

The first test fails. The second passes. You can read the change before deciding whether to use it. If you only want an explanation, ask Dot to investigate without editing, or use [read-only review](../docs/review.md).

## FAQ

**Why does the first test fail?** The example deliberately starts with a subtraction bug. Look at the second test result and the final diff.

**Does setup also connect Hermes?** No. If you just want to use ChatGPT, skip Hermes. For the separate local integration, see [Dot Provider](../README.md#set-up-dot-provider).

**Do I need ChatGPT Plus?** No account is needed for the local demo. For the live connection, check [Dot access](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) and [tunnel permissions](https://platform.openai.com/settings/organization/tunnels) in your workspace. A plan name alone doesn't confirm both.

**Do I need a paid API key?** The demo makes no model API calls. The ChatGPT connection needs a restricted OpenAI key to use the tunnel. Check your account's billing terms. Never paste the key into chat.

**Do I need Codex?** No. Dot can use the sandbox tools directly.


**Can I use a home PC instead of a VPS?** Yes, on native Linux (amd64 or arm64). The OpenAI tunnel doesn't require opening an inbound port.

**Can Dot damage my project?** The sandbox gives Dot a copy, not your original folder. Other tools you give an agent may still have access. Remote clients can transmit selected files, so leave secrets out. For inspection without edits or commands, use [read-only review](../docs/review.md).

**Do I have to write a plugin?** No. [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in Docker. You add the existing tunnel in ChatGPT.

**Can I use Hermes, Claude Code or Cursor?** Yes, the [client setup guide](../docs/integrations.md) covers configuration for each. Check your client's version and permissions. The Dot demo doesn't test those clients.

**What the local tests cover.** A controlled browser page exercised image and document preparation, tool-result matching and delivery of text before the final response. Those tests did not use a signed-in Dot. With `stream: true`, a final-only source can still yield just one text chunk. Tool arguments are buffered. Neither client configuration nor a requested reasoning level proves what ran. See the [live acceptance protocol](../docs/provider070-acceptance.md).

**What you share.** The client may send system instructions, conversation history, tool definitions and tool results to the connected Dot chat. The client executes approved tools, not the provider. Use a dedicated test project and a separate chat for each trust boundary. This is not an official Dot API. [Usage observations](../README.md#does-it-consume-usage-limits) are not a promise of unlimited access.
