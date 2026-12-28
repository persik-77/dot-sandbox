"""Windows host for the shared Provider. Conversation I/O stays in provider061."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time

from .win_os import atomic_write, ensure_private_dir, require_unique_loopback

ROOT = Path(__file__).resolve().parent.parent
_CHILDREN = []


def _prepare_imports():
    if sys.platform == "win32":
        from .posix_compat import install
        install()
    provider = str(ROOT / "provider061")
    if provider not in sys.path:
        sys.path.insert(0, provider)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))


def private_file(path):
    from .win_os import reject_reparse, private_ok
    reject_reparse(path)
    if not path.is_file() or path.stat().st_nlink != 1 or not private_ok(path):
        raise ValueError('unsafe Provider file')
    return path


def checked_key(home):
    from .win_os import reject_reparse, private_ok
    _prepare_imports()
    from api071 import private_key
    if not private_ok(reject_reparse(home)) or private_file(home / 'owner').read_bytes() != b'dot061':
        raise ValueError('invalid owner marker')
    return private_key(private_file(home / 'key'))


def prepare_home(home):
    home = ensure_private_dir(home)
    from .win_os import private_ok, reject_reparse
    if not (home / 'owner').exists():
        if any(home.iterdir()):raise ValueError('expected empty Provider directory')
        with (home / 'owner').open('xb') as marker:
            marker.write(b'dot061')
        with (home / 'key').open('xb') as key:
            key.write(secrets.token_hex(32).encode('ascii'))
    checked_key(home)
    for name in ('instance.json', 'starting.json', 'provider.log', 'browser-target071', 'transport-target', 'serve.lock'):
        target = home / name
        if os.path.lexists(target) and name != 'serve.lock':private_file(target)
        elif name == 'serve.lock':reject_reparse(target)
    profile = reject_reparse(home / 'browser')
    if profile.exists() and not private_ok(profile):raise ValueError('unsafe profile')
    return home


def shared_modules():
    _prepare_imports()
    import manage
    import transport
    import binding071
    import server
    return manage, transport, binding071, server


class State:
    def __init__(self, home, port):
        self.home = home
        self.port = int(port)
        self.key = checked_key(home)
        self.finish = threading.Event()
        self.httpd = None
        self.thread = None
        self.loop = None
        self.driver = None
        self.runner = None


async def _remove_record(path, nonce):
    """While holding serve.lock, let concurrent status/stop readers close their handles."""
    import asyncio
    for delay in (0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.2):
        if delay:
            await asyncio.sleep(delay)
        try:
            if not os.path.lexists(path):
                return
            record = json.loads(private_file(path).read_text(encoding='utf-8'))
            if record.get('nonce') != nonce:
                raise RuntimeError('Provider generation changed during cleanup')
            path.unlink(missing_ok=True)
            return
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            busy = exc
    raise busy


def start(home, port, page_url=None, chrome_exe=None):
    """Start the shared aiohttp Provider with provider061.transport.Browser."""
    _prepare_imports()
    home = prepare_home(home)
    if chrome_exe:
        os.environ["DOT_WIN_CHROME"] = str(chrome_exe)
    os.environ["DOT_HOME"] = str(home)
    os.environ["DOT_PORT"] = str(int(port) if int(port) else 18861)
    manage, transport, binding071, server = shared_modules()
    # Evidence hook for tests: these are the imported shared callables.
    start.shared = {
        "browser": transport.Browser,
        "submit": transport.Browser._submit,
        "turn": transport.Browser.turn,
        "binding": binding071,
        "server": server.app,
        "transport_file": transport.__file__,
        "binding_file": binding071.__file__,
        "server_file": server.__file__,
    }
    state = State(home, port)
    ready = threading.Event()
    error = {}

    from .win_os import ExclusiveLock
    guard = ExclusiveLock(home / 'serve.lock').acquire()
    def runner():
        import asyncio
        from aiohttp import web
        from .win_os import process_start_token

        pending = home / 'starting.json'
        launch = os.environ.pop('DOT_WIN_LAUNCH_NONCE', None)
        nonce = launch or secrets.token_hex(16)
        cancelled = False

        async def main():
            nonlocal cancelled
            request = stop_request(home, nonce)
            driver = transport.Browser()
            state.driver = driver
            if launch:
                # The child holds serve.lock, but is not yet a usable Provider.
                # Never publish a listener or give clients a key during sign-in.
                identity = dict(nonce=nonce, launcher=str(Path(sys.argv[0]).resolve()),
                                start=process_start_token(os.getpid()), pid=os.getpid(), home=str(home))
                if not identity['start']:
                    raise RuntimeError('Cannot identify the starting Provider')
                atomic_write(pending, json.dumps(identity))
                opening = asyncio.create_task(driver.start(home))
                while not opening.done() and not state.finish.is_set() and not request.exists():
                    await asyncio.wait([opening], timeout=0.25)
                if state.finish.is_set() or request.exists():
                    opening.cancel()
                    await asyncio.gather(opening, return_exceptions=True)
                    cancelled = True
                    raise RuntimeError('Provider sign-in cancelled')
                await opening
            else:
                await driver.start(home)
            import performance070 as perf
            perf.bind_state(driver, home)
            api = server.app(home, state.key, driver)
            manage.instrument(api, driver)
            async def shutdown(_):
                await driver.close()
            api.on_cleanup.append(shutdown)
            runner_app = web.AppRunner(api)
            await runner_app.setup()
            site = web.TCPSite(runner_app, "127.0.0.1", int(port) if int(port) else 0)
            await site.start()
            bound = site._server.sockets[0].getsockname()[1]
            state.port = int(bound)
            state.runner = runner_app
            require_unique_loopback(bound, pid=os.getpid())
            atomic_write(state.home / "instance.json", json.dumps({
                "nonce": nonce,
                "launcher": str(Path(sys.argv[0]).resolve()),
                "start": process_start_token(os.getpid()),
                "pid": os.getpid(),
                "port": int(bound),
                "home": str(state.home),
                "transport": transport.__file__,
                "submit": transport.Browser._submit.__qualname__,
            }))
            try:
                if launch:
                    await _remove_record(pending, nonce)
                ready.set()
                while not state.finish.is_set() and not request.exists():
                    await asyncio.sleep(0.25)
            finally:
                try:
                    await runner_app.cleanup()
                finally:
                    await _remove_record(home / 'instance.json', nonce)
                    request.unlink(missing_ok=True)

        loop = asyncio.new_event_loop()
        state.loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(main())
        except Exception as exc:
            error["exc"] = exc
        finally:
            try:
                if state.driver:loop.run_until_complete(state.driver.close())
                if cancelled:
                    stop_request(home, nonce).unlink(missing_ok=True)
            finally:
                try:
                    if launch and pending.exists():
                        loop.run_until_complete(_remove_record(pending, nonce))
                finally:
                    loop.close()
                    guard.release()
                    ready.set()

    thread = threading.Thread(target=runner, daemon=True)
    state.thread = thread
    thread.start()
    if not ready.wait(360):
        state.finish.set()
        raise RuntimeError("shared provider did not become ready")
    if error:
        raise RuntimeError("shared provider failed: " + type(error["exc"]).__name__ + ": " + str(error["exc"]))
    require_unique_loopback(state.port, pid=os.getpid())
    return state


def stop(state: State):
    state.finish.set()
    state.thread.join(25)
    if state.thread.is_alive():raise RuntimeError('Provider shutdown not confirmed')


def stop_request(home, nonce):
    if not isinstance(nonce, str) or len(nonce) != 32 or not all(c in '0123456789abcdef' for c in nonce):
        raise ValueError('invalid instance nonce')
    return Path(home) / ('stop-' + nonce)


def load_instance(home):
    path = Path(home) / "instance.json"
    if not path.exists():
        return None
    return json.loads(private_file(path).read_text(encoding="utf-8"))


def _validate_process(home, inst, launcher=None):
    from .win_os import process_command_line, process_image, process_start_token
    import subprocess
    script = (Path(launcher) if launcher else ROOT / 'windows' / 'cli.py').resolve()
    pid = int(inst['pid'])
    if not inst.get('start') or inst['start'] != process_start_token(pid):
        raise RuntimeError('Provider PID changed')
    if inst.get('home') != str(home.resolve()) or inst.get('launcher') != str(script):
        raise RuntimeError('Wrong Provider installation')
    if not os.path.samefile(process_image(pid) or '', getattr(sys, '_base_executable', sys.executable)) and not os.path.samefile(process_image(pid), sys.executable):
        raise RuntimeError('Unexpected Provider executable')
    cmd = process_command_line(pid) or ''
    args = ['-I','-B',str(script),'provider','serve','--home', str(home.resolve())]
    interpreters = {sys.executable, getattr(sys, '_base_executable', sys.executable)}
    # Virtual environment launchers quote the interpreter even when its path has no spaces.
    if not any(cmd in (subprocess.list2cmdline([exe, *args]), f'"{exe}" {subprocess.list2cmdline(args)}') for exe in interpreters):
        raise RuntimeError('Wrong Provider command')
    return pid


def validate_instance(home, inst, launcher=None):
    pid = _validate_process(home, inst, launcher)
    require_unique_loopback(inst['port'], pid=pid)
    return pid


def spawn_background(home, port, cli_path):
    from .win_os import process_alive, process_start_token
    home = prepare_home(home)
    existing = load_instance(home)
    if existing:
        pid = int(existing["pid"])
        if process_alive(pid) and existing.get("start") and existing["start"] == process_start_token(pid):
            validate_instance(home, existing, cli_path)
            return {"reused": True, **existing}
    env = os.environ.copy()
    # Windows venv launchers can spawn a child with a different PID.
    launch_nonce = secrets.token_hex(16)
    env['DOT_WIN_LAUNCH_NONCE'] = launch_nonce
    env["DOT_PORT"] = str(int(port) if int(port) else 18861)
    env["DOT_WIN_PROVIDER_HOME"] = str(home)
    env["DOT_HOME"] = str(home)
    log = home / "provider.log"
    handle = open(log, "ab")
    offset = handle.tell()
    proc = __import__("subprocess").Popen(
        [sys.executable, "-I", "-B", str(cli_path), "provider", "serve", "--home", str(home.resolve())],
        stdout=handle,
        stderr=handle,
        env=env,
        cwd=str(Path(cli_path).resolve().parent.parent),
        creationflags=0x00000008 | 0x00000200,
    )
    handle.close()
    _CHILDREN.append(proc)
    deadline = time.time() + 180
    shown = False
    while time.time() < deadline:
        inst = load_instance(home) if (home / "instance.json").exists() else None
        if inst and inst.get('nonce') == launch_nonce and proc.poll() is None:
            validate_instance(home, inst, cli_path)
            return {"reused": False, **inst}
        if log.exists() and not shown:
            with log.open("rb") as current:
                current.seek(offset)
                text = current.read().decode("utf-8", errors="replace")
            if "Sign in and open only" in text:
                print("Sign in and open only the fresh dedicated Dot with an empty composer. Detection is automatic.", flush=True)
                shown = True
                if os.environ.get("DOT_WIN_CANCEL_LOGIN") == "1":
                    break
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    detail = ""
    if shown:
        detail = "Sign-in incomplete"
    elif log.exists():
        text = log.read_text(encoding="utf-8", errors="replace")
        for line in reversed(text.splitlines()):
            if "Invalid browser binding" in line or "Wrong Dot parent" in line:
                detail = line.strip()[-240:]
                break
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    raise RuntimeError("provider did not become ready: " + detail)


def _starting(home):
    path = Path(home) / 'starting.json'
    if not os.path.lexists(path):
        return None
    try:
        data = private_file(path).read_text(encoding='utf-8')
    except (FileNotFoundError, ValueError):
        # A successful launch publishes instance.json before removing this file.
        if not os.path.lexists(path):
            return None
        raise
    return json.loads(data)


def stop_background(home):
    from .win_os import ExclusiveLock, process_start_token, reject_reparse, same_process_exited
    pending = _starting(home)
    inst = pending or load_instance(home)
    if not inst:
        return {"stopped": False, "reason": "no instance"}
    pid = int(inst["pid"])
    start = inst.get("start")
    if not start or start != process_start_token(pid):
        raise RuntimeError("Stale provider record; no process was stopped")
    if pending:
        _validate_process(home, pending)
        lock = ExclusiveLock(reject_reparse(Path(home) / 'serve.lock'))
        try:
            lock.acquire()
        except BlockingIOError:
            current = _starting(home)
            if current is None:
                ready = load_instance(home)
                identity = ('pid', 'start', 'nonce', 'home', 'launcher')
                if not ready or any(ready.get(k) != pending[k] for k in identity):
                    raise RuntimeError('Provider changed during sign-in')
                validate_instance(home, ready)
            elif current != pending:
                raise RuntimeError('Provider changed during sign-in')
        else:
            lock.release()
            raise RuntimeError('Stale Provider launch')
    else:
        require_unique_loopback(inst["port"], pid=pid)
    # Only the owning Provider can consume this per-launch stop request.
    request = stop_request(home, inst["nonce"])
    atomic_write(request, b"stop")
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        token = process_start_token(pid)
        if token is not None and token != start:
            raise RuntimeError("Provider PID changed during shutdown")
        # Exit keeps the creation token while our Popen handle is open.
        # Confirmation still requires that same identity and a consumed stop file.
        if same_process_exited(pid, start) and not request.exists():
            return {"stopped": True, "pid": pid}
        time.sleep(0.1)
    request.unlink(missing_ok=True)
    raise RuntimeError("Provider did not confirm shutdown")
