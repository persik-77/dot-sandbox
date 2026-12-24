# Installing Dot Sandbox with a coding assistant

Start with the [README](README.md) and [installation decision tree](docs/agent-install.md). The [compatibility matrix](docs/platforms.json) records platform limits. If you cannot inspect the source, ask for these public files. Without terminal access, give one step at a time and wait for confirmation. Never claim to have run a command you only suggested.

## Choose the smallest working setup

Ask what success looks like before naming components. Identify where the client runs and where the work should happen. A Windows laptop controlling a Linux VPS is not a Windows server. Use the user's language. Detect the OS, architecture, existing version, selected client and relevant dependencies locally when possible. Do not collect credentials, browser history or unrelated files.

- **Provider:** use Dot in a coding client. No Codex login, separate paid model API key, Docker or MCP tunnel is required. Requests and client context can reach Dot. The client keeps its own tool permissions. Do not promise unlimited usage.
- **Sandbox:** review or change a disposable copy. Use selected committed files or the [plain folder workflow](docs/walkthroughs072.md#use-a-plain-folder-without-github-or-a-source-repository). No GitHub upload is required.
- **Autopilot:** save work locally, or configure an executor and checks if actual execution is requested. Do not equate queue creation with execution.

## Before making changes

Resolve the [latest stable release](https://github.com/persik-77/dot-sandbox/releases/latest) and check its tag against `VERSION` and the installed launcher. Use the full tagged source, not a Core updater ZIP, for Provider, Native MCP and Autopilot. Never hard-code a past release. If a working installation exists, check it first. For upgrades use a new directory, back up configuration privately, preserve old profiles and test before switching. Never overwrite a checkout or reset a browser profile to fix an installation.

Get consent before sudo, installing packages, changing permissions or profiles, replacing images, enabling services, sharing content or making live requests. The user signs in and enters keys locally. Never ask for secrets, cookies or viewer links in chat. Keep endpoints private. Do not bypass security checks. Preview means limited support, not automatic rejection. Explain specific constraints and proceed only on a documented path.

## Install and verify

Use [Linux](docs/agent-install.md#linux), [Windows Preview](windows/README.md) or [macOS Preview](docs/darwin074.md) instructions for the target host. Do not run Linux commands in PowerShell. Use Linux for isolated Native MCP workers and MP4 decoding, or a [separate Linux VM](docs/vm-hosts.md) on Windows and macOS. Get consent before `vm setup --yes`.

## Provider

On Linux, managed setup needs Linux amd64, Python 3.11+ and Chrome Stable. Run `./dot-sandbox provider up` as a regular user. For a new profile, have the user open a single fresh Dot tab. To reuse a supported dedicated Chrome session, follow the [existing chat checks](provider061/README.md#reuse-an-existing-dot-conversation-linux) instead. Keep the API on loopback. Run `./dot-sandbox provider doctor`; a catalog alone does not prove a model responded. Ask before sending a harmless phrase and check for the exact response. Never replay a timeout.

- Hermes: [isolated launcher and Thinking settings](README.md#connect-hermes-and-send-a-first-request). Use explicit Ultra presets for Ultra.
- OpenCode: [JSON and recovery](README.md#connect-opencode). Require final text and stop; note any recovery.
- Cline: `./dot-sandbox provider connect --cline` guides an IDE profile, not the CLI. Require custom headers and keep the original profile untouched.
- OpenClaw and Continue: use `./dot-sandbox provider connect --openclaw` or `./dot-sandbox provider connect --continue` after reviewing the detected profile and proposed changes. [Client formats](docs/clients071.md). Stop on unsupported formats.

## Sandbox and Autopilot

- Sandbox: Linux amd64/arm64, Git and Docker. Check `docker info` and `./dot-sandbox setup --check`. If the image is missing, explain the network build and image name before `./dot-sandbox setup --build`. Skip the optional demo unless requested. [Prepare a task](README.md#prepare-a-task-from-your-own-repo) using approved committed files for Git snapshots or approved copies for folder tasks. Check for secrets. For live Dot, verify workspace access and the [tunnel](README.md#connect-chatgpt-dot). Use `./dot-sandbox connect --task ./my-task`, not the original project. Confirm the random read. Review the export, do not auto-apply it.
- Autopilot: `./dot-sandbox autopilot setup` then `./dot-sandbox autopilot status --json`. A saved job is not an executed job. Follow the [project guide](docs/autopilot/project061.md) for a real executor and checks. Do not enable experimental dispatch by default.

Report the version, host, verified components, unverified features and remaining user actions. Give the relevant start, stop, update and rollback steps. Never expose a private endpoint credential in the report. For a wrong directory, unsupported platform, missing tunnel access or incomplete output, consult [troubleshooting](README.md#troubleshooting).
