# Installing Dot Sandbox with a coding assistant

Use this guide for installation requests. Read [README](README.md) first. If you have only a link and cannot inspect the source, ask for the relevant files. Without terminal access, give one step at a time and wait for confirmation.

1. Ask which path the user wants: Provider, Sandbox + MCP, Autopilot or a combination. Identify the client host. Check `uname -m`, Python 3.11+ and Git for cloning. Run commands in a Linux terminal on that host. Do not require Docker or a tunnel for Provider.
2. Look up [latest stable](https://github.com/persik-77/dot-sandbox/releases/latest). Match the tag to the instructions. For 0.7.3 use `git clone --branch v0.7.3 --depth 1 https://github.com/persik-77/dot-sandbox.git` in a fresh directory, `cd dot-sandbox`, then `./dot-sandbox --version`. Alternatively use the [verified full source](README.md#verify-the-source-archive). Never use a Core updater ZIP for Provider or Autopilot.
3. Get consent before installing packages, using sudo, changing permissions or profiles, replacing images, sending content, or enabling services. The owner signs in and enters keys locally. Never ask for secrets or remote viewer links. Preserve existing projects and profiles.

## Provider

Managed setup needs Linux amd64, Python 3.11+ and Chrome Stable. Run `./dot-sandbox provider up` as a regular user. Have the user open a single fresh Dot tab. Keep the API on loopback. Run `./dot-sandbox provider doctor`; a catalog alone does not prove a model responded. Ask before sending a harmless phrase and check for the exact response. Never replay a timeout.

- Hermes: [isolated launcher and Thinking settings](README.md#connect-hermes-and-send-a-first-request). Use explicit Ultra presets for Ultra.
- OpenCode: [JSON and recovery](README.md#connect-opencode). Require final text and stop; note any recovery.
- Cline: `./dot-sandbox provider connect --cline` guides an IDE profile, not the CLI. Require custom headers and keep the original profile untouched.
- OpenClaw and Continue: use `./dot-sandbox provider connect --openclaw` or `./dot-sandbox provider connect --continue` after reviewing the detected profile and proposed changes. [Client formats](docs/clients071.md). Stop on unsupported formats.

## Sandbox and Autopilot

- Sandbox: Linux amd64/arm64, Git and Docker. Check `docker info` and `./dot-sandbox setup --check`. If the image is missing, explain the network build and image name before `./dot-sandbox setup --build`. Skip the optional demo unless requested. [Prepare a task](README.md#prepare-a-task-from-your-own-repo) using approved committed files only. Check for secrets. For live Dot, verify workspace access and the [tunnel](README.md#connect-chatgpt-dot). Use `./dot-sandbox connect --task ./my-task`, not the original project. Confirm the random read. Review the export, do not auto-apply it.
- Autopilot: `./dot-sandbox autopilot setup` then `./dot-sandbox autopilot status --json`. A saved job is not an executed job. Follow the [project guide](docs/autopilot/project061.md) for a real executor and checks. Do not enable experimental dispatch by default.

Report the version, selected components, checks actually run and any remaining user action. For a wrong directory, unsupported platform, missing tunnel access or incomplete output, consult [troubleshooting](README.md#troubleshooting).
