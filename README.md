# Dot Sandbox

**Give ChatGPT Dot a copy of your code. Keep the final say over every change.**

Ask Dot to fix a bug, run the tests and show you exactly what changed. You choose the files Dot can see through the sandbox. It works on a separate copy, so you can reject a bad fix without undoing anything in your project.

[Dot Provider](#set-up-dot-provider) · [Autopilot](#autopilot) · [Six subagents](#run-six-subagents-in-parallel) · [Usage limits](#does-it-consume-usage-limits) · [Quick start](#quick-start) · [FAQ](#faq)

> Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

## Choose your setup · 0.7.2

**[Download the signed 0.7.2 release](https://github.com/persik-77/dot-sandbox/releases/tag/v0.7.2).** Use the **full source** directory on Linux as a regular user. Core update ZIPs do not include Provider or Autopilot. The published 0.7.0 instructions are [here](https://github.com/persik-77/dot-sandbox/blob/v0.7.0/README.md).

| Goal | Run one command from the full source directory |
| --- | --- |
| [Dot Provider](#set-up-dot-provider) — use your ChatGPT Dot session from an agent | `./dot-sandbox provider up` |
| [Sandbox + MCP](#connect-chatgpt-dot) — share selected files and run tools | `./dot-sandbox connect` |
| [Autopilot](#set-up-autopilot) — set up a project and its checks | `./dot-sandbox autopilot setup` |

**Provider only?** No Docker or MCP tunnel required. Sign in to ChatGPT in the dedicated Chrome window and open one fresh Dot chat. Leave the composer empty. The Provider recognizes the standard English Dot welcome messages; a user conversation, draft, or attachment is not a fresh chat. Keep only one Dot tab open. On a headless VPS, see [PC and phone login](#vps-login-from-a-pc-or-phone) for the temporary HTTPS viewer, publication prerequisite and SSH fallback. Codex authorization does not sign you in to Dot.

The first successful interactive setup prints the endpoint, local API key and profiles together. Select a detected client or skip. See [client configuration](docs/clients071.md) and [file review](docs/security071.md).

**Installer menu:** `sh ./bootstrap071.sh` checks requirements (option 5) or installs signed release files (options 1–4). Installation through the menu requires published 0.7.2 assets and the publisher fingerprint from an independent trusted source. Until release, use the direct commands above in a reviewed checkout. Do not pipe downloaded scripts into a root shell.

## How it works

Suppose your app says `2 + 3 = -1`. Ask Dot to reproduce the bug and fix it without changing the test. Here's the change you should see in the included demo:

```diff
 def total(a, b):
-    return a - b
+    return a + b
```

The first test fails. The second passes. You can read the change before deciding whether to use it. If you only want an explanation, ask Dot to investigate without editing, or use [read-only review](docs/review.md).

| I want to… | Start here |
| --- | --- |
| See it work without an account or my own code | [Run the local demo](#quick-start) |
| Ask Dot to work on a bug from ChatGPT | [Connect Dot](#connect-chatgpt-dot), then [share selected files](#use-your-own-project) |
| Ask Dot questions from Hermes instead of switching windows | [Dot Provider](#set-up-dot-provider) |
| Save tasks for later or explore automatic assignment | [Autopilot](#autopilot) |

<a name="dot-provider-for-hermes"></a>

## Dot Provider — OpenAI-compatible API

**Use ChatGPT Dot from a compatible coding agent without switching windows.** Dot Provider runs locally and supports a subset of OpenAI Chat Completions (`POST /v1/chat/completions`). It sends your request to an already connected Dot session and returns the reply to your client. A custom provider setting alone doesn't guarantee compatibility.

**Default: Astra 6.2 Ultra** (`astra-6.2-ultra`). The [0.7.2 guide](provider061/README.md) covers seven presets and two Hermes Thinking models. These are instructions to Dot, not independent proof of the underlying model or billing. See [release notes](RELEASE-0.7.2.md).

| Family | Available profile IDs |
| --- | --- |
| Astra | `astra-6.2-ultra`, `astra-6.2-max`, `astra-6.2-xhigh`, `astra-6.2-high` |
| Sol | `sol-6.2-ultra`, `sol-6.2-max`, `sol-6.2-high` |

For separate `model` and `reasoning_effort` fields, see the [request example and limits](provider061/README.md#contract-and-limits). The experimental browser transport accepts multiple PNG, JPEG or WebP images. PDF, Office, tables, code and text are extracted locally; a scan also needs OCR and a confirmed image upload. **Desktop and accessibility are text-only.** Live Vision, tool continuation, latency and incremental output on this build still need validation. This is not a full OpenAI API implementation.

**What the local tests cover.** A controlled browser page exercised image and document preparation, tool-result matching and delivery of text before the final response. Those tests did not use a signed-in Dot. With `stream: true`, a final-only source can still yield just one text chunk. Tool arguments are buffered. Neither client configuration nor a requested reasoning level proves what ran. See the [live acceptance protocol](docs/provider070-acceptance.md).

**What you share.** The client may send system instructions, conversation history, tool definitions and tool results to the connected Dot chat. The client executes approved tools, not the provider. Use a dedicated test project and a separate chat for each trust boundary. This is not an official Dot API. [Usage observations](#does-it-consume-usage-limits) are not a promise of unlimited access.

[Set up Dot Provider →](#set-up-dot-provider) · [Connect Hermes](#connect-hermes-and-send-a-first-request) · [Connect OpenCode](#connect-opencode) · [Cline IDE](#connect-cline-ide) · [Owner smoke](#short-owner-smoke)

<a name="autopilot-offline-candidate"></a>

## Autopilot

**Dot Provider carries a conversation. Autopilot manages a queue.** You can try the queue without setting up the provider.

For code changes, [configure a project](docs/autopilot/project061.md) with an image, exact source paths, an executor and required checks. Run offline jobs in order, or explicitly share one task with a paired Dot. Review the patch and the independent replay before applying anything. No automatic merge or deployment.

### Autopilot v2 — experimental

On a separately configured host, the example can assign text tasks to available Dot sessions, look up a confirmed result after interruption and request up to two corrections for a wrong answer when you supplied an exact reference. It does not automatically judge arbitrary code changes, merge patches or deploy your app. [See the source and offline tests](experimental/workspace/README.md).

[Try a local task →](#try-a-local-task)

## Run six subagents in parallel

**Try it on one bug first.** Each subagent looks at the same code from a different angle. You get six reports instead of six competing edits. This is a manual ChatGPT Dot workflow, not a feature that the local Autopilot queue starts for you.

<details>
<summary>Optional: ask six agents to investigate one bug</summary>

1. Follow [Quick start](#quick-start) and [Connect ChatGPT Dot](#connect-chatgpt-dot). The offline demo alone does not connect Dot.
2. [Prepare a task](#prepare-a-task-from-your-own-repo) with the relevant source and tests. In `TASK.md`, include the failing input, expected result and actual result. Allow the six `START-N.txt` and six `REPORT-N.md` files in the task copy only.
3. [Start the tunnel](#connect-dot-and-run-the-task), select your plugin with `@` in Dot and confirm it can read `TASK.md`. Leave the tunnel running. Paste this **in Dot**, not your terminal:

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
- **Finish:** [Stop the tunnel and export](#check-what-changed). Check the verification log and make sure only the expected report files were added. Don’t apply the reports as a code patch.

</details>

## Does it consume usage limits?

**What we tested.** In one [bug-fix run](docs/dot-mcp-usage.md), Dot used the sandbox without launching Codex. The displayed five-hour and weekly balances stayed at 100% and 73%. In a separate experiment, four Dot sessions produced 24 start files. These observations don't prove unlimited use or simultaneous execution. [Try the six-agent walkthrough](#run-six-subagents-in-parallel).

In an earlier trial we requested GPT-6.3 Astra with Persistent reasoning and recorded 24 start files across four sessions. That shows activity, not simultaneous execution or the actual model. The walkthrough above requests a different profile (GPT-6.2 Astra, Ultra). Availability varies. Neither a request nor a reply verifies billing or proves unlimited usage.

The following measurements come from two separate experiments, not the six-subagent run.

In [a ChatGPT Plus test](docs/dot-mcp-usage.md), Dot fixed a Python bug through MCP without launching Codex. The usage page showed **100% of the five-hour allowance and 73% of the weekly allowance remaining** both before and after the fix.

In a separate **Dot Lab** trial, our private Autopilot prototype ran 28 research batches through Dot directly over **1 hour 57 minutes**, including gaps between batches. We measured that interval from the first start to the last batch closing. The percentages above apply only to the bug fix, not to the full trial. They don’t establish unlimited usage.

## What you need

- **For the demo:** a Linux PC or a Linux server you control (a VPS), running on x86-64 or ARM64. You'll need Git to work with snapshots, Python 3.11+ to run it, Docker Engine for the isolated workspace, and permission to use `sudo`. The first build needs internet access. Tests run inside a container without internet access.
- **To talk to Dot:** access to ChatGPT Dot, custom MCP servers and [Tunnels](https://platform.openai.com/settings/organization/tunnels) in your workspace. Check access before spending time on the live setup. A subscription alone doesn't guarantee these features. You don't need Codex or Hermes for this path.
- **On Windows, macOS or a phone?** Use a Linux VPS. Connect to it with your SSH app and run the terminal commands **on the server**. Open ChatGPT on your usual device. Don't paste Linux commands into PowerShell or a Dot chat. Native Windows and macOS setup isn't covered here.

## Let a coding assistant help you install it

If you already use Hermes, Claude Code, Codex or another assistant with terminal access to your Linux machine, paste this prompt there. Otherwise skip to [Quick start](#quick-start).

```text
Help me check the Dot Sandbox 0.7.2 from the archive I provide.
First check Linux architecture, Git, Python 3.11+, Docker Engine, tar and whether
my normal user can run docker info. Explain anything missing. Ask before
installing system packages, using sudo, changing permissions or replacing
an existing Docker image. Don't change existing projects or browser profiles.
Extract the preview into a fresh folder. Verify the version, then run the
README local demo. Show me the failing test, the fix and the passing test.
Stop there. Don't connect accounts, read secrets or start a public service.
Tell me what to do next in ChatGPT if I decide to connect Dot.
```

If the assistant already completed the demo, go straight to [Connect ChatGPT Dot](#connect-chatgpt-dot).

<a name="quick-start--v040"></a>
<a name="local-setup"></a>
<a name="check-out-the-source-and-build-the-matching-image"></a>

## Quick start

The following manual steps target the signed **0.7.2** release. See [Choose your setup](#choose-your-setup--072).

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

### 2. Download and run the demo

In a new directory, place `dot-sandbox-v0.7.2-source.tar.gz`, `SHA256SUMS` and the detached signature `SHA256SUMS.sig` from the same release. Set `TRUSTED_KEY` to the absolute path of the publisher's public PEM key verified through an independent channel. If any file or the trusted key is missing, stop. Do not extract an unverified archive. The build uses the local image name `dot-sandbox:local` by default. If another project uses that name, choose a separate machine or set `DOT_SANDBOX_IMAGE` to a new name before building.

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
grep -E '^[0-9a-f]{64}  dot-sandbox-v0\.7\.2-source\.tar\.gz$' SHA256SUMS | sha256sum --strict -c -
test ! -e dot-sandbox-v0.7.2 && test ! -L dot-sandbox-v0.7.2 || exit 1
tar -xzf dot-sandbox-v0.7.2-source.tar.gz
cd dot-sandbox-v0.7.2
sh ./dot-sandbox --version
sh ./dot-sandbox setup --build --smoke
```

Expect `Verified OK`, an `OK` checksum and `Dot Sandbox 0.7.2`. Keep this terminal in the `dot-sandbox-v0.7.2` folder for the remaining commands. Keep 0.6.0 workspaces intact. For a side-by-side installation, use separate private state directories. In particular, never point Provider's `DOT_HOME` at the managed Core directory or at an earlier session.

### 3. Check that it worked

Look for these lines in the output:

```text
read -> failing test -> patch -> passing test -> Git diff
Docker and native image: ready
```

**The first failure is intentional.** The demo starts with broken code and fixes it. If you see the diff at the top of this page, your local sandbox works. No message has been sent to ChatGPT yet.

Already built it? `sh ./dot-sandbox setup --check` checks the existing installation. [Wrong folder or no output?](docs/troubleshooting.md#check-your-folder)

## Connect ChatGPT Dot

This step is for Sandbox tools, not for the standalone Provider. The tunnel lets ChatGPT reach the sandbox tools without you opening a public port. MCP is the protocol ChatGPT uses to call those tools. **Keep the terminal and ChatGPT open side by side.**

### Prepare the OpenAI tunnel

1. **Browser:** open [OpenAI Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels). Select the organization linked to your ChatGPT workspace, create or select a tunnel and keep its ID handy. [Can't see Tunnels?](docs/troubleshooting.md#tunnels-access-required)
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

1. **On your PC or VPS**, open a terminal in the `dot-sandbox-v0.7.2` folder and run:

   ```sh
   sh ./dot-sandbox connect
   ```

   On the first run, enter your tunnel ID and runtime key **in the terminal**, not in ChatGPT. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In [ChatGPT Plugins](https://chatgpt.com/plugins)**, choose **Add → Add custom MCP server → Tunnel** and select your tunnel. If the plugin is already connected, skip this step.

3. **In your Dot chat**, type `@`, select your plugin and ask it to read the random file path printed in the terminal. Look for `Confirmed MCP read through the tunnel`. Then send:

   > Use only the connected Dot Sandbox. Read `sums.py` and run `python -B -m unittest -q`. Fix the bug in `sums.py`, then run the test again. Do not edit the test.

4. **Check the result.** On a fresh demo, the first test run should fail. Dot should change `return a - b` to `return a + b`, and the second run should report `OK`. Press **Ctrl+C** in the terminal when you’re done.

For reconnecting, replacing a key, or troubleshooting, see the [remote guide](remote/README.md). The sandbox does not grant account access.

## Set up Dot Provider

### Start the local provider

Run `./dot-sandbox provider up` as a regular user on Linux amd64 with Python 3.11+. The wizard checks Chrome Stable, the display, port and dependencies. If Chrome is not in your signed package sources, [install Chrome](https://www.google.com/chrome/) first. The browser profile is separate from your usual one. On a local desktop, use the new Chrome window directly. Leave only the dedicated Dot tab open with no draft or attachments. Keep Chrome running; it need not have focus. Approve the anonymous challenge only when ready to send a request. For scanned PDFs also install `tesseract-ocr`, `tesseract-ocr-eng`, `tesseract-ocr-rus` and `fonts-dejavu-core`.

### VPS login from a PC or phone

1. Run the same command in your SSH terminal. Approve a private Xvfb desktop. The wizard checks for a usable saved session before requesting access to the display.
2. If sign-in is necessary, approve the one-time HTTPS viewer. Open the terminal link directly in your browser and choose **Open private Chrome**. No viewer install, domain or manual port forwarding is required for HTTPS. Do not copy the link into a messenger or share it.
3. Sign in **inside the VPS Chrome window**, not in the terminal. On a phone, tap the remote field, then **Keyboard**. Swipe to scroll, pinch to zoom. Open a new Dot on first use, or the previously paired Dot when reconnecting. No Enter or refocusing is needed. The viewer closes before the API starts. Cancel with Ctrl+C; after a disconnect or expiry (at most five minutes), use `./dot-sandbox provider login` for a new link.
4. The API remains on **the VPS's** `127.0.0.1`, not on the client device. To restore a valid session at VPS boot, use `./dot-sandbox provider up --autostart` or `./dot-sandbox provider autostart on` after setup. `provider stop` stops the current instance; `provider autostart off` removes boot registration. See [Provider lifecycle and trust boundaries](provider061/README.md#managed-sign-in-and-recovery).

**Viewer test scope:** local synthetic TLS, screen/input and process recovery tests only. HTTPS requires the publisher's matching static viewer and a reachable localhost.run relay. Public deployment, real Dot sign-in, a physical phone and an actual reboot are not attested. If HTTPS fails, the wizard offers a separately confirmed **SSH fallback**. To select it explicitly run `./dot-sandbox provider login --ssh`. Only in this fallback, forward the printed loopback port locally to that same port on the VPS, open the printed loopback URL and choose Connect. Remove the forward afterwards.

### Manual foreground transport

Alternatively, for **text-only X11 desktop**, install `xdotool` and `xclip`. Use a dedicated 1600 × 1000 display with one focused English-language Chrome window titled `Dot - Google Chrome`. Sign in yourself, open a fresh Dot chat and leave the composer empty. Run commands over SSH or from a different display so Chrome stays focused:

```sh
./dot-sandbox provider setup
./dot-sandbox provider pair
./dot-sandbox provider serve --desktop
```

Keep this terminal open. Run `./dot-sandbox provider doctor` from another terminal. It lists profiles on the local server, not the availability of each model in your account. The server listens on `127.0.0.1:18861` by default. Keep it private. Do not share the browser or clipboard with another user or queue. If sending stops halfway, check the chat before retrying. Never repeat an uncertain send automatically.

### Connect Hermes and send a first request

For adjustable effort select **Dot Thinking** (`custom:dot-thinking`, `/hermes/v1`) and a base model. For Ultra use **Dot** (`custom:dot-local`) and `astra-6.2-ultra` or `sol-6.2-ultra` without a separate effort. The stock custom OpenAI selector can turn Ultra into Max before sending. See [compatibility and owner checks](docs/provider072.md) before upgrading an existing profile.

```sh
./dot-sandbox provider hermes chat -m astra-6.2-ultra
```

Ask for a short reply, then ask a follow-up in the same conversation. This starts Hermes with a separate generated configuration, not your normal profile. For an unchanged model, tool schema, binding and matching history, the adapter asks Dot to continue the previously reported helper. This is not a guarantee of persistence.

### Connect OpenCode

In a disposable project, use the absolute path to the launcher in your extracted copy:

```sh
/path/to/dot-sandbox-v0.7.2/dot-sandbox provider opencode run --format json -m dot-local/astra-6.2-ultra 'Reply only READY'
```

If the JSON client produces no stdout for 300 seconds, the launcher stops it and exits 124. On Linux with `/usr/bin/setpriv`, the client also stops if the wrapper dies. This does not cancel a request already submitted to Dot. Check the original session before taking further action.

The wrapper returns nonzero on incomplete JSON output. To allow one public session export for an incomplete final step, set `DOT_OPENCODE_RECOVER=export` **before** starting a new run. Only exit 0 with a known unfinished step qualifies. Recovered events have `recovered: true`. Empty stdout or exit 124 gives no recovery. For a fresh run, `DOT_OPENCODE_DIAGNOSTICS=1` adds bounded `dot-oc` milestones to stderr. Native logs and JSON remain private. An isolated `400` indicator is not an HTTP status. Never repeat an uncertain prompt. [Limits and acceptance](docs/provider072.md). OpenCode may also load your existing settings.

### Connect Cline IDE

With a ready local provider run `./dot-sandbox provider connect --cline` from the full source. This guides a detected IDE extension, **not Cline CLI**. Require a separate empty IDE profile on the provider host, private key storage, OpenAI Compatible Chat Completions and custom headers. If these cannot be isolated, stop. Enter a listed preset ID to consent (or `yes` for the displayed default). In that profile only, use the displayed `/v1` base URL, model and headers, no separate effort override, and enter the key only in the protected UI. Send the one-time challenge from a new chat. Confirm only the exact reply.

Reconnecting reuses the namespace and checks a fresh receipt. `./dot-sandbox provider disconnect --cline` guides restoration and forgets the local note with consent. It cannot change IDE settings or revoke the shared key. For native tools, an independent task ID is mandatory from the first request. [Profile and tool limits](docs/clients071.md).

### Short owner smoke

**Unverified on live clients.** Use a trusted disposable environment, no auto-approval or automatic retries. Check `./dot-sandbox provider doctor` first. Use the same `DOT_HOME` and `DOT_PORT` in two private terminals. Require current isolated Hermes/OpenCode configs and a separately connected Cline IDE. Run one case at a time from the source root:

```sh
python3.11 -IB examples/clients071/host_smoke.py hermes
python3.11 -IB examples/clients071/host_smoke.py opencode
python3.11 -IB examples/clients071/host_smoke.py cline
```

The [verifier](examples/clients071/host_smoke.py) creates a disposable folder; **you** run the printed CLI command or IDE task and enter just the reply marker. Check Hermes Thinking High in the Dot parent, one OpenCode read followed by native text and stop, and one Cline read and edit with the temporary conversation header. Remove that header even on failure. Stop on unsupported controls, unexpected tools, timeout or mismatch. Inspect and discard each folder afterwards. Report only version, requested pair, marker match and tool counts, never logs, headers or keys.

### Stop or remove

For a managed instance run `./dot-sandbox provider stop`; for a foreground server use Ctrl+C. `./dot-sandbox provider remove` moves the private state directory aside for recovery. It does not erase stored history. Keep that directory private. See [Provider details](provider061/README.md) for storage, limits and transport options. The [older workspace adapter](experimental/workspace/README.md) is separate; its ports, keys and snapshots are not interchangeable with this provider.

## Set up Autopilot

### Configured projects

Use [the runnable offline example](docs/autopilot/project061.md) to queue a Git project, run a regression and export a verified patch. A plain `start` only saves the goal. The [queue reference](docs/autopilot/README.md), [public Bridge](docs/public-bridge/README.md) and [Hermes tools](docs/hermes-tools/README.md) describe separate interfaces, not prerequisites for the offline executor.

### Experimental single-file repair

The 0.7.2 preview also offers a separate [Docker repair command](provider061/README.md#optional-docker-check-experimental). It sends the task description and one explicitly selected source file to Dot. It checks a failing baseline and tests each proposed change on a fresh Docker copy. It can ask for up to two corrections after a confirmed assertion failure. It stops on unclear results. Only simple Python arithmetic functions with unittest evidence are supported; this is not a general code reviewer. Inspect the patch yourself. It never merges or deploys it.

### Try a local task

From the `dot-sandbox-v0.7.2` directory on Linux, as your regular user:

```sh
umask 077
export DOT_SANDBOX_AUTOPILOT_ROOT=$(mktemp -d "$HOME/demo.XXXXXXXX")
sh ./dot-sandbox autopilot status --json
printf '%s\n' 'Fix the addition error in sums.py. Keep the tests unchanged.' | sh ./dot-sandbox autopilot start my-bot --profile Standard --mode Standard --json
sh ./dot-sandbox autopilot status --json
```

The first list should be empty. The second should show a task in `CREATED` state. **That means saved locally, not sent to Dot.** Keep this terminal open to reuse the same queue. [View history](docs/demo-source.md) · [Install or remove the launcher](docs/autopilot/install.md)

## Use your own project

### Use a plain folder without GitHub or a source repository

The runner needs local Git but never creates `.git` in the original folder. It snapshots only selected files, rejects unsafe paths and stops on drift. Review the selection for secrets. This JavaScript example uses a previously built local Node profile with `node` and `sed` (set `DOT_NODE_IMAGE` to its image name or ID). No GitHub, model or upload is needed. See also the [Git example](docs/autopilot/project061.md).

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

### Prepare a task from your own repo

This example assumes your project contains `sums.py` and `test_sums.py`. Replace `/path/to/source` with the full path to your Git project. Change the filenames, task and test command to match it. Use a new task folder each time.

```sh
sudo sh ./dot-sandbox prepare /path/to/source ./my-task \
  --include sums.py --include test_sums.py \
  --operator-gid "$(id -g)" \
  --task 'Fix the addition regression' --check 'python -B -m unittest -q'
```

- **Files.** Each `--include` selects one regular file from the commit chosen by `--revision` (`HEAD` by default). Uncommitted changes are not copied.
- **Task copy.** `prepare` creates a fresh Git baseline, `TASK.md`, and `output/`. Dot cannot change the saved source commit or verification command.
- **Before sharing.** Common credential paths, Git metadata, symlinks, and submodules are rejected. Read the selected files anyway: a credential in an ordinary source file will still be copied.

The group in `--operator-gid` must be trusted. Omit the flag if you will only access the task as root.

### Connect Dot and run the task

1. **Start the tunnel.** As your normal Docker user, run:

   ```sh
   sh ./dot-sandbox connect --task ./my-task
   ```

   Pass the prepared task directory, not your original repo or the `workspace/` subdirectory. Wait for `Tunnel ready and OpenAI polling succeeded`, then leave the terminal open.

2. **In Dot**, select the same plugin with `@`. Confirm the file read as in the [demo](#test-your-dot-connection). Choose a prompt below.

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

## FAQ

**Why does the first test fail?** The example deliberately starts with a subtraction bug. Look at the second test result and the final diff.

**Does setup also connect Hermes?** No. If you just want to use ChatGPT, skip Hermes. For the separate experimental client, see [Dot Provider](#set-up-dot-provider).

**Do I need ChatGPT Plus?** No account is needed for the local demo. For the live connection, check [Dot access](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) and [tunnel permissions](https://platform.openai.com/settings/organization/tunnels) in your workspace. A plan name alone doesn't confirm both.

**Do I need a paid API key?** The demo makes no model API calls. The ChatGPT connection needs a restricted OpenAI key to use the tunnel. Check your account's billing terms. Never paste the key into chat.

**Do I need Codex?** No. Dot can use the sandbox tools directly.


**Can I use a home PC instead of a VPS?** Yes, on native Linux (amd64 or arm64). The OpenAI tunnel doesn't require opening an inbound port.

**Can Dot damage my project?** The sandbox gives Dot a copy, not your original folder. Other tools you give an agent may still have access. Remote clients can transmit selected files, so leave secrets out. For inspection without edits or commands, use [read-only review](docs/review.md).

**Do I have to write a plugin?** No. [Coding Tools MCP](https://github.com/xyTom/coding-tools-mcp) runs in Docker. You add the existing tunnel in ChatGPT.

**Can I use Hermes, Claude Code or Cursor?** Yes, the [client setup guide](docs/integrations.md) covers configuration for each. Check your client's version and permissions. The Dot demo doesn't test those clients.

## Advanced features

- [Advanced guide](docs/advanced.md): separate tests, save progress, recover a session and build offline environments.
- [First project](docs/quickstart.md) · [Command reference](docs/reference.md) · [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Compatibility and updates](docs/compatibility.md)

## Example projects

Try the same task three ways: double a number.

- [Python bot](examples/python-bot/): type `/double 21` in the terminal and check that the bot replies `42`. No account needed.
- [React form](examples/react/): enter a number and calculate the result in the browser.
- [React form with a Python API](examples/fullstack/): follow the request from the form to the server and back.

[Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md)

[![smoke](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)