# Install Dot Sandbox on macOS

For Apple Silicon Macs, use the [full source archive](https://github.com/persik-77/dot-sandbox/releases/tag/v0.14.3). MP4 decoding needs the [Linux VM](vm-hosts.md). If a hard memory limit is unavailable, the document worker accepts CSV, TSV, TXT and Markdown up to 64 KiB. Isolated Native MCP workers, Sandbox and Autopilot also run in that VM.

## Clean setup

From the checkout directory:

```sh
sh ./install-macos.sh
./dot-sandbox --version
./dot-sandbox provider doctor
```

`install-macos.sh` creates a project-local virtual environment and installs the pinned Provider requirements plus PyYAML. It selects Python 3.11 through 3.14, because those pinned packages publish matching wheels. A newer default `python3` is skipped when it cannot install those wheels. The script does not use sudo, does not install Docker, and does not register a LaunchAgent.

## Provider

Use a canonical private `DOT_HOME`. `/tmp` is accepted and resolved to `/private/tmp`. A symlink home is rejected.

```sh
export DOT_HOME="$HOME/Library/Application Support/Dot Provider"
export DOT_PORT=18861
./dot-sandbox provider doctor
./dot-sandbox provider up
```

`provider up` needs an interactive terminal, the installed Google Chrome app, and your own Dot sign-in. This guide does not sign in for you.

Chrome uses the login Keychain. macOS may ask you to create or unlock it in the graphical session. Cancellation stops launch. Provider never stores its password. Do not sign in to a test profile.

Installing FFmpeg alone does not enable MP4 in this preview. The worker refuses decoding without an enforceable memory ceiling.

`provider stop` ends only the foreground serve that holds this home's record lock, after the process identity matches. It does not select Chrome by name.

## Autostart

Autostart is opt-in and writes a per-user LaunchAgent only after the owner confirms it:

```sh
./dot-sandbox provider autostart on
./dot-sandbox provider autostart off
```

The generated plist sets `RunAtLoad` to false. Loading it with `launchctl` is a separate user action. Undo is `provider autostart off`, which removes that plist.

## Docker and tunnels

Docker Desktop is not installed by this port. If Docker is absent, sandbox checks stay blocked. A remote `DOCKER_HOST` is rejected. The tunnel client is detected only if `tunnel-client` is already on `PATH`. No external tunnel is started.
