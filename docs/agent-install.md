# Choose an installation path

Read [AGENTS.md](../AGENTS.md) for permissions and verification rules. Ask “What would you like to do first?” If the user wants everything, verify each component separately. A failure in a tunnel must not block a standalone Provider.

1. **Chat through an editor** → [Provider](provider.md). Ask which client should send the first message.
2. **Review or fix files** → [Sandbox](../README.md#use-your-own-project). Ask for the folder and allowed files, not a public upload.
3. **Run work later** → [Autopilot](../README.md#autopilot). Ask whether they want a saved queue or actual execution.
4. **Existing installation** → [check before changing it](#upgrade-and-recovery).

| Host | Provider | Native MCP worker | MP4 decoding |
| --- | --- | --- | --- |
| Linux | Managed | Yes | Yes |
| Windows | Preview | No | No |
| macOS | Preview | No | No |

On Windows and macOS, MCP workers, MP4, Sandbox and Autopilot can run in a [separate Linux VM](vm-hosts.md) (Preview). Ask before creating it.

These are platform capabilities, not a promise that every client or codec works. [Machine-readable matrix](platforms.json).

## Check the target

Identify the computer that will run each component. On Linux and Mac check `uname -sm`, `python3 --version` and `git --version` if cloning. On Windows use PowerShell, `$PSVersionTable.PSVersion`, `[System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture` and `Get-Command` for the requested programs. Check only relevant executables, IDE extensions and known profile locations with consent. Do not dump environment variables or configuration files.

Resolve the [latest stable tag](https://github.com/persik-77/dot-sandbox/releases/latest) using GitHub or `gh release view -R persik-77/dot-sandbox --json tagName --jq .tagName`. Compare the target tag with `v` plus the source `VERSION`. Do not guess if the tag cannot be checked. Use the full source from the release in a new directory. If the README on main and the release disagree, match commands to the release. A Core update alone does not upgrade the full installation.

## Linux

Use the [Linux quick install](../README.md#quick-install) on the target machine as a regular user. Check `./dot-sandbox --version`. Managed Provider requires amd64, Python 3.11+ and Chrome Stable. Sandbox supports amd64 and arm64 with Docker. Check `docker info` only when needed. Never enable privileged containers to work around an error.

**On a VPS**, check available memory, disk, running services and port conflicts before setup. Use the [private viewer or SSH instructions](../README.md#vps-login-from-a-pc-or-phone). Keep the API on loopback. Let the owner handle login and close the viewer. Do not publish a login URL or credentials.

## Windows and Mac

- **Windows:** use [PowerShell preflight](../windows/README.md#install) first. Use a fresh private directory and the actual launcher path printed by the installer. For Linux-only features, see [VM setup](vm-hosts.md). Do not assume WSL, admin access or Windows 11 certification.
- **Apple Silicon:** follow [macOS setup](darwin074.md#clean-setup). Check the supported Python range and Chrome. Without the [Linux VM](vm-hosts.md), there is no MP4 and only small text documents up to 64 KiB are accepted.
- If a requested worker needs Linux, offer a compatible Linux host for that component. Do not silently switch hosts or install a different product.

## Verify what was requested

**Provider.** On Linux, use `./dot-sandbox provider up` for a new profile. For an existing supported dedicated Linux browser use the [pinned chat procedure](../provider061/README.md#reuse-an-existing-dot-conversation-linux) with `--attach-existing` only after confirming the target and an empty draft. Never erase a draft or restart Chrome without consent. Check `./dot-sandbox provider doctor`, then verify a unique harmless reply through the actual client with permission. Check [client-specific steps](../README.md#supported-ai-agents) for Hermes, OpenCode, Cline IDE, OpenClaw and Continue. Preserve the old profile.

**Routing and files.** Use [Auto](../README.md#provider-models) for eligible standalone requests; explicit Astra and Thinking presets request a route, not proof of execution or billing. Do not silently change a selected model. For [images and documents](../README.md#vision-and-documents), check the browser transport first. Desktop and accessibility transports are text-only. Local extraction does not mean the extracted text stays local. Ask before sending any attachment.

**Sandbox.** Run `./dot-sandbox setup --check`. If an image must be built, describe the download and image replacement first. Choose [committed files](../README.md#prepare-a-task-from-your-own-repo) or a [plain folder](walkthroughs072.md#use-a-plain-folder-without-github-or-a-source-repository). Exclude secrets. For ChatGPT tools verify the [restricted tunnel](../README.md#connect-chatgpt-dot) and random file read. The [Native MCP local relay](private-relay.md) is a separate one-task path, not an automatic replacement for a ChatGPT connector. Inspect the exported patch, unchanged tests and logs before applying changes.

**Autopilot.** Run `./dot-sandbox autopilot setup` and `./dot-sandbox autopilot status --json` on Linux. For execution, [configure the executor](autopilot/project061.md), allowed inputs and checks. With permission, run a small task, confirm a terminal result, replay checks and review output. Distinguish offline execution from sharing a live task. Never treat a saved goal as a completed job. Do not enable automatic deployment.

## Upgrade and recovery

Check installed version, existing services and profiles. If working, do not reinstall by default. Diagnose the first failing component using [troubleshooting](troubleshooting.md). After a timeout, inspect the original request and chat; never resend an ambiguous turn. For upgrades back up configuration privately, retain the previous checkout, test a new copy separately, then switch only with permission. On failure stop the new instance and restore the old launcher and configuration. Do not run both against one profile.

Report host, version, selected components, passed checks, blocked checks, next user action and start/stop/update/rollback instructions. Do not disclose keys, private URLs or session contents.
