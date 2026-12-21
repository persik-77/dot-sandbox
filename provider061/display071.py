"""Choose a local Chrome display without touching a forwarded desktop."""
import re
import subprocess


def probe_display(env):
    try:
        return subprocess.run(
            ['/usr/bin/xset', '-display', env['DISPLAY'], 'q'],
            env={k: env[k] for k in ('DISPLAY', 'HOME', 'XAUTHORITY') if k in env},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=2,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def choose_display(env, probe=probe_display, *, dedicated=False):
    """Only reuse a reachable local X11 display; SSH needs explicit opt-in."""
    import sys
    if sys.platform == 'darwin':
        from darwin074.display import choose
        return 'local' if choose(env) == 'native' else 'virtual'
    if not re.fullmatch(r':[0-9]{1,5}(?:[.][0-9]{1,3})?', env.get('DISPLAY', '')):
        return 'virtual'
    if not dedicated and any(env.get(k) for k in ('SSH_TTY', 'SSH_CLIENT', 'SSH_CONNECTION')):
        return 'virtual'
    return 'local' if probe(env) else 'virtual'

def browser_command(argv, env, probe=probe_display, *, dedicated=False):
    """Wrap only the browser worker; its lifetime owns the virtual X server."""
    if not argv or not argv[0].startswith('/'):
        raise ValueError('absolute executable required')
    if choose_display(env, probe, dedicated=dedicated) == 'local':
        return list(argv)
    return ['/usr/bin/xvfb-run', '--auto-servernum', '--server-args',
            '-screen 0 1600x1000x24 -nolisten tcp', '--', *argv]

from contextlib import asynccontextmanager, contextmanager
import asyncio
import os
import secrets
import socket


@contextmanager
def private_screen(*, restore=False):
    """Use only the X server created here. Never export the caller's display."""
    import select
    import tempfile
    import json
    import signal
    if not restore and (os.isatty(0) or not select.select([0], [], [], 5)[0] or os.read(0, 16) != b'private-display\n'):
        raise RuntimeError('Missing interactive setup confirmation')
    code = ('import os,json,sys; print(json.dumps([os.environ["DISPLAY"], '
            'os.environ["XAUTHORITY"]]),flush=True);sys.stdin.buffer.read(1)')
    previous = os.environ.copy()
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(PATH='/usr/bin:/bin', HOME=tmp, TMPDIR=tmp)
        cmd = browser_command(['/usr/bin/python3', '-IBS', '-c', code], env)
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env=env, start_new_session=True)
        try:
            if not proc.stdout or not select.select([proc.stdout], [], [], 12)[0]:
                raise RuntimeError('Xvfb did not start')
            display, auth = json.loads(proc.stdout.readline(4096))
            if not re.fullmatch(r':[0-9]+',display) or not os.path.realpath(auth).startswith(tmp+'/'):
                raise RuntimeError('Invalid X server identity')
            for k in ('WAYLAND_DISPLAY','DBUS_SESSION_BUS_ADDRESS','XDG_SESSION_TYPE'):
                os.environ.pop(k,None)
            os.environ.update(DISPLAY=display, XAUTHORITY=auth)
            if proc.poll() is not None or not probe_display(os.environ):
                raise RuntimeError('X server unavailable')
            yield display, auth
        finally:
            for k in ('DISPLAY','XAUTHORITY','WAYLAND_DISPLAY','DBUS_SESSION_BUS_ADDRESS','XDG_SESSION_TYPE'):
                if k in previous:
                    os.environ[k]=previous[k]
                else:
                    os.environ.pop(k,None)
            if proc.stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                from ntboot import stop_tree
                stop_tree(proc.pid) if os.name == 'nt' else os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


@asynccontextmanager
async def rfb():
    """One local RFB stream over inherited fds only, including HTTPS input."""
    local, peer = socket.socketpair()
    local.setblocking(False)
    proc = None
    try:
        proc = subprocess.Popen([
            '/usr/bin/x11vnc', '-norc', '-inetd', '-display', os.environ['DISPLAY'],
            '-auth', os.environ['XAUTHORITY'], '-once', '-nopw', '-nosel', '-noremote', '-quiet'],
            stdin=peer.fileno(), stdout=peer.fileno(), stderr=subprocess.DEVNULL)
        peer.close()
        yield local
    finally:
        local.close()
        peer.close()
        if proc:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


@asynccontextmanager
async def viewer(disconnected=None):
    """One RFB stream over SSH-forwarded loopback. No VNC listener."""
    from aiohttp import web, WSMsgType
    path = '/view-' + secrets.token_urlsafe(32)
    used = False
    active = set()

    @web.middleware
    async def restrict(req, handler):
        nonlocal used
        if req.host != origin[7:]:
            raise web.HTTPForbidden()
        if req.headers.get('Upgrade', '').lower() != 'websocket':
            return await handler(req)
        ws = web.WebSocketResponse(protocols=('binary',), compress=False, max_msg_size=1048576, timeout=1)
        if (used or req.headers.getall('Origin', []) != [origin] or req.raw_path != path
                or not ws.can_prepare(req).ok):
            raise web.HTTPForbidden()
        used = True
        await ws.prepare(req)
        active.add(ws)
        loop = asyncio.get_running_loop()
        async def send():
            while chunk := await loop.sock_recv(local, 65536):
                await ws.send_bytes(chunk)
        async def receive():
            async for msg in ws:
                if msg.type != WSMsgType.BINARY:
                    break
                await loop.sock_sendall(local, msg.data)
        try:
            async with rfb() as local:
                tasks = [asyncio.create_task(fn()) for fn in (send, receive)]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if disconnected:
                disconnected.set()
            active.discard(ws)
            await ws.close()
        return ws

    app = web.Application(middlewares=[restrict])
    app.router.add_static('/', '/usr/share/novnc/', show_index=False, follow_symlinks=False)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2, handler_cancellation=True)
    await runner.setup()
    try:
        listener = socket.create_server(('127.0.0.1', 0))
        origin = 'http://127.0.0.1:' + str(listener.getsockname()[1])
        await web.SockSite(runner, listener).start()
        yield origin, path
    finally:
        used = True
        for ws in list(active):
            await ws.close(drain=False)
        await runner.cleanup()
