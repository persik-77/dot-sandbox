# Windows Preview — Dot Sandbox 0.12.0

Use the Windows Provider preview from the [full 0.12.0 source](https://github.com/persik-77/dot-sandbox/releases/tag/v0.12.0), not the Linux Core updater ZIP. The preview covers Provider setup and profile handling. Windows Server 2022 testing does not certify Windows 11 Home or Pro. Native MCP workers and MP4 decoding require Linux, or a [WSL2 VM](../docs/vm-hosts.md).

## Install

Extract the full source into a private folder you own. Replace `<source>` below with its path. If access checks fail, use a fresh private folder rather than changing permissions on an existing profile.

From a folder outside the extracted source, in PowerShell 5.1 or 7:

```powershell
powershell -NoProfile -File <source>\windows\Install-DotSandbox.ps1 -PreflightOnly
powershell -NoProfile -File <source>\windows\Install-DotSandbox.ps1
```

The installer asks for consent, a client or Skip, and Chrome for Testing when Google Chrome is absent. It creates a private virtual environment under the state folder and writes `<state>\dot-sandbox.cmd`. Default state is `%LOCALAPPDATA%\DotSandbox`. Override with `DOT_WIN_ROOT`.

```powershell
$state = if ($env:DOT_WIN_ROOT) { $env:DOT_WIN_ROOT } else { Join-Path $env:LOCALAPPDATA 'DotSandbox' }
& "$state\dot-sandbox.cmd" --version
& "$state\dot-sandbox.cmd" doctor
& "$state\dot-sandbox.cmd" provider status
& "$state\dot-sandbox.cmd" provider stop
```

`-Yes` records local consent and uses the default client choice Skip. The installer does not enable WSL, reboot, register a scheduled task, or complete a ChatGPT login. If the dedicated browser is not signed in, setup stops and reports that sign-in was not completed.

A first reply needs your own signed-in Dot at `https://chatgpt.com/dots/...`. Local test pages are rejected by the normal launcher.

## What runs natively

- Preflight, setup, doctor, repeat setup
- Native Provider on `127.0.0.1` with real browser transport and the Windows port’s model presets
- Production origin remains `https://chatgpt.com/dots/`; only the separate test runner uses a local page.
- Disposable Hermes, OpenCode, OpenClaw, Continue and Cline configs
- Autostart XML generation and undo; registration stays opt-in and is not performed by setup
- Offline signed update/rollback fixtures
- Existing-chat persistence without WinError 32
- Dedicated Chrome launch when Chrome or Chrome for Testing is available
- Provider start/status/stop/restart on loopback
- Local document extraction and fixture screenshot/Vision
- MCP/tunnel prerequisite probe without starting a tunnel

## What stays on WSL2

To create a dedicated WSL2 VM and run these features in it, follow [VM setup](../docs/vm-hosts.md).

Docker sandbox execution, MCP tunnel-client, and Autopilot `run` require a usable WSL2 Linux environment. Approved files are staged as bytes and planned for an ext4 task directory. The executor must not bind `/mnt/c`. Host execution is refused.

If `wsl.exe` is the inbox stub, setup records that blocker and continues native tests.

## Watcher

Watcher remains HOLD on Windows. It needs Linux x86-64, flock, memfd seals, seccomp, a dedicated X11 display, AT-SPI/D-Bus and a systemd user manager.

## Autostart opt-in

```powershell
.\dot-sandbox.cmd autostart on
# Review %LOCALAPPDATA%\DotSandbox\dot-sandbox-provider.xml
# Register only yourself, later:
# schtasks /Create /TN DotSandboxProvider /XML <xml>
.\dot-sandbox.cmd autostart off
```

## Uninstall

```powershell
.\dot-sandbox.cmd uninstall
```

Private state is retained.
