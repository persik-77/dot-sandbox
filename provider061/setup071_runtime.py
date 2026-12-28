"""Linux process ownership and socket checks for the stock manage.py serve."""
import sys
if sys.platform == 'win32':
    from pathlib import Path as _BootPath
    sys.path.insert(0,str(_BootPath(__file__).resolve().parent))
    from ntboot import boot as _ntboot
    _ntboot()
import asyncio
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess as sp
import sys
import time

import core
from host_setup.common import Problem, atomic, consent, private_bytes

HERE = Path(__file__).resolve().parent
SERVE = str(HERE/'manage.py')
ENTRY = str(HERE/'setup071.py')
EVENTS = ('starting', 'exited', 'retry', 'stopped', 'login_required', 'test_passed', 'test_failed')


def note(home, event):
    if event not in EVENTS:
        raise ValueError
    with core.locked(home/'events.lock'):
        rows = history(home)
        core.atomic_json(home/'events.json', rows[-49:] + [[int(time.time()), event]])


def history(home):
    try:
        rows = json.loads(private_bytes(home/'events.json'))
    except FileNotFoundError:
        return []
    return [[t, v] for t, v in rows if type(t) is int and v in EVENTS]


def identity(pid):
    if sys.platform == 'darwin':
        from darwin074.runtime import identity as darwin_identity
        return darwin_identity(pid)
    if type(pid) is not int or pid < 2:
        return None
    path = Path('/proc')/str(pid)
    try:
        fields = (path/'stat').read_text().rsplit(')', 1)[1].split()
        if path.stat().st_uid == os.getuid() and fields[0] != 'Z':
            return fields[19]
    except (OSError, IndexError):
        pass
    return None


def process(pid, start, script, verb):
    if sys.platform == 'darwin':
        from darwin074.runtime import process as darwin_process
        return darwin_process(pid, start, script, verb)
    if not start or identity(pid) != start:
        return False
    try:
        args = (Path('/proc')/str(pid)/'cmdline').read_bytes().split(b'\0')
        return args[2:4] == [os.fsencode(script), os.fsencode(verb)] and args[1] == b'-IB'
    except (OSError, IndexError):
        return False


def record(home):
    try:
        obj = json.loads(private_bytes(home/'instance.json', 2048))
        # Check the directory-specific lock before considering the PID record.
        if holds(home/'supervisor.lock', obj['pid']) and process(obj['pid'], obj['start'], ENTRY, '--watch'):
            return obj
    except FileNotFoundError:
        pass
    return None


def holder(path):
    if sys.platform == 'darwin':
        from darwin074.runtime import holder as darwin_holder
        return darwin_holder(path)
    st = path.stat()
    for line in Path('/proc/locks').read_text().splitlines():
        cols = line.split()
        if len(cols) < 6 or cols[1:4] != ['FLOCK', 'ADVISORY', 'WRITE'] or not cols[4].isdigit():
            continue
        major, minor, inode = cols[5].split(':')
        if os.makedev(int(major, 16), int(minor, 16)) == st.st_dev and int(inode) == st.st_ino:
            return int(cols[4])
    return None


def holds(path, pid):
    return holder(path) == pid


def owner(home, port, peer=0):
    if sys.platform == 'darwin':
        from darwin074.runtime import owner as darwin_owner
        return darwin_owner(home, port, peer)
    # Match the exact established server-side socket after connect, before
    # sending even a single header. A free-port check alone has a TOCTOU gap.
    endpoint = f'0100007F:{port:04X}'
    remote = f'0100007F:{peer:04X}' if peer else '00000000:0000'
    sockets = set()
    for line in Path('/proc/net/tcp').read_text().splitlines()[1:]:
        cols = line.split()
        if cols[1:4] == [endpoint, remote, '01' if peer else '0A'] and cols[7] == str(os.getuid()):
            sockets.add('socket:[' + cols[9] + ']')
    if not sockets or not home.exists():
        return None
    pid = holder(home)
    start = identity(pid)
    if not process(pid, start, SERVE, 'serve'):
        return None
    try:
        for fd in (Path('/proc')/str(pid)/'fd').iterdir():
            try:
                if os.readlink(fd) in sockets and identity(pid) == start:
                    return pid
            except FileNotFoundError:
                continue
    except (FileNotFoundError, PermissionError):
        pass
    return None


def connect_owned(conn, home, port):
    """Verify the listener AND accepted socket before sending any credential."""
    pid = owner(home, port)
    if not pid:
        raise ConnectionError('No verified Provider listener')
    conn.connect()
    conn.auto_open = False
    peer = conn.sock.getsockname()[1]
    for _ in range(10):
        if owner(home, port, peer) == pid:
            return
        time.sleep(.025)
    raise ConnectionError('Unverified loopback peer')


def available(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
            sock.listen(1)
        except OSError:
            raise Problem('Port unavailable; inspect the listener or choose another DOT_PORT.') from None


def _guard(home):
    if os.name == 'nt':
        return core.windows_lock_fd(home/'provider.lock')
    return os.open(home, os.O_DIRECTORY | os.O_NOFOLLOW)


def idle(home):
    fd = _guard(home)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Problem('This DOT_HOME is already in use. Check DOT_PORT or stop the foreground serve first.') from None
    finally:
        os.close(fd)


def stop(home, port, *, expected=None):
    item = record(home)
    if expected is not None and item != expected:
        raise Problem('Provider changed during stop. Inspect provider status.')
    if not item:
        if sys.platform == 'darwin':
            from darwin074.runtime import stop_foreground
            if stop_foreground(home, port):
                idle(home)
                return
        idle(home)
        return
    if item['port'] != port:
        raise Problem('This installation is running on another DOT_PORT.')
    # Never signal a PID read from disk. Only the matching running supervisor
    # consumes this request, and only it can terminate its own Popen child.
    core.atomic_json(home/'stop071.json', item)
    for _ in range(80):
        if record(home) != item:
            break
        time.sleep(.25)
    else:
        raise Problem('Stop timed out; inspect provider status.')
    idle(home)


def archive(home):
    """Retain the complete 0.7.0 installation under a recoverable sibling name."""
    dest = home.with_name(home.name + '.disabled-' + os.urandom(8).hex())
    before = home.lstat()
    fd = _guard(home)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        from ntboot import user_home
        if (home == user_home() or not os.path.samestat(home.lstat(), before)
                or not os.path.samestat((core.windows_lock_path(home/'provider.lock') if os.name=='nt' else home).lstat(), os.fstat(fd))
                or private_bytes(home/'owner', 32) != b'dot061' or os.path.lexists(dest)):
            raise Problem('Cannot safely archive this private state.')
        home.rename(dest)
        return dest
    finally:
        os.close(fd)


def watch(home, port, probe):
    mode = os.environ.pop('DOT071_PRIVATE_VIEW', '')
    if mode in ('1', 'auto', 'boot'):
        from provider061.display071 import private_screen
        with private_screen(restore=mode == 'boot'):
            return _watch(home, port, probe, mode)
    return _watch(home, port, probe, 'desktop' if mode == 'desktop' else 'restore')


async def signin(channel, mode, cancelled):
    # Also interrupt slow DNS/relay setup. EOF on the owner's pipe cancels
    # the whole setup, even while the viewer itself has not yet been created.
    task = asyncio.create_task(_signin(channel, mode, cancelled))
    try:
        while not task.done():
            if cancelled():
                raise InterruptedError
            if mode not in ('boot','restore'):
                poller = select.poll()
                poller.register(0, select.POLLHUP | select.POLLERR)
                if poller.poll(0):
                    raise InterruptedError
            await asyncio.wait([task], timeout=.15)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _signin(channel, mode, cancelled):
    """Worker signals L (needs owner), R (ready) or X (expired).

    While signing in the setup terminal owns a pipe: EOF, stop, lost browser,
    access lockout or timeout all revoke the link before API startup.
    """
    from provider061.display071 import viewer
    restoring = mode in ('restore', 'boot')
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (80 if restoring else 950)
    disconnect = asyncio.Event()

    async def read(source):
        while loop.time() < deadline and not cancelled() and not disconnect.is_set():
            if not restoring and source != 0 and select.select([0], [], [], 0)[0]:
                raise InterruptedError
            if select.select([source], [], [], 0)[0]:
                value = os.read(source, 1) if source == 0 else source.recv(1)
                if value:
                    return value
                raise InterruptedError
            await asyncio.sleep(.1)
        raise InterruptedError

    async def accept(link, window=None):
        nonlocal deadline
        deadline = min(deadline, loop.time()+(900 if window else 300))
        if cancelled() or disconnect.is_set():
            raise InterruptedError
        print(link, flush=True)
        if window is None:
            return await read(channel)
        async def report():
            while not window.used and not disconnect.is_set():
                await asyncio.sleep(.2)
            if window.used:
                print('VIEW_CONNECTED', flush=True)
        reporter = asyncio.create_task(report())
        try:
            return await read(channel)
        finally:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)

    state = await read(channel)
    if state == b'L' and not restoring:
        if mode == 'desktop':
            state = await read(channel)
        else:
            method = b'S'
            if mode != '1':
                print('LOGIN', flush=True)
                method = await read(0)
            if method == b'H':
                issued = False
                try:
                    from provider061.phone import Phone, quick
                    window = Phone()
                    disconnect = window.closed
                    async with asyncio.timeout(25) as setup:
                        async with quick(window) as link:
                            setup.reschedule(None)
                            issued = True
                            deadline = min(deadline, loop.time()+max(0, window.expires-time.monotonic()))
                            state = await accept(link, window)
                except Exception:
                    if issued or cancelled():
                        raise InterruptedError from None
                    disconnect = asyncio.Event()
                    print('FALLBACK', flush=True)
                    method = await read(0)
            if method == b'S':
                async with viewer(disconnect) as (origin, path):
                    auto = '1' if mode == '1' else '0'
                    state = await accept(origin + '/vnc.html#autoconnect=' + auto + '&resize=scale&path=' + path[1:])
    if state == b'X':
        raise PermissionError
    if state != b'R' or cancelled() or (not restoring and select.select([0],[],[],0)[0]):
        raise InterruptedError
    # Both context managers have exited. This is the only permission to bind.
    channel.sendall(b'K')


def _watch(home, port, probe, mode):
    # No model call or retry is ever made by this process.
    stopping = False

    def terminate(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGHUP, terminate)
    from contextlib import nullcontext
    proof = nullcontext()
    if sys.platform == 'darwin':
        from darwin074.runtime import ownership
        proof = ownership(home/'supervisor.lock')
    with core.locked(home/'supervisor.lock', wait=False), proof:
        me = os.getpid()
        instance = dict(pid=me, start=identity(me), port=port, generation=os.urandom(16).hex())
        core.atomic_json(home/'instance.json', instance)

        def requested():
            try:
                return json.loads(private_bytes(home/'stop071.json', 2048)) == instance
            except FileNotFoundError:
                return False
        try:
            for attempt in range(3):
                if stopping or requested():
                    stopping = True
                    break
                idle(home)
                available(port)
                note(home, 'retry' if attempt else 'starting')
                role = 'restore' if attempt else mode
                channel, peer = socket.socketpair()
                env = dict(os.environ, DOT071_SIGNIN_FD=str(peer.fileno()),
                           DOT071_SUPERVISOR=str(me),
                           DOT071_RESTORE_ONLY='1' if role in ('boot', 'restore') else '0')
                with channel, peer, sp.Popen([sys.executable, '-IB', SERVE, 'serve'], stdin=sp.DEVNULL,
                              pass_fds=(peer.fileno(),), env=env, stdout=sp.DEVNULL, stderr=sp.DEVNULL) as child:
                    peer.close()
                    try:
                        if child.poll() is None:
                            try:
                                asyncio.run(signin(channel, role, lambda: stopping or requested() or child.poll() is not None))
                            except (OSError, RuntimeError) as error:
                                if stopping or requested():
                                    return 1 if stopping and role in ('1','auto','desktop') else 0
                                if role in ('boot','restore') and attempt < 2 and not isinstance(error, PermissionError):
                                    time.sleep(2)
                                    continue
                                note(home, 'login_required')
                                return 1
                        channel.close()
                        started = time.monotonic()
                        next_check = started + 10
                        offline = 0
                        while not stopping and child.poll() is None:
                            if requested():
                                stopping = True
                                break
                            now = time.monotonic()
                            if now >= next_check:
                                next_check = now + 10
                                try:
                                    state = probe(home, port)
                                except (Problem, OSError, ValueError, http.client.HTTPException):
                                    state = {}
                                # Only an explicit closed browser is recoverable.
                                # Never interrupt an active or unresolved turn.
                                closed = (state.get('browser') is False and state.get('busy') is False
                                          and state.get('pending_verification') is False
                                          and state.get('core', {}).get('reconciliation_required') is False)
                                offline = offline + 1 if closed else 0
                                if offline >= 2:
                                    break
                            time.sleep(.5)
                    finally:
                        if child.poll() is None:
                            child.terminate()
                            try:
                                child.wait(timeout=12)
                            except sp.TimeoutExpired:
                                child.kill()
                                child.wait()
                if stopping:
                    break
                note(home, 'exited')
                time.sleep(1)
        finally:
            note(home, 'stopped')
            (home/'instance.json').unlink(missing_ok=True)
            (home/'stop071.json').unlink(missing_ok=True)
    return 0 if stopping else 1


def launch(home, port, python, *, ssh=False):
    idle(home)
    available(port)
    from provider061.display071 import choose_display
    cmd = [python, '-IB', ENTRY, '--watch']
    phone = choose_display(os.environ) == 'virtual'
    env = dict(os.environ, DOT071_PRIVATE_VIEW='auto' if phone else 'desktop')
    if phone:
        consent('Start a private virtual desktop and check the saved Dot session (no sharing yet)?')
        env.pop('WAYLAND_DISPLAY', None)
        env.pop('DBUS_SESSION_BUS_ADDRESS', None)
    proc = sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0,
                    stderr=sp.DEVNULL, start_new_session=True, env=env)
    try:
        assert proc.stdin is not None and proc.stdout is not None
        if phone:
            proc.stdin.write(b'private-display\n')
        print('Checking saved session. If needed, sign in, close other Dot tabs and open only your paired '
              'Dot (a fresh chat on first use). Leave the composer empty. Automatic detection; Ctrl+C cancels.',flush=True)
        end = time.monotonic()+975
        while time.monotonic()<end:
            if proc.poll() is not None:
                break
            item = record(home)
            if item and item['pid']==proc.pid and owner(home, port):
                proc.stdin.close()
                proc.stdout.close()
                return
            if not select.select([proc.stdout], [], [], .25)[0]:
                continue
            line = proc.stdout.readline(300).decode('ascii').strip()
            if not line or not phone:
                break
            from provider061.setup071 import interactive
            if not interactive():
                raise Problem('The viewer needs the foreground owner terminal.')
            if line == 'VIEW_CONNECTED':
                print('Access code accepted. Waiting for sign-in and an empty Dot chat.', flush=True)
                continue
            if line == 'LOGIN' and not ssh:
                consent('Share this isolated Chrome via noVNC for up to 15 minutes? Cloudflare terminates HTTPS '
                        'and can see the screen and input. For SSH only, cancel and use provider login --ssh.')
                proc.stdin.write(b'H')
            elif line in ('FALLBACK','LOGIN'):
                if line == 'FALLBACK':
                    print('Quick Tunnel unavailable. Check cloudflared installation and outbound TCP 7844.')
                consent('Use the separate single-use SSH fallback with manual local forwarding?')
                proc.stdin.write(b'S')
            else:
                match = re.fullmatch(r'http://127[.]0[.]0[.]1:([0-9]{1,5})/vnc[.]html#autoconnect=0&resize=scale&path=view-[a-zA-Z0-9_-]{43}', line)
                if match:
                    p = match[1]
                    print(f'SSH fallback only: forward local 127.0.0.1:{p} to 127.0.0.1:{p} on this host. Click Connect.')
                    print('Open once now on your PC or phone; do not share:',line,flush=True)
                else:
                    pair = re.fullmatch(r'(https://[a-z0-9-]{1,63}[.]trycloudflare[.]com) ([0-9]{10})',line)
                    if not pair:
                        raise Problem('Unexpected viewer response.')
                    print('Private Chrome (15 minutes maximum). Do not share. Open on your phone:',
                          pair[1], 'One-time access code: '+pair[2],
                          'Keep this terminal open. If DNS is not ready, wait a few seconds. '
                          'To reconnect, reopen the link in the same browser. Ctrl+C cancels.',sep='\n',flush=True)
        raise Problem('Sign-in expired, cancelled or unavailable. Inspect Chrome, Dot and the empty draft; run provider login.')
    except BaseException:
        if proc.poll() is None:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.terminate()
            try:
                proc.wait(timeout=18)
            except sp.TimeoutExpired:
                from ntboot import stop_tree
                stop_tree(proc.pid) if os.name == 'nt' else os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        raise


def desktop(home, port, enable=None):
    if sys.platform == 'darwin':
        from darwin074.runtime import desktop as darwin_desktop
        return darwin_desktop(home, port, enable)
    import hashlib
    tag = hashlib.sha256(os.fsencode(home)).hexdigest()[:20]
    from ntboot import user_home
    path = Path(os.environ.get('XDG_CONFIG_HOME') or user_home()/'.config')/'autostart'/f'dot-provider-{tag}.desktop'
    args = [f'DOT_HOME={home}', f'DOT_PORT={port}', sys.executable, ENTRY]
    token = r'[A-Za-z0-9._/=+:\\-]+' if os.name == 'nt' else r'[a-zA-Z0-9._/=+-]+'
    if not path.is_absolute() or any(not re.fullmatch(token, s) for s in args):
        if enable:
            raise Problem('Autostart requires simple absolute paths without spaces or shell punctuation.')
        return False
    content = ('[Desktop Entry]\nType=Application\nName=Dot Provider\nTerminal=true\nExec=/usr/bin/env '
               + ' '.join(args[:3]) + ' -IB ' + ENTRY + ' login\n').encode()
    if os.path.lexists(path):
        if private_bytes(path) != content:
            raise Problem('Autostart entry differs from this installation. Inspect it manually.')
        if enable is False:
            path.unlink()
            return False
        return True
    if enable:
        consent('Enable XDG autostart at desktop sign-in (interactive login, no model request)?')
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic(path, content)
        return True
    return False