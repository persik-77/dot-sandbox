# Dot Sandbox

**[Dot Sandbox 0.14.0](https://github.com/persik-77/dot-sandbox/releases/tag/v0.14.0) is the stable release.** For guided setup, download and verify the [full source archive](https://github.com/persik-77/dot-sandbox/releases/download/v0.14.0/dot-sandbox-v0.14.0-source.tar.gz). Windows, macOS and browser integration remain experimental.

[Performance and limits](docs/perf121.md): fast responses apply to a limited set of public questions. General questions still use a helper and may take longer. Live tests did not confirm incremental helper output.

[Quickstart, opt-in project memory, experimental context retrieval, dashboard and recovery](docs/ds011.md). Provider remains experimental. [Trusted plans](docs/autopilot/trusted.md) can run independent steps in parallel, verify the combined changes and export one patch. This opt-in preview does not replace your existing connector.

[🐧 Install on Linux](#quick-install) · [🪟 Windows Preview](windows/README.md) · [🍎 macOS Preview](docs/darwin074.md) · [Requirements](#requirements)

**Use ChatGPT Dot from your favorite coding agent. No Codex login or separate model API key required for Provider.**

Connect Hermes, OpenCode or Cline to Dot. Or give Dot a copy of selected files, run your tests and decide which changes to keep.

[Get started](docs/start.md) · [Install with AI](#install-with-chatgpt-or-claude) · [Usage limits](#does-it-consume-usage-limits) · [Download 0.14.0](https://github.com/persik-77/dot-sandbox/releases/tag/v0.14.0)

> **No visible Codex/Work usage in our Dot subagent workflows.** [What we observed](#does-it-consume-usage-limits)

Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.

> **Use your own ChatGPT account.** Provider drives a ChatGPT session in a browser that you sign in to yourself. Automating the ChatGPT web app may conflict with OpenAI's terms of service and can lead to your account being limited or restricted — use it at your own risk. The Provider does not bypass or disable any anti-bot or Cloudflare check; if ChatGPT shows a challenge in the Provider browser, complete it or sign in again there manually.

![Dot edits a copy of names.py, runs the tests and returns a patch and test log](docs/media/sandbox-workflow.gif)

*Dot works on a copy. You get a patch and a test log to review before changing your project.* [Animated walkthrough · 12s · MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/sandbox-workflow.mp4)

## See a real fix

A list contained both `Alice` and `ALICE`. The function needed to remove duplicates but keep the first spelling and the original order.

```text
Before     2 of 4 tests passed
Change     Dot edited names.py to compare names with str.casefold()
After      4 of 4 tests passed on an independent rerun
```

[Read the test notes](docs/dot-mcp-usage.md) · [Try a different bug locally without ChatGPT](#try-a-local-demo)

![Dot fixes case-sensitive name matching in names.py and reruns the four tests](docs/media/mcp-fix.gif)

*Dot uses MCP to edit names.py, not the tests. Comparing names with `casefold()` removes the duplicate while keeping the first spelling.* [Animated walkthrough · 28s · MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/mcp-fix.mp4)

## Why Dot Sandbox?

| What you want | What to use | What you can skip |
| --- | --- | --- |
| Use Dot in your coding agent | [Provider](#set-up-dot-provider) | Codex login, separate model API key, Docker and MCP tunnel |
| Review code without editing it | [Sandbox Review](#use-your-own-project) | Write access to the original project |
| Fix a bug and see what changed | [Sandbox Fix](#use-your-own-project) | Uploading a repository to GitHub |
| Queue work and check results later | [Autopilot](#autopilot) | Model calls for local queue management |

Install only the part you need. Provider connects a client to Dot; it does not sandbox that client's own tools.

## Does it consume usage limits?

**Our experience with Dot subagents**

Throughout our use of ChatGPT Dot outside Codex and Work, we never saw the displayed 5-hour or weekly Codex/Work balances decrease from running Dot subagents. We used Astra 6.2 and, before December 17, 2026, Astra 6.3.

**Documented example: a direct MCP bug fix**

This separate run used Dot directly, without starting Codex or a subagent. Here is what the usage page showed:

| Displayed balance | Before | After |
| --- | ---: | ---: |
| 5-hour | 100% | 100% |
| Weekly | 73% | 73% |

[What we measured](docs/dot-mcp-usage.md) · The percentages were unchanged on two refreshes. They are not token counts or a billing guarantee for Provider, Autopilot or subagents.

- **No model calls:** saving tasks, viewing the local queue and running the offline demo after setup.
- **No separate model API key:** Provider uses a signed-in Dot session. ChatGPT usage limits can still apply.
- **A different kind of key:** connecting ChatGPT to Sandbox tools requires a restricted tunnel key. Never paste it into a chat.

## Choose your setup

**New here?** Pick one row, [check your platform](#requirements) and [download the source](#quick-install) before running its command.

| I want to… | First command | What happens next |
| --- | --- | --- |
| [Use Dot from an agent](#set-up-dot-provider) | `./dot-sandbox provider up` | Sign in and select a client. No Docker or OpenAI tunnel. |
| [Work on my own code](#use-your-own-project) | `./dot-sandbox setup --check` | Check Docker, prepare selected files, then use `connect --task`. |
| [Connect Sandbox tools to ChatGPT](#connect-chatgpt-dot) | `./dot-sandbox connect` | After tunnel setup, connect the built-in task. |
| [Queue tasks locally](#autopilot) | `./dot-sandbox autopilot setup` | Configure a project. A queued task has not run yet. |

Prefer a menu? [Open the setup guide](docs/start.md#linux-menu).

## AI Playground and video guides

**[Use your own project](#use-your-own-project)** — skip the demo, choose the files Dot can work on and review the patch before changing your original. No GitHub upload required.

**[Try the optional demo](examples/ai-playground/PLAYGROUND.md)** — tell the chat “My name is Alex.” Then ask “What is my name?” The practice copy forgets. Fix it and compare your result with the working copy. Two more exercises cover a stuck agent counter and a duplicated usage charge.

[Download main](https://github.com/persik-77/dot-sandbox/archive/refs/heads/main.zip), unzip it and open `examples/ai-playground/practice/index.html` in your browser. The demo is a local simulation: no build, API key or Dot connection required.

## Install with ChatGPT or Claude

**Not sure what to install?** Describe what you want to do. Paste this into ChatGPT, Claude, Hermes or another assistant. Without terminal access it can guide you, not install software on your behalf.

```text
Help me set up https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md first. I'm a beginner.
Ask what I want to achieve. Recommend only what I need.
Check the target OS, architecture, existing tools and installation.
Use the latest stable full source, not a Core updater ZIP.
If you have terminal access, perform setup. Otherwise guide me
one step at a time. Preserve my files and profiles. Ask before
privileged changes, installs, service changes or sending content.
Let me sign in locally. Never ask for secrets in chat.
Verify the selected feature with a real example. Show me how to
use it, stop it and undo changes. Tell me what remains unverified.
```

[Agent instructions](AGENTS.md) · [Claude Code](CLAUDE.md) · [Setup decision tree](docs/agent-install.md) · [Platform matrix](docs/platforms.json)

### Pick a specific goal

<details>
<summary>Use Dot in my coding agent</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Connect Dot Provider to my preferred coding client. Detect Hermes,
OpenCode, Cline IDE, OpenClaw or Continue where installed. Preserve
my profile, explain Auto vs Astra, and verify a unique reply. Do not
install Docker or a tunnel for Provider alone.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

<details>
<summary>Work on my own project</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Prepare a disposable Sandbox copy from selected files. My folder may
not use GitHub. Show what will be shared, exclude secrets, and help
me verify a small task. Show the patch and test results without
changing the original.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

<details>
<summary>Automate tasks with Autopilot</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Set up Autopilot with a project, executor, queue and checks. Explain
local work vs sending a task to Dot. Verify a real completed task
and its output, not just queue creation. Do not enable deployment.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

<details>
<summary>Set up a VPS</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Check my VPS architecture, resources, installed services and port
conflicts. Recommend compatible components. Help me sign in
privately from my phone or PC without exposing public ports. Verify
each selected feature.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

<details>
<summary>Update an existing installation</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Compare my installed version with the latest stable release. Back up
my configuration privately and keep the old checkout for rollback.
Use the full source for Provider or Autopilot. Verify before
switching and show how to roll back.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

<details>
<summary>Fix a setup problem</summary>

```text
https://github.com/persik-77/dot-sandbox
Read README.md and AGENTS.md. Check my target OS and existing setup.
Find the first failing component. Check versions, dependencies and
relevant redacted diagnostics. Use the troubleshooting guide. Do not
reinstall by default or resend an uncertain request. Fix only the
cause and verify the result.
Ask before making changes or sending data. Keep secrets local.
Without terminal access, guide me one step at a time.
```

</details>

## Requirements

| Platform | What works in 0.14.0 | Where to start |
| --- | --- | --- |
| **Linux** | Main platform. Managed Provider on amd64; Docker Sandbox on amd64 and arm64. Linux isolation is required for Native MCP workers and MP4 decoding. | [Linux setup](#quick-install) |
| **Windows** | Provider preview: setup and profile checks. Full Windows 11 support is not certified. | [Windows port notes](windows/README.md), [Linux VM for Sandbox, Autopilot, MCP and MP4](docs/vm-hosts.md), or a Linux VPS |
| **macOS** | Apple Silicon preview. Without the Linux VM, there is no MP4 and documents are limited to CSV, TSV, TXT and Markdown up to 64 KiB. | [Mac setup](docs/darwin074.md), [Linux VM for Sandbox, Autopilot, MCP and MP4](docs/vm-hosts.md) |

**Using a phone?** You can sign in to a supported VPS setup from a browser. The server runs the software, not the phone.

**ChatGPT:** Check that your account actually has Dot. For Sandbox tools, check Tunnels access too. The offline demo needs neither.

### Linux requirements by feature

| Requirement | Provider (managed) | Sandbox + MCP | Autopilot |
| --- | --- | --- | --- |
| Linux | amd64 | amd64 or arm64 | Linux for launcher |
| Python | 3.11+ | 3.11+ | 3.11+ |
| Git | For cloning | For snapshots | For Git projects |
| Chrome Stable | Yes | Not required on server | Only for browser-based routes |
| Docker Engine | No | Yes | For container jobs, not local queue |
| ChatGPT Dot | Yes | For live use only | Only for Dot jobs |
| MCP tunnel | No | Yes for ChatGPT tools | Only for workflows using MCP |
| OpenAI key | No separate model API key | Restricted tunnel key, not an admin key | None for local queue |

<details>
<summary>Platform safety and upgrade details</summary>

In a reviewed **full checkout** use `./dot-sandbox --version` and `./dot-sandbox autopilot --help`. The signed Core updater ZIP does **not** install Provider or Native MCP. Keep your previous checkout and configuration until the new one has passed your own checks.

- Linux: the [private Native MCP relay](docs/private-relay.md) is a one-task local transport, not a remote endpoint or an automatic replacement for your existing plugin. Do not retry an uncertain delivery. Reconcile the claim and result first.
- macOS arm64: see [Darwin installation](docs/darwin074.md). If the address-space limit is unavailable, the document worker accepts only CSV, TSV, TXT and Markdown up to 64 KiB. MP4 is unavailable. The [Linux VM](docs/vm-hosts.md) removes both limits.
- Windows: Provider support is experimental. Use a private, local, user-owned directory. A refused ACL check is not permission to change an existing profile. Native MCP workers and MP4 decoding require Linux or the [WSL2 VM](docs/vm-hosts.md).

</details>

## Quick install

**Guided setup from the verified full source folder (Python 3.11+):** [Windows](Install.cmd) · [Apple Silicon](Install.command) · [Linux](Install.command). Open `Install.cmd` on Windows or `Install.command` on Mac; on Linux run `sh Install.command`. Do not download the launcher alone. Choose Provider to skip Docker and Linux VMs. The other modes use Docker on Linux, WSL2 on Windows or Lima on macOS (requires Homebrew). Review the prompts before installing packages. Windows may require administrator approval and a restart. Sign in yourself. Keep this folder after setup. Windows and macOS remain previews.

![Check the Linux setup, then spot why one running task shows up as two.](docs/media/quick-install.gif)

*Check the Linux setup, then spot why one running task shows up as two.* [Animated walkthrough · 25s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/quick-install.mp4)

**Linux terminal, as your regular user.** Run this in a fresh directory, not in ChatGPT. On a VPS, use SSH. This downloads the complete 0.14.0 source; it does not install dependencies or start services.

```sh
git clone --branch v0.14.0 --depth 1 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
./dot-sandbox --version
```

Expect `Dot Sandbox 0.14.0`. Stay in this directory. Prefer a signed download? Use the [source archive instructions](#verify-the-source-archive) instead. Core updater ZIPs **do not contain Provider or Autopilot**.

**Next:** [Connect a coding agent](#set-up-dot-provider) · [Try the offline demo](#try-a-local-demo) · [Set up a queue](#set-up-autopilot)

<a name="quick-start--v040"></a>
<a name="local-setup"></a>
<a name="check-out-the-source-and-build-the-matching-image"></a>

### Try a local demo

<details>
<summary>Try a bug fix without a ChatGPT account or your own code</summary>

After [downloading the source](#quick-install) and [checking Docker](docs/walkthroughs072.md#1-check-your-linux-machine), run `./dot-sandbox setup --build --smoke`. The first build needs internet and can replace the local Docker image. The test runs offline. Review any sudo prompt.

The demo changes `return a - b` to `return a + b` and reruns the same test. [See the diff](docs/walkthroughs072.md#how-it-works).

**Expected output**

```text
read -> failing test -> patch -> passing test -> Git diff
Docker and native image: ready
```

**The first failure is intentional.** The demo starts with broken code and fixes it. If you see that change, your local sandbox works. No message has been sent to ChatGPT yet.

Already built it? `sh ./dot-sandbox setup --check` checks the existing installation. [Wrong folder or no output?](docs/troubleshooting.md#check-your-folder)

</details>

## What's new in 0.14.0

[Scaling and context guide](docs/scaling140.md) — opt-in Multi-Dot preview, local text retrieval, private panel links, tool handling, compatibility and known limitations. Single-provider operation remains the default. This is not a native million-token model upgrade.

## Previous release: 0.13.1

**Steering (opt-in API).** For a bound non-streaming text request ending in a user message, set `Idempotency-Key: step-1` and `X-Dot-Steerable: 1`. Send the full revised history in the same scope with `Idempotency-Key: step-2` and `X-Dot-Supersede: step-1`. While the first request is still generating, Provider drains it, suppresses the obsolete response (including tool calls), then processes the replacement. The first client must treat `409 superseded` as terminal. Check the replacement independently. This is not a remote interrupt: it cannot retract work already sent, and a delivery of unknown status blocks progress until inspected. Queued replacement still works without the opt-in. Clients must send these headers; this does not patch Hermes itself.

**Linux attached Chrome (opt-in).** Set `DOT_REATTACH_PROFILE=1` before startup to allow reconnection after the same browser executable restarts with the same private single-profile directory (`Default` only). Reopen the original pinned chat. Only idle, unambiguous sessions qualify; this does not launch Chrome, replay requests or clear pending delivery markers. If reattachment fails, inspect the browser and restart Provider explicitly.

## Previous release: 0.13.0

Provider now rejects identical calls in a parallel batch and stops a fourth consecutive identical batch after three unchanged results. A new user instruction resets this check. Do not retry rejected actions blindly. This guard is not a substitute for application-level idempotency.

## Previous release: 0.12.1

[Fast Auto and recovery](docs/perf121.md): bounded unit conversions and fixed vocabulary, progress-aware observation and no-send recovery for stored replies. Open questions still use a helper.

### Included since 0.12.0

[Provider context and timing](docs/provider012.md): replace queued requests, preserve identical tool descriptions once on oversized requests and profile latency. These are not guarantees of a model response time.

### Included since 0.11.1

Start the guided installer from the full source directory. Choose Provider alone for a native setup without a VM, or add the Linux tools. Windows and macOS support remains experimental.

### Included since 0.11.0

[Trusted plans](docs/autopilot/trusted.md#plans-with-several-steps) can run up to four independent steps in parallel and join their changes into one verified patch. Set resource limits before approval. If a check fails, bounded recovery stops at the configured limit. Trusted mode is still opt-in and does not change your current connector.

Use `./dot-sandbox autopilot progress PLAN_ID` to see the last verified step and what needs attention. On Linux and macOS, `provider stop` also supports cancelling a managed sign-in wait once the supervisor is registered.

### Also available since 0.9.0

Use [Trusted tasks](docs/autopilot/trusted.md) to work on several files in a disposable copy. Native MCP now handles clients that send protocol metadata on each request. When switching an existing tunnel, refresh the connector’s tools before starting a new chat. See the [changelog](CHANGELOG.md) for recovery and platform support.

### Also available since 0.8.0

On Linux, [queue isolated Python checks](sandbox_next/README.md#linux-autopilot-queue-a-single-file-fix) and export the patch without changing the original. Register a local Git checkout or folder, check a proposed Python change against its original revision and review a syntax-checked diff without running the proposal. Supplied test digests are not approval. [Owner commands](sandbox_next/README.md) · [Changelog](CHANGELOG.md)

### Also available since 0.7.4

- **Keep Chrome open.** [Attach to a dedicated Dot chat](provider061/README.md#reuse-an-existing-dot-conversation-linux) on Linux without restarting Chrome or signing in again.
- **Choose Auto or Astra.** Auto answers greetings and selected short numeric questions directly. Explicit Astra requests stay on the helper route.
- **Continue a conversation.** Ask about a previous image without uploading it again when the conversation and helper still match.
- **Check uncertain sends.** If the connection drops, inspect the original turn before retrying. The Provider blocks automatic replay of ambiguous sends.

- **Keep a local queue across restarts.** The optional [Native MCP tools](docs/native-mcp074.md) support a persistent queue. They do not automatically migrate existing plugins.
- **Let a failing test guide the next fix.** [Experimental Python repair](#experimental-single-file-repair) can ask for up to two corrections.
- **Try Windows or Apple Silicon.** [Compare preview features with Linux](#requirements).

[Models and live timings](#provider-models) · [Changelog](CHANGELOG.md)

## Supported AI agents

| Client | Setup | Check before use |
| --- | --- | --- |
| [Hermes](#connect-hermes-and-send-a-first-request) | Managed profile or isolated launcher | Dot Thinking vs explicit Ultra preset |
| [OpenCode](#connect-opencode) | Managed profile or isolated launcher | JSON completion and timeout rules |
| [OpenClaw](docs/clients071.md) | Configuration adapter | Review the profile diff |
| [Continue](docs/clients071.md) | Configuration adapter | Check the supported configuration format |
| [Cline IDE](#connect-cline-ide) | Guided, separate profile | Custom headers required; not Cline CLI |
| Other clients | Manual Chat Completions configuration | [API subset and limits](provider061/README.md#contract-and-limits) |

These are integration paths, not a guarantee that every client version supports every feature.

## Set up Dot Provider

Dot Provider sends requests from a local Chat Completions endpoint to a signed-in Dot chat. You do not need a Codex login. Client instructions, tool results and history can reach Dot. Use a disposable project for your first request.

![A question travels from Hermes through the local Provider to ChatGPT Dot, then the answer returns to Hermes](docs/media/hermes-provider.gif)

*Ask a question in Hermes. The local Provider forwards it to your signed-in Dot chat and brings the answer back to your terminal.* [Animated walkthrough · 20s · MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/hermes-provider.mp4)

```sh
./dot-sandbox provider up
```

**On a Linux VPS?** [Phone login](provider061/README.md) uses noVNC and a temporary Cloudflare link. Install cloudflared first, or use `./dot-sandbox provider login --ssh` for private forwarding.

Sign in yourself in the dedicated Chrome window. Open one fresh Dot tab with the standard English welcome, no draft or attachment. Keep Chrome running. Choose a detected client or skip. The wizard prints the local endpoint, profiles and a private key. Do not share that key.

Run `./dot-sandbox provider doctor` to check the local server. **A model list is not a successful reply.** Ask your client to reply with a short unique phrase and check it in the Dot chat.

[Hermes](#connect-hermes-and-send-a-first-request) · [OpenCode](#connect-opencode) · [Cline](#connect-cline-ide) · [OpenClaw and Continue](docs/clients071.md)

<details>
<summary>Models, measured response times and limits</summary>

### Provider models

**Default: Astra 6.2 Ultra.** [Dot Provider](docs/provider.md) is experimental. Select a preset or send a base model and effort separately.

| Selection | Thinking | API model ID |
| --- | --- | --- |
| Auto (6.2 Sol) | Automatic | `dot-auto` |
| Astra 6.2 | Low, Medium, High, XHigh, Max, Ultra | `gpt-6.2-astra` with `reasoning_effort` on `/v1` |
| Astra 6.2 presets | Fixed by ID | `astra-6.2-high`, `astra-6.2-xhigh`, `astra-6.2-max`, `astra-6.2-ultra` |

**Auto (6.2 Sol)** is the label for automatic routing, not a guarantee of which model runs in the parent chat. Other requests can go to an Astra helper. Separate Sol presets have been removed. Reconnect managed profiles and update saved model IDs. For images, select Astra: the standard Auto route rejects images without verified helper delivery (HTTP 422).

### Live response times

| One live request per row | Time to first text |
| --- | ---: |
| Auto · arithmetic | 4.72 s |
| Auto · unit conversion | 4.08 s |
| Astra Ultra · 40-item text sequence | 16.83 s |
| Astra Ultra · read a code from an image | 18.77 s |
| Astra Ultra · read a second code without re-uploading | 15.24 s |

These are individual Linux tests, not averages or speed guarantees. The parent Dot described the image to the helper. Hermes returned the expected text. Each tested reply arrived as one content event. SSE forwards real updates when available; it does not split a finished answer to simulate streaming.

For separate `model` and `reasoning_effort` fields, see the [request example and limits](provider061/README.md#contract-and-limits). The experimental browser transport accepts multiple PNG, JPEG or WebP images. PDF, Office, tables, code and text are extracted locally; a scan also needs OCR and a confirmed image upload. **Desktop and accessibility are text-only.** This is not a full OpenAI API implementation.

</details>

### VPS login from a PC or phone

<details>
<summary>Show instructions</summary>

Run `./dot-sandbox provider up` over SSH. Use the private Chrome viewer to sign in, not a chat or the terminal. The API stays on VPS loopback. [Viewer requirements and SSH fallback](docs/walkthroughs072.md#vps-login-from-a-pc-or-phone).

</details>

### Connect Hermes and send a first request

<details>
<summary>Show instructions</summary>

For adjustable effort select **Dot Thinking** (`custom:dot-thinking`, `/hermes/v1`) and a base model. For Ultra use **Dot** (`custom:dot-local`) and `astra-6.2-ultra` without a separate effort. For a fixed preset on `/v1`, the top-level `reasoning_effort: none` sent by the Hermes launcher means no separate override: the preset still applies. The stock custom OpenAI selector can turn Ultra into Max before sending. See [compatibility and owner checks](docs/provider072.md) before upgrading an existing profile.

```sh
./dot-sandbox provider hermes chat -m astra-6.2-ultra
```

Ask for a short reply, then ask a follow-up in the same conversation. This starts Hermes with a separate generated configuration, not your normal profile. For an unchanged model, tool schema, binding and matching history, the adapter asks Dot to continue the previously reported helper. This is not a guarantee of persistence.

</details>

### Connect OpenCode

<details>
<summary>Show instructions</summary>

**Known issue:** OpenCode 1.15.12 timed out waiting for output even after Provider completed the request. Check the original chat before retrying.

In a disposable project, use the absolute path to the launcher in your extracted copy:

```sh
/path/to/dot-sandbox-v0.14.0/dot-sandbox provider opencode run --format json -m dot-local/astra-6.2-ultra 'Reply only READY'
```

If the JSON client produces no stdout for 300 seconds, the launcher stops it and exits 124. On Linux with `/usr/bin/setpriv`, the client also stops if the wrapper dies. This does not cancel a request already submitted to Dot. Check the original session before taking further action.

The wrapper returns nonzero on incomplete JSON output. To allow one public session export for an incomplete final step, set `DOT_OPENCODE_RECOVER=export` **before** starting a new run. Only exit 0 with a known unfinished step qualifies. Recovered events have `recovered: true`. Empty stdout or exit 124 gives no recovery. For a fresh run, `DOT_OPENCODE_DIAGNOSTICS=1` adds bounded `dot-oc` milestones to stderr. Native logs and JSON remain private. An isolated `400` indicator is not an HTTP status. Never repeat an uncertain prompt. [Limits and acceptance](docs/provider072.md). OpenCode may also load your existing settings.

</details>

### Connect Cline IDE

<details>
<summary>Show instructions</summary>

With a ready local provider run `./dot-sandbox provider connect --cline` from the full source. This guides a detected IDE extension, **not Cline CLI**. Require a separate empty IDE profile on the provider host, private key storage, OpenAI Compatible Chat Completions and custom headers. If these cannot be isolated, stop. Enter a listed preset ID to consent (or `yes` for the displayed default). In that profile only, use the displayed `/v1` base URL, model and headers, no separate effort override, and enter the key only in the protected UI. Send the one-time challenge from a new chat. Confirm only the exact reply.

Reconnecting reuses the namespace and checks a fresh receipt. `./dot-sandbox provider disconnect --cline` guides restoration and forgets the local note with consent. It cannot change IDE settings or revoke the shared key. For native tools, an independent task ID is mandatory from the first request. [Profile and tool limits](docs/clients071.md).

</details>

### Short owner smoke

<details>
<summary>Show instructions</summary>

[Check a disposable task for each client](docs/walkthroughs072.md#short-owner-smoke). For a [manual X11 setup](docs/walkthroughs072.md#manual-foreground-transport), use a separate display. [Test coverage and limitations](docs/provider072.md).

</details>

### Stop or remove

<details>
<summary>Show instructions</summary>

For a managed instance run `./dot-sandbox provider stop`; for a foreground server use Ctrl+C. `./dot-sandbox provider remove` moves the private state directory aside for recovery. It does not erase stored history. Keep that directory private. See [Provider details](provider061/README.md) for storage, limits and transport options. The [older workspace adapter](experimental/workspace/README.md) is separate; its ports, keys and snapshots are not interchangeable with this provider.

</details>

## Vision and documents

![Match a screenshot to CSV rows and find the request counted twice.](docs/media/vision-csv.gif)

*Match a screenshot to CSV rows and find the request counted twice.* [Animated walkthrough · 30s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/vision-csv.mp4)

**Use the supported browser transport for attachments.** Desktop and accessibility transports are text-only.

| Send | Try asking |
| --- | --- |
| A screenshot | “Which button overlaps the title?” |
| Two images | “What changed between these screens?” |
| A CSV file | “What value is in row 12, column B?” |
| A text-based PDF or Office document | “List the deadlines mentioned in this document.” |

Text extraction runs locally. Extracted content can still be sent to Dot. Scanned pages require OCR and confirmed image upload. [Attachment limits](provider061/README.md#contract-and-limits)

## Use your own project

![Select two local files and review a memory fix without changing the original.](docs/media/own-project.gif)

*Select two local files and review a memory fix without changing the original.* [Animated walkthrough · 25s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/own-project.mp4)

**Start with a folder. No GitHub upload required.** Select the files you want to share. For a first run, choose Review.

| Mode | What Dot can do in the sandbox |
| --- | --- |
| Review | Read selected files without editing them |
| Fix | Change a disposable copy and propose a patch |
| Build | Add or edit files within the approved scope |
| Optimize | Compare performance and check correctness |

[Mode details](docs/advanced.md) · [Use a plain folder](docs/walkthroughs072.md#use-a-plain-folder-without-github-or-a-source-repository)

You can skip the demo. Check the [Linux prerequisites](docs/walkthroughs072.md#1-check-your-linux-machine) and run `./dot-sandbox setup --check`. If only the image is missing, `./dot-sandbox setup --build` downloads dependencies and builds it. This may replace `dot-sandbox:local`; set `DOT_SANDBOX_IMAGE` to a new name first if needed.

### Use a plain folder without GitHub or a source repository

<details>
<summary>Show instructions</summary>

[Run a folder task](docs/walkthroughs072.md#use-a-plain-folder-without-github-or-a-source-repository) without initializing Git in the original folder. For a committed Git project, follow the steps below.

</details>

### Prepare a task from your own repo

<details>
<summary>Show instructions</summary>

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

</details>

### Connect Dot and run the task

<details>
<summary>Show instructions</summary>

1. Set up the [MCP tunnel](#connect-chatgpt-dot) once. Run as your regular Docker user:

   ```sh
   ./dot-sandbox connect --task ./my-task
   ```

   Pass the prepared directory, not the original repository. Wait for `Tunnel ready and OpenAI polling succeeded` and keep the terminal open.
2. Select your plugin with `@` in Dot. Confirm the [test read](#test-your-dot-connection), then choose a prompt below.

</details>

### Check what changed

<details>
<summary>Show instructions</summary>

Ask Dot to read `TASK.md`, reproduce the bug, fix only the selected source and run the unchanged tests. Stop the tunnel with Ctrl+C and stop all writers before running `sudo sh ./dot-sandbox export ./my-task`. Review `changes.patch`, `tests.log` and `result.json` before applying anything. [Prompts and export](docs/walkthroughs072.md#prompts-to-copy).

</details>

## Connect ChatGPT Dot

![Connect a prepared copy through a tunnel and ask Dot to fix the chat's memory.](docs/media/connect-dot.gif)

*Connect a prepared copy through a tunnel and ask Dot to fix the chat's memory.* [Animated walkthrough · 45s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/connect-dot.mp4)

This step is for Sandbox tools, not for the standalone Provider. The tunnel lets ChatGPT reach the sandbox tools without you opening a public port. MCP is the protocol ChatGPT uses to call those tools. **Keep the terminal and ChatGPT open side by side.**

### Prepare the OpenAI tunnel

<details>
<summary>Show instructions</summary>

In your browser, open [Tunnels](https://platform.openai.com/settings/organization/tunnels) for your workspace. Select or create a tunnel. Use a restricted runtime key with Tunnels Read + Use. Never paste it into chat.

</details>

### Install OpenAI’s tunnel client

<details>
<summary>Show instructions</summary>

[Download and verify the full Linux client](docs/walkthroughs072.md#install-openais-tunnel-client). Return to the source directory. Use `./dot-sandbox connect --task ./my-task` for your project or `./dot-sandbox connect` for the built-in task. Enter the ID and key only at the terminal prompt.

</details>

### Test your Dot connection

<details>
<summary>Show instructions</summary>

Open [ChatGPT Plugins](https://chatgpt.com/plugins), choose **Add → Add custom MCP server → Tunnel**, then select your tunnel. In Dot, type `@`, choose the plugin and ask it to read the random file path printed in the terminal. Look for `Confirmed MCP read through the tunnel`. [Connection walkthrough](docs/walkthroughs072.md#test-your-dot-connection).

<a name="autopilot-offline-candidate"></a>

</details>

## Autopilot

![Queue three requests, start the runner and review the patch before applying it.](docs/media/autopilot-queue.gif)

*Queue three requests, start the runner and review the patch before applying it.* [Animated walkthrough · 35s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/autopilot-queue.mp4)

**Saving tasks and checking the local queue make no model calls.** If you send a task to Dot, normal account limits can apply.

**Dot Provider carries a conversation. Autopilot manages a queue.** You can try the queue without setting up the provider.

For code changes, [configure a project](docs/start.md#queue-a-project) with an image, exact source paths, an executor and required checks. Run offline jobs in order, or explicitly share one task with a paired Dot. Review the patch and the independent replay before applying anything. No automatic merge or deployment.

### Autopilot v2 — experimental

On a separately configured host, the example can assign text tasks to available Dot sessions, look up a confirmed result after interruption and request up to two corrections for a wrong answer when you supplied an exact reference. It does not automatically judge arbitrary code changes, merge patches or deploy your app. [See the source and offline tests](experimental/workspace/README.md).

### Set up Autopilot

### Configured projects

For a fix across several files with a time-limited grant, tests and checkpoints, use a [Trusted task](docs/autopilot/trusted.md) (Preview, off by default).

Use [the runnable offline example](docs/autopilot/project061.md) to queue a Git project, run a regression and export a verified patch. A plain `start` only saves the goal. The [queue reference](docs/autopilot/README.md), [public Bridge](docs/public-bridge/README.md) and [Hermes tools](docs/hermes-tools/README.md) describe separate interfaces, not prerequisites for the offline executor.

### Experimental single-file repair

Version 0.14.0 includes a separate [Docker repair command](provider061/README.md#optional-docker-check-experimental). It sends the task description and one explicitly selected source file to Dot. It checks a failing baseline and tests each proposed change on a fresh Docker copy. It can ask for up to two corrections after a confirmed assertion failure. It stops on unclear results. Only simple Python arithmetic functions with unittest evidence are supported; this is not a general code reviewer. Inspect the patch yourself. It never merges or deploys it.

### Try a local task

[Save a task and check its status](docs/walkthroughs072.md#try-a-local-task). `CREATED` means saved locally, not dispatched. [Install or remove the launcher](docs/autopilot/install.md).

## Run six subagents in parallel

![Split a review across six helpers and compare their findings against the code.](docs/media/six-agents.gif)

*Split a review across six helpers and compare their findings against the code.* [Animated walkthrough · 40s · 1080p MP4](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/six-agents.mp4)

**Try it on one bug first.** Each subagent looks at the same code from a different angle. You get six reports instead of six competing edits. This is a manual ChatGPT Dot workflow, not a feature that the local Autopilot queue starts for you.

[Copy the six-agent prompt and verify the reports](docs/walkthroughs072.md#run-six-subagents-in-parallel).

In a separate experiment, four Dot sessions produced 24 start files. That confirms starts, not simultaneous execution, completion or zero usage.

## Real-world examples

| Goal | What to check |
| --- | --- |
| [Fix a real bug](docs/dot-mcp-usage.md) | Compare the original and final test results |
| [Test your coding client](docs/walkthroughs072.md#short-owner-smoke) | Verify a unique reply in the client and the Dot chat |
| [Queue an offline regression](docs/autopilot/project061.md) | Inspect the exported patch and test evidence |
| [Fix a bug across several files](docs/autopilot/trusted.md) | Preview the scope first, then review the exported patch |
| [Reuse an existing Linux chat](provider061/README.md#reuse-an-existing-dot-conversation-linux) | Confirm the intended chat before sending anything |

## Security and updates

**What can Dot see?** With Provider, client instructions, history and tool output can reach Dot. With Sandbox, review the selected files before sharing. Leave out credentials, private data and unrelated code. Check the patch and test logs before applying changes.

Use [the signed release](https://github.com/persik-77/dot-sandbox/releases/tag/v0.14.0) for independent verification. Review [which files to share](docs/security071.md), [updates and rollback](docs/compatibility.md) and [older 0.7.0 instructions](https://github.com/persik-77/dot-sandbox/blob/v0.7.0/README.md).

### Verify the source archive

### Signing key change for 0.8.0

The release key changed in 0.8.0. **Stop before updating** if you cannot authenticate the new fingerprint independently. This is a manual trust change, not a transition signed by the old key. Keep your previous key and installation for rollback. The SHA-256 of the exact new `public.pem` file is:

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

<details>
<summary>Show instructions</summary>

In a new directory, place `dot-sandbox-v0.14.0-source.tar.gz`, `SHA256SUMS` and the detached signature `SHA256SUMS.sig` from the same release. Set `TRUSTED_KEY` to the absolute path of the publisher's public PEM key verified through an independent channel. If any file or the trusted key is missing, stop. Do not extract an unverified archive. The build uses the local image name `dot-sandbox:local` by default. If another project uses that name, choose a separate machine or set `DOT_SANDBOX_IMAGE` to a new name before building.

```sh
set -eu
openssl dgst -sha256 -verify "${TRUSTED_KEY:?}" -signature SHA256SUMS.sig SHA256SUMS
grep -E '^[0-9a-f]{64}  dot-sandbox-v0\.14\.0-source\.tar\.gz$' SHA256SUMS | sha256sum --strict -c -
test ! -e dot-sandbox-v0.14.0 && test ! -L dot-sandbox-v0.14.0 || exit 1
tar -xzf dot-sandbox-v0.14.0-source.tar.gz
cd dot-sandbox-v0.14.0
sh ./dot-sandbox --version
```

Expect `Verified OK`, an `OK` checksum and `Dot Sandbox 0.14.0`. Keep this terminal in the `dot-sandbox-v0.14.0` folder for the remaining commands. Keep 0.6.0 workspaces intact. For a side-by-side installation, use separate private state directories. In particular, never point Provider's `DOT_HOME` at the managed Core directory or at an earlier session.

</details>

## FAQ

**Do I need all three components?** No. Start with Provider to use Dot in an editor. Start with Sandbox to test code in a copy.

**Did Dot subagents use your Codex/Work limits?** We saw no decrease in the displayed balances when using Dot outside Codex and Work. This is our experience, not a guarantee of unlimited access. [See the details](#does-it-consume-usage-limits).

**Does Autopilot deploy my code?** No. Saving a task is not sending it, and passing tests is not deployment.

**Do I need Codex or a paid model API key?** Not for the local demo. The ChatGPT tunnel needs a restricted key. The standalone Provider uses your signed-in Dot session.

**Will it edit my original files?** Sandbox uses a copy. Your own coding agent may still have separate permissions. [More questions](docs/walkthroughs072.md#faq).

## Troubleshooting

- **Command not found:** [check the source directory and interpreter](docs/troubleshooting.md#check-your-folder).
- **No Dot tab:** sign in to the dedicated browser. Keep one empty Dot chat open.
- **No tunnel option:** [check workspace permissions](docs/troubleshooting.md#tunnels-access-required). Provider alone does not need it.
- **OpenCode stopped without text:** check the original chat before doing anything else. [Output and recovery rules](#connect-opencode).

## Advanced features

- [Advanced guide](docs/advanced.md): separate tests, save progress, recover a session and build offline environments.
- [First project](docs/quickstart.md) · [Command reference](docs/reference.md) · [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Compatibility and updates](docs/compatibility.md)

[Example projects](docs/walkthroughs072.md#example-projects) · [Client details](provider061/README.md)

## Roadmap and contributing

[Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md)

[Build status](https://github.com/persik-77/dot-sandbox/actions/workflows/ci.yml)