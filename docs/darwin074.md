# Darwin install guide

This checkout is a Darwin arm64 candidate on top of public Dot Sandbox 0.7.2. It does not change the release version.

## Clean setup

From the checkout directory:

```sh
sh ./install074.sh
./dot-sandbox --version
./dot-sandbox provider doctor
```

`install074.sh` creates a project-local virtual environment and installs the pinned Provider requirements plus PyYAML. It selects Python 3.11 through 3.14, because those pinned packages publish matching wheels. A newer default `python3` is skipped when it cannot install those wheels. The script does not use sudo, does not install Docker, and does not register a LaunchAgent.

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

MP4 requires Homebrew ffmpeg and ffprobe. The Darwin worker uses unlinked temporary files and /dev/fd, not Linux memfd. This macOS rejects a 512 MiB address-space limit, and no other hard memory ceiling of at least 512 MiB was enforceable here. Decoding stays refused and reports that the Darwin 512 MiB memory ceiling is unavailable. CPU, file-size, protocol and codec limits are unchanged. `provider stop` ends only the foreground serve that holds this home's record lock, after the process identity matches. It does not select Chrome by name.

## Autostart

Autostart is opt-in and writes a per-user LaunchAgent only after the owner confirms it:

```sh
./dot-sandbox provider autostart on
./dot-sandbox provider autostart off
```

The generated plist sets `RunAtLoad` to false. Loading it with `launchctl` is a separate user action. Undo is `provider autostart off`, which removes that plist.

## Docker and tunnels

Docker Desktop is not installed by this port. If Docker is absent, sandbox checks stay blocked. A remote `DOCKER_HOST` is rejected. The tunnel client is detected only if `tunnel-client` is already on `PATH`. No external tunnel is started.
