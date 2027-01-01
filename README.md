# Dot Sandbox

**Use ChatGPT Dot in Hermes, OpenCode or Cline.** No Codex login or separate model API key is needed for this connection.

Want Dot to fix a bug instead? Give it a copy of selected files, see the test results and decide which changes to keep. Your original stays untouched in Sandbox mode.

[Get started](#choose-a-task) · [Install with AI](#install-with-ai) · [Download 0.14.5](https://github.com/persik-77/dot-sandbox/releases/download/v0.14.5/dot-sandbox-v0.14.5-source.tar.gz)

In our Dot tests we saw no drop in the displayed Codex/Work balances. [What we measured](#does-it-consume-usage-limits)

## See Dot in Hermes

![A question travels from Hermes through the local Provider to ChatGPT Dot, then the answer returns to Hermes](docs/media/hermes-provider.gif)

[Watch video (20s)](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/hermes-provider.mp4)

> Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI. Provider automates your signed-in browser. That may conflict with OpenAI’s terms and could restrict your account. Sign in yourself and complete any browser checks manually.

## Choose a task

| I want to… | Start here |
| --- | --- |
| Use Dot in my coding app | [Provider](#set-up-dot-provider) |
| Find problems without editing files | [Sandbox Review](#use-your-own-project) |
| Fix a bug on a copy | [Sandbox Fix](#use-your-own-project) |
| Change several files together | [Sandbox Build](#use-your-own-project) |
| Save work for later | [Autopilot](#autopilot) |
| Share requests across several Dots | [Multi-Dot preview](docs/scaling-and-context.md) |
| Try an example without an account | [Browser demo](#try-a-local-demo) |

## Does it consume usage limits?

We saw no decrease in displayed Codex or Work balances when using Dot assistants outside those tools. In a separate test, Dot fixed a bug directly, without starting Codex or another assistant:

| Displayed balance | Before | After |
| --- | ---: | ---: |
| 5-hour | 100% | 100% |
| Weekly | 73% | 73% |

These are observations, not a promise of unlimited access. ChatGPT limits can still apply. [Read the test notes](docs/dot-mcp-usage.md)

<a name="requirements"></a>

## Before you start

1. Sign in to [ChatGPT](https://chatgpt.com/) and look for **Dot**. Open a new Dot chat. If you can't find it, check your account access before installing. The demo below works without Dot.
2. For code changes through ChatGPT’s Sandbox tools, also check [Tunnels access](https://platform.openai.com/settings/organization/tunnels). Skip this for Provider alone.
3. Check your computer. You need Python 3.11 or newer for installation.

| System | Support |
| --- | --- |
| **Linux** | Main platform. Managed Provider on Intel/AMD 64-bit with Chrome; Sandbox also supports ARM64. |
| **Windows** | [Preview](windows/README.md). Full Windows 11 support is not certified. |
| **macOS** | [Apple Silicon preview](docs/macos.md). File support is limited without Linux. |

<details>
<summary>Which extra programs do I need?</summary>

Provider alone needs neither Docker nor a Linux virtual machine. For Sandbox and other Linux tools, use Docker on Linux, WSL2 on Windows or Lima on Mac. [Windows and Mac guide](docs/vm-hosts.md)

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

</details>

<a name="install-with-chatgpt-or-claude"></a>

## Install with AI

Copy this into ChatGPT, Claude or Hermes. Without terminal access, an assistant can guide you but cannot run the installer.

```text
Help me install https://github.com/persik-77/dot-sandbox
I'm a beginner. Read README.md and AGENTS.md first.
Ask what I want to do and check my operating system.
Use the latest verified stable full package. Install only what I need.
Guide me step by step or use my terminal if available.
Ask before making changes or sharing files. Preserve my profiles.
Let me sign in locally. Never ask for secrets in chat.
Test a real example and show me how to use it, stop it and undo changes.
```

[Prompts for updates, servers and troubleshooting](GUIDE.md#pick-a-specific-goal)

<a name="quick-start--v040"></a>
<a name="local-setup"></a>
<a name="check-out-the-source-and-build-the-matching-image"></a>

## Quick install

1. Download the [full package](https://github.com/persik-77/dot-sandbox/releases/download/v0.14.5/dot-sandbox-v0.14.5-source.tar.gz), not a Core updater ZIP or a single installer file.
2. [Verify and extract the archive](GUIDE.md#verify-the-source-archive). Keep the extracted folder.
3. Open that folder and start the installer for your system:

| System | How to start |
| --- | --- |
| Windows | Double-click **Install.cmd** |
| Mac with Apple Silicon | Open **Install.command** |
| Linux | Run `sh Install.command` in a terminal |

Choose only the option you need. Review package prompts. Windows may require administrator approval and a restart.

<details>
<summary>Download with Git on Linux instead</summary>

**Linux terminal, as your regular user.** Run this in a fresh directory, not in ChatGPT. On a VPS, use SSH. This downloads the complete 0.14.5 source; it does not install dependencies or start services.

```sh
git clone --branch v0.14.5 --depth 1 https://github.com/persik-77/dot-sandbox.git
cd dot-sandbox
./dot-sandbox --version
```

Expect `Dot Sandbox 0.14.5`. Run `sh Install.command` from this folder to start setup.

</details>

![Check the Linux setup, then spot why one running task shows up as two.](docs/media/quick-install.gif)

[Watch video (25s)](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/quick-install.mp4)

## Supported AI agents

[Hermes](GUIDE.md#connect-hermes-and-send-a-first-request) · [OpenCode](GUIDE.md#connect-opencode) · [Cline IDE](GUIDE.md#connect-cline-ide) · [OpenClaw and Continue](docs/supported-apps.md)

OpenCode 1.15.12 can time out even when Dot has replied. Check the original chat before retrying. Cline support is for the editor extension, not its command-line app.

## Set up Dot Provider

Provider sends messages from your app to Dot and brings replies back. Browser support is experimental. **Provider does not limit what your app can edit.** Start in a test folder.

On supported Linux systems, run `./dot-sandbox provider up` from the project folder. Sign in to Chrome, open one empty Dot chat with the English welcome screen and keep Chrome running. Select your app when prompted.

Ask your app to reply with a unique phrase. Check that the same reply appears in Dot. Keep the local connection key private.

<a name="connect-hermes-and-send-a-first-request"></a>
<a name="connect-opencode"></a>
<a name="connect-cline-ide"></a>

[Connect Hermes](GUIDE.md#connect-hermes-and-send-a-first-request) · [Connect OpenCode](GUIDE.md#connect-opencode) · [Connect Cline](GUIDE.md#connect-cline-ide)

<a name="vps-login-from-a-pc-or-phone"></a>
<a name="provider-models"></a>

[Sign in from your phone](GUIDE.md#vps-login-from-a-pc-or-phone) · [Choose a thinking level](GUIDE.md#provider-models) · [Stop or remove Provider](GUIDE.md#stop-or-remove)

## Use your own project

Choose **Review** to read files, **Fix** to correct a bug or **Build** to add features. Select only the files Dot needs. Sandbox works on a temporary copy. Check the proposed changes and test log before applying anything.

![Dot edits a copy of names.py, runs the tests and returns a patch and test log](docs/media/sandbox-workflow.gif)

[Watch video (12s)](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/sandbox-workflow.mp4)

<a name="use-a-plain-folder-without-github-or-a-source-repository"></a>
<a name="prepare-a-task-from-your-own-repo"></a>

[Start with a folder](GUIDE.md#use-a-plain-folder-without-github-or-a-source-repository) · [Select files from Git](GUIDE.md#prepare-a-task-from-your-own-repo)

<a name="connect-chatgpt-dot"></a>
<a name="prepare-the-openai-tunnel"></a>
<a name="connect-dot-and-run-the-task"></a>
<a name="check-what-changed"></a>

[Connect ChatGPT to the copy](GUIDE.md#connect-chatgpt-dot) · [Run the task](GUIDE.md#connect-dot-and-run-the-task) · [Review changes](GUIDE.md#check-what-changed)

### Try a local demo

Open `examples/ai-playground/practice/index.html` from the extracted folder in your browser. Tell the simulated chat your name, then ask it to remember it. [Fix the memory bug](examples/ai-playground/PLAYGROUND.md). No account or installation needed.

### Vision and documents

With the browser connection, select Astra for images. Try asking “Which row in this spreadsheet matches the screenshot?” Extracted document text can reach Dot. [Supported files and limits](docs/provider.md)

![Match a screenshot to CSV rows and find the request counted twice.](docs/media/vision-csv.gif)

[Watch video (30s)](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/vision-csv.mp4)

### Ask six assistants to review a bug

Give each assistant a different question about the same code. Compare their findings before making changes. This is a manual Dot workflow, not an automatic queue feature.

![Split a review across six helpers and compare their findings against the code.](docs/media/six-agents.gif)

[Watch video (40s)](https://raw.githubusercontent.com/persik-77/dot-sandbox/main/docs/media/six-agents.mp4)

[Copy the six-assistant prompt](docs/tutorials.md#run-six-subagents-in-parallel)

<a name="try-a-local-task"></a>
<a name="set-up-autopilot"></a>

## Autopilot

Save tasks now and run them later. Saving or viewing the local queue makes no model calls. A saved task hasn't started yet. Sending it to Dot can use account limits. Autopilot does not merge or deploy your changes.

[Queue your first task](GUIDE.md#autopilot) · [Run several steps together](docs/autopilot/trusted.md)

## What's new in 0.14.5

- [Hermes follow-ups and file reads](docs/latency.md): reuse the same helper on matching translations, preload read/search definitions and measure time spent waiting for output.

- [Performance & Smart Routing](docs/provider.md#hermes-speed-mode): keep an interactive Hermes session open, reuse read/search definitions on exact follow-ups and avoid busy providers for new pool bindings.

- [Hermes routing and recovery](docs/provider.md#hermes-speed-mode): verify the browser before sending, reuse exact continuations and get a clear response when a previous turn is still draining. See [release notes](CHANGELOG.md) for limitations.

- [Speed up Hermes greetings](docs/provider.md#hermes-speed-mode) and load tool definitions only when requested.
- Source folders and installers now use stable names across releases.

- **Start a large Hermes chat.** [Optional text uploads](docs/provider.md#large-first-turns-in-hermes) can carry instructions and tool definitions that do not fit in the chat box. Read the privacy note before enabling this mode.

### Also available

- **Search long conversations.** In a test with 1,000,000 tokens of generated history, Dot found all three requested values. Local search selected excerpts, not the entire history. This does not enlarge the model's own context window. Enabling this feature saves text locally.
- **Use multiple Dots together (preview).** Distribute requests across sessions. We tested routing with two test servers, not two live Dots at once. One Provider remains the default.
- **Monitor activity.** Check requests, queue status and performance in a local dashboard.

[Set up these features](docs/scaling-and-context.md) · [Release notes](https://github.com/persik-77/dot-sandbox/releases/tag/v0.14.5)

## FAQ

**Do I need to code?** An assistant can guide setup. Ask someone familiar with the code to review changes you don't understand.

**Do I need a server or a powerful computer?** No dedicated server is required on a supported computer. ChatGPT generates replies remotely. Local tests and virtual machines use your computer's resources.

**Can I use a phone?** You can sign in to a supported remote server from your phone. The software runs on the server.

**Will it edit my files?** Sandbox uses a copy. A connected app can still edit files with its own permissions.

**Do I need a paid API key?** Not for Provider. ChatGPT Sandbox tools need a separate restricted tunnel key. Never paste it into chat.

**Do I need GitHub?** No. You can choose files from a local folder.

**Can I send screenshots and PDFs?** Yes, through the supported browser connection. Scanned pages need text recognition and a confirmed image upload.

**Could my account be restricted?** Yes. Browser automation may conflict with OpenAI's terms.

**How do I check for Dot?** [Check access before installing](#before-you-start). The offline demo works without it.

<a name="verify-the-source-archive"></a>
<a name="signing-key-change-for-080"></a>

## Privacy and security

Review selected files for secrets. Your app may send instructions, history and tool results to Dot. Keep passwords and private keys out of messages. If a connection drops, check the original chat before resending.

[Verify downloads and signing keys](GUIDE.md#verify-the-source-archive) · [Choose files safely](docs/security.md) · [Update or restore](docs/compatibility.md)

<a name="troubleshooting"></a>

## Documentation

[Quick start](docs/quickstart.md) · [Autopilot guide](docs/autopilot/README.md) · [Queue setup](docs/autopilot/install.md) · [Public bridge](docs/public-bridge/README.md) · [Hermes tools](docs/hermes-tools/README.md)

[Fix setup problems](docs/troubleshooting.md) · [Detailed guide](GUIDE.md) · [Commands](docs/reference.md) · [Advanced features](docs/advanced.md)

[Release history](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Agent instructions](AGENTS.md)
