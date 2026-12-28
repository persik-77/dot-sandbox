"""Windows CLI for the 0.7.4 OS port."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
if sys.platform == "win32":
    from windows.posix_compat import install as _win_install
    _win_install()
    from windows import BASE_COMMIT, BASE_VERSION, PORT_VERSION
    from windows import autopilot, autostart, chrome, clients, documents, mcp, preflight, provider, sandbox, update, vision, watcher
    from windows.win_os import atomic_write, ensure_private_dir
else:
    from . import BASE_COMMIT, BASE_VERSION, PORT_VERSION
    from . import autopilot, autostart, chrome, clients, documents, mcp, preflight, provider, sandbox, update, vision, watcher
    from .win_os import atomic_write, ensure_private_dir

ROOT = Path(__file__).resolve().parent.parent


def win_root(create=False):
    from windows.win_os import private_ok, reject_reparse
    base = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local')))
    root = Path(os.environ.get('DOT_WIN_ROOT') or base / 'DotSandbox')
    if not root.is_absolute() or '..' in root.parts or root.parent == root:
        raise ValueError('Unsafe installation path')
    for component in (*reversed(root.parents), root):reject_reparse(component)
    marker = root / 'dot-install.owner'
    if create:
        root = ensure_private_dir(root)
        if not any(root.iterdir()):
            with marker.open('xb') as f:f.write(b'dot-sandbox-windows')
    if not root.is_dir() or not private_ok(root) or provider.private_file(marker).read_bytes() != b'dot-sandbox-windows':
        raise ValueError('Use the installer with an empty private folder')
    for target in ('venv', 'venv/Scripts', 'venv/Scripts/python.exe', 'dot-sandbox.cmd', 'provider', 'setup-state.json'):
        item = reject_reparse(root / target)
        if item.exists() and not private_ok(item):raise ValueError('Unsafe installation item')
        if item.is_file() and item.stat().st_nlink != 1:raise ValueError('Multiple links')
    return root


def state_file(root):
    return Path(root) / "setup-state.json"


def load_state(root):
    path = state_file(root)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"step": "start", "consent": False}


def save_state(root, data):
    atomic_write(state_file(root), json.dumps(data, indent=2))


def cmd_version():
    version = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    print(f"Dot Sandbox {version} Windows port {PORT_VERSION}")
    print(f"base {BASE_VERSION} {BASE_COMMIT}")
    return 0


def cmd_preflight():
    return preflight.main()


def cmd_setup(argv):
    root = win_root()
    state = load_state(root)
    yes = "--yes" in argv or os.environ.get("DOT_WIN_CONSENT") == "1"
    resume = "--resume" in argv or state.get("step") not in (None, "start", "done")
    if not state.get("consent"):
        if not yes:
            print("Consent required: local Provider, private state, optional WSL later. Re-run with --yes after review.")
            return 2
        state["consent"] = True
        state["step"] = "consented"
        save_state(root, state)
    scratch = ensure_private_dir(root / "scratch")
    resolved = chrome.resolve_chrome(scratch)
    os.environ["DOT_WIN_CHROME"] = resolved["exe"]
    port = int(os.environ.get("DOT_PORT", "18861"))
    home = ensure_private_dir(root / "provider")
    try:
        inst = provider.spawn_background(home, port, Path(__file__).resolve())
    except Exception as exc:
        state.update({
            "step": "login",
            "chrome": resolved,
            "home": str(home),
            "resume": resume,
            "login": "required",
        })
        save_state(root, state)
        print("Sign-in was not completed. No account session was recorded.")
        print(type(exc).__name__ + ": " + str(exc)[:400])
        return 3
    if not (home / "browser-target071").exists():
        state.update({"step": "login", "login": "required", "chrome": resolved, "home": str(home)})
        save_state(root, state)
        print("Sign-in was not completed. No account session was recorded.")
        return 3
    state.update({
        "step": "done",
        "chrome": resolved,
        "port": inst.get("port", port),
        "home": str(home),
        "resume": resume,
        "provider_pid": inst.get("pid"),
        "login": "bound",
    })
    save_state(root, state)
    print(json.dumps({
        "setup": "ok",
        "root": str(root),
        "chrome": resolved["kind"],
        "port": inst.get("port", port),
        "resume": resume,
        "provider_pid": inst.get("pid"),
        "reused": inst.get("reused"),
    }, indent=2))
    return 0


def cmd_doctor():
    root = win_root()
    info = {
        "preflight_windows": True,
        "root": str(root),
        "setup": load_state(root),
        "wsl": sandbox.wsl_contract(),
        "watcher": watcher.status(),
        "provider_home": str(root / "provider"),
    }
    print(json.dumps(info, indent=2, default=str))
    return 0


def _provider_request(path, key, port, inst):
    from http.client import HTTPConnection
    from windows.win_os import require_peer
    if not inst or not 1 <= port <= 65535:
        raise ConnectionError('No Provider instance')
    conn = HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        conn.connect()
        conn.auto_open = False
        require_peer(inst, port, conn.sock.getsockname()[1])
        conn.request('GET', path, headers={'Authorization': 'Bearer ' + key})
        response = conn.getresponse()
        return response.status, response.read(1048576)
    finally:
        conn.close()


def cmd_provider(argv):
    if not argv:
        print("provider setup|up|start|status|doctor|stop|restart|models|test")
        return 2
    root = win_root()
    home = root / "provider"
    port = int(os.environ.get("DOT_PORT", "18861"))
    action = argv[0]
    if action in ("setup", "up", "start"):
        return cmd_setup(["--yes"] if os.environ.get("DOT_WIN_CONSENT") == "1" or action == "start" else argv[1:])
    if action in ("status", "doctor", "models"):
        key_path = home / "key"
        if not key_path.exists():
            print("provider not initialized")
            return 1
        inst = provider.load_instance(home)
        if not inst or "pid" not in inst or "port" not in inst:
            print("provider not running")
            return 1
        live_port = int(inst["port"])
        key = provider.checked_key(home)
        path = "/v1/models" if action == "models" else "/health"
        try:
            provider.validate_instance(home, inst)
            status, body = _provider_request(path, key, live_port, inst)
        except Exception as exc:
            print("provider unreachable:", type(exc).__name__)
            return 1
        sys.stdout.buffer.write(body + b"\n")
        return 0 if status == 200 else 1
    if action == "serve":
        if argv[1:] and argv[1:] != ['--home', str(home.resolve())]:
            raise ValueError('Provider installation mismatch')
        # Foreground server. Browser transport is required for completions.
        state = provider.start(home, port)
        print(json.dumps({"serving": True, "port": state.port, "backend": "provider061.transport.Browser"}))
        try:
            state.thread.join()
        except KeyboardInterrupt:
            provider.stop(state)
        return 0
    if action == "stop":
        print(json.dumps(provider.stop_background(home)))
        return 0
    if action == "restart":
        provider.stop_background(home)
        return cmd_provider(["start"])
    if action == "test":
        return cmd_provider(["doctor"])
    print("unknown provider command")
    return 2


def cmd_clients(argv):
    root = win_root()
    port = int(os.environ.get("DOT_PORT", "18861"))
    written = []
    selected = argv or clients.CLIENTS
    if any(name not in clients.CLIENTS for name in selected):
        raise ValueError('Unknown client')
    for name in selected:
        path = clients.write_disposable(root / "clients" / name, name, port)
        written.append(str(path))
    print(json.dumps({"clients": written, "real_profiles": False}, indent=2))
    return 0


def cmd_sandbox(argv):
    win_root()
    if not argv or argv[0] == "contract":
        print(json.dumps(sandbox.try_wsl_isolation(), indent=2, default=str))
        return 0
    if argv[0] == "import-folder":
        source, dest = argv[1], argv[2]
        files = argv[3:]
        print(json.dumps(sandbox.stage_files(source, files, dest), indent=2))
        return 0
    if argv[0] == "import-git":
        repo, dest = argv[1], argv[2]
        files = argv[3:]
        try:
            print(json.dumps(sandbox.import_git(repo, files, dest), indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)}))
            return 1
    if argv[0] == "run":
        result = sandbox.execute_task(argv[1], argv[2] if len(argv) > 2 else "python -B -m unittest -q")
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 5
    if argv[0] == "export":
        print(json.dumps({"out": str(sandbox.export_patch(argv[1], argv[2], argv[3]))}))
        return 0
    print("sandbox contract|import-folder|import-git|run|export")
    return 2


def cmd_autopilot(argv):
    root = ensure_private_dir(win_root() / "autopilot")
    if not argv or argv[0] == "status":
        print(json.dumps(autopilot.status(root), indent=2))
        return 0
    if argv[0] == "start":
        print(json.dumps(autopilot.start(root, argv[1], argv[2]), indent=2))
        return 0
    if argv[0] == "run":
        result = autopilot.run_task(root, argv[1] if len(argv) > 1 else None)
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 5
    print("autopilot status|start|run")
    return 2


def cmd_autostart(argv):
    root = win_root()
    action = argv[0] if argv else "status"
    xml = root / "dot-sandbox-provider.xml"
    if action == "on":
        path = autostart.write_task(
            root,
            sys.executable,
            f'-I -B "{ROOT / "windows" / "cli.py"}" provider setup',
            str(ROOT),
        )
        print(json.dumps({"xml": str(path), "registered": False, "note": "opt-in register is a separate user command"}, indent=2))
        return 0
    if action == "off":
        print(json.dumps(autostart.undo_files(root)))
        return 0
    print(json.dumps({"xml_exists": xml.exists(), "registered": False}))
    return 0


def cmd_update(argv):
    root = win_root()
    fixture = ensure_private_dir(root / "update-fixture")
    if not argv or argv[0] == "prepare":
        update.make_fixture(fixture, "0.7.4win", "fixture\n")
        print(json.dumps(update.verify_fixture(fixture)))
        return 0
    if argv[0] == "apply":
        print(json.dumps(update.apply_fixture(fixture, root / "selector")))
        return 0
    if argv[0] == "rollback":
        print(json.dumps(update.rollback_fixture(root / "selector")))
        return 0
    return 2


def cmd_uninstall():
    root = win_root()
    home = root / "provider"
    if home.exists():
        try:
            provider.stop_background(home)
        except Exception as exc:
            print("provider stop skipped:", type(exc).__name__)
    backup = root.with_name(root.name + ".disabled")
    print(json.dumps({"kept_state": str(root), "note": "uninstall does not delete private state", "backup_hint": str(backup)}))
    return 0


def cmd_documents(argv):
    path = argv[0] if argv else str(ROOT / "windows" / "fixtures" / "document.txt")
    dest = win_root() / "documents"
    print(json.dumps(documents.extract_to(path, dest), indent=2))
    return 0


def cmd_mcp():
    print(json.dumps(mcp.probe(), indent=2, default=str))
    return 0


def cmd_vm(argv):
    from vmhost.cli import main as vm_main
    return vm_main(argv)


def cmd_demo():
    win_root()
    contract = sandbox.try_wsl_isolation()
    print(json.dumps({
        "demo": "offline-docker-smoke",
        "ran": False,
        "host_execution": False,
        "blocker": contract.get("blocker") or contract.get("reason"),
        "expected_linux": "read -> failing test -> patch -> passing test -> Git diff",
    }, indent=2))
    return 5


def cmd_vision():
    root = win_root()
    scratch = ensure_private_dir(root / "scratch")
    resolved = chrome.resolve_chrome(scratch)
    profile = scratch / "vision-profile"
    fixture = (ROOT / "windows" / "fixtures" / "chat.html").resolve().as_uri()
    launched = chrome.launch_dedicated(resolved["exe"], profile, fixture)
    shot = scratch / "vision.png"
    try:
        import asyncio
        from windows.attach import Lease
        from windows.existing import capture, persist

        async def run():
            from playwright.async_api import async_playwright
            lease = Lease(Path(launched["profile"]), expected_exe=resolved["exe"])
            pw = await async_playwright().start()
            try:
                browser = await pw.chromium.connect_over_cdp(lease.endpoint(), timeout=8000)
                page = browser.contexts[0].pages[0]
                handle, stamp = await capture(page, ROOT / "windows" / "fixtures")
                persist(root / "chat-state", stamp)
                await page.screenshot(path=str(shot))
                await handle.dispose()
                return stamp
            finally:
                await pw.stop()
                lease.close()

        stamp = asyncio.run(run())
    finally:
        launched["proc"].terminate()
        try:
            launched["proc"].wait(timeout=5)
        except Exception:
            launched["proc"].kill()
    info = vision.describe_screenshot(shot)
    vision.record(root / "vision", info, stamp)
    print(json.dumps({"vision": info, "boundary": stamp, "chrome": resolved["kind"]}, indent=2))
    return 0 if info["ok"] else 1


def cmd_reinstall():
    root = win_root()
    kept = {
        "root": str(root),
        "setup": load_state(root),
        "key_exists": (root / "provider" / "key").exists(),
    }
    code = cmd_setup(["--yes"])
    kept["reinstall_exit"] = code
    kept["key_preserved"] = (root / "provider" / "key").exists()
    print(json.dumps(kept, indent=2, default=str))
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if sys.platform == "win32":
        from windows.win_os import own_new_files
        own_new_files()
    if not argv or argv[0] in ("-h", "--help"):
        print("dot-sandbox [--version] preflight setup doctor provider clients sandbox autopilot autostart update uninstall watcher documents vision mcp demo reinstall vm")
        return 0
    if argv[0] == "--version":
        return cmd_version()
    op = argv[0]
    rest = argv[1:]
    dispatch = {
        "vm": lambda: cmd_vm(rest),
        "preflight": lambda: cmd_preflight(),
        "setup": lambda: cmd_setup(rest),
        "doctor": cmd_doctor,
        "provider": lambda: cmd_provider(rest),
        "clients": lambda: cmd_clients(rest),
        "sandbox": lambda: cmd_sandbox(rest),
        "autopilot": lambda: cmd_autopilot(rest),
        "autostart": lambda: cmd_autostart(rest),
        "update": lambda: cmd_update(rest),
        "uninstall": cmd_uninstall,
        "watcher": lambda: print(json.dumps(watcher.status(), indent=2)) or 0,
        "documents": lambda: cmd_documents(rest),
        "vision": cmd_vision,
        "mcp": cmd_mcp,
        "demo": cmd_demo,
        "reinstall": cmd_reinstall,
    }
    if op == 'init-root' and rest == ['--consent']:
        win_root(create=True)
        return 0
    if op not in dispatch:
        print("unknown command", op)
        return 2
    return dispatch[op]()


if __name__ == "__main__":
    raise SystemExit(main())
