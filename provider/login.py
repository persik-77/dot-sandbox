"""One short-lived encrypted viewer. The untrusted relay never serves HTML."""
import asyncio
from contextlib import asynccontextmanager
import io
import os
from pathlib import Path
import re
import secrets
import struct
import tempfile
import time

from aiohttp import ClientSession, ClientTimeout, TraceConfig, web
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from PIL import ImageGrab

if __package__:
    from .provider_display import rfb
else:
    from provider_display import rfb

# This file must be published as-is by the distribution publisher, NOT by the
# relay. Verify availability, exact bytes and Web-PKI before printing any link.
ORIGIN = 'https://persik-77.github.io'
CLIENT = ORIGIN + '/dot-sandbox/provider/viewer.html'
HOST = r'[a-z0-9][a-z0-9-]{0,62}\.(?:lhr\.life|app\.lhr\.life|localhost\.run|lhr\.rocks)'
LINK = re.escape(CLIENT) + r'#(' + HOST + r'):[A-Za-z0-9_-]{43}'


def screen():
    frame = ImageGrab.grab(xdisplay=os.environ['DISPLAY'])
    if frame.size != (1600, 1000):
        raise ValueError('Wrong display')
    out = io.BytesIO()
    frame.save(out, 'JPEG', quality=78)
    return out.getvalue()


async def initialize(sock):
    """Use X11VNC only for input. No arbitrary RFB message from the web."""
    loop = asyncio.get_running_loop()

    async def read(n):
        data = bytearray()
        while len(data) < n:
            part = await loop.sock_recv(sock, n-len(data))
            if not part:
                raise ConnectionError
            data.extend(part)
        return data

    if await read(12) != b'RFB 003.008\n':
        raise ValueError
    await loop.sock_sendall(sock, b'RFB 003.008\n')
    if await read(2) != b'\x01\x01':
        raise ValueError
    await loop.sock_sendall(sock, b'\x01')
    if await read(4) != bytes(4):
        raise ValueError
    await loop.sock_sendall(sock, b'\x01')
    if await read(4) != struct.pack('!HH', 1600, 1000):
        raise ValueError


def event(raw):
    # Fixed length records; don't put keystrokes in subprocess arguments.
    kind, x, y = struct.unpack('!BII', raw)
    if kind == 1 and (32 <= x <= 0xffff or 0x1000100 <= x <= 0x110ffff):
        return struct.pack('!BBHIBBHI', 4, 1, 0, x, 4, 0, 0, x)
    if kind in (2, 3, 4) and x < 1600 and y < 1000:
        return struct.pack('!BBHHBBHH', 5, {2:1, 3:8, 4:16}[kind], x, y, 5, 0, x, y)
    raise ValueError


class Window:
    def __init__(self, ttl=300):
        self.key = secrets.token_bytes(32)
        self.expires = time.monotonic() + min(ttl, 300)
        self.closed = asyncio.Event()
        self.used = False
        self.active = set()
        self.app = web.Application()
        self.app.router.add_get('/view', self.open, allow_head=False)

    def alive(self):
        return not self.closed.is_set() and time.monotonic() < self.expires

    async def open(self, request):
        if (self.used or not self.alive() or request.raw_path != '/view' or len(self.active) >= 8
                or request.headers.getall('Origin', []) != [ORIGIN]):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(compress=False, max_msg_size=256, timeout=1)
        if not ws.can_prepare(request).ok:
            raise web.HTTPForbidden()
        await ws.prepare(request)
        self.active.add(ws)
        claimed = False
        try:
            nonce = secrets.token_bytes(32)
            await ws.send_bytes(nonce)
            proof = await ws.receive_bytes(timeout=6)
            if len(proof) != 48:
                raise ValueError
            # Both peers contribute fresh randomness, even if a hostile relay
            # replays an old greeting. Direction + sequence form the AEAD IV.
            key = HKDF(algorithm=hashes.SHA256(), length=32, salt=nonce+proof[:32],
                       info=b'dot-view-071').derive(self.key)
            box = AESGCM(key)
            if box.decrypt(bytes(12), proof[32:], None) or self.used or not self.alive():
                raise ValueError
            self.used = claimed = True  # no await between proof and claim
            async with rfb() as local:
                await asyncio.wait_for(initialize(local), 4)
                await self.stream(ws, local, box)
        except Exception:
            pass  # Never include a URL, key, input or raw protocol error in logs.
        finally:
            if claimed:
                self.closed.set()
            self.active.discard(ws)
            await ws.close(drain=False)
        return ws

    async def stream(self, ws, local, box):
        # Acknowledged frames bound buffering; encrypted polls detect a dropped
        # viewer even if an intermediary keeps the underlying socket alive.
        previous = None
        incoming, outgoing = 1, 0
        while self.alive():
            raw = await ws.receive_bytes(timeout=10)
            data = box.decrypt(struct.pack('!IQ', 0, incoming), raw, None)
            incoming += 1
            if not self.alive():
                return
            if data == bytes(9):
                frame = await asyncio.to_thread(screen)
                if not self.alive():
                    return
                payload = frame if previous != frame else b''
                previous = frame
                encrypted = box.encrypt(struct.pack('!IQ', 1, outgoing), payload, None)
                outgoing += 1
                await asyncio.wait_for(ws.send_bytes(encrypted), 6)
            else:
                await asyncio.get_running_loop().sock_sendall(local, event(data))

    async def close(self):
        self.closed.set()
        await asyncio.gather(*(ws.close(drain=False) for ws in list(self.active)), return_exceptions=True)


# No inherited user SSH config, agent, keys, shell commands or port forwards.
# Linux parent death signal also tears down the reverse tunnel on SIGKILL.
_EXEC = '''import ctypes,os,signal,sys
if ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0) or os.getppid()!=int(sys.argv[1]):sys.exit(1)
os.execv(sys.argv[2],sys.argv[2:])'''


@asynccontextmanager
async def relay(path, closed):
    proc = await asyncio.create_subprocess_exec(
        '/usr/bin/python3', '-IBS', '-c', _EXEC, str(os.getpid()), '/usr/bin/ssh',
        '-T', '-F', '/dev/null', '-oBatchMode=yes', '-oIdentityFile=none', '-oIdentityAgent=none',
        '-oPubkeyAuthentication=no', '-oPasswordAuthentication=no', '-oStrictHostKeyChecking=accept-new',
        '-oUserKnownHostsFile=' + str(path.parent/'host'), '-oGlobalKnownHostsFile=/dev/null',
        '-oExitOnForwardFailure=yes', '-oConnectTimeout=8', '-oServerAliveInterval=4',
        '-oServerAliveCountMax=2', '-R', '80:' + str(path), 'nokey@localhost.run',
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={'PATH':'/usr/bin:/bin', 'HOME':str(path.parent)}, limit=8192)
    assert proc.stdout is not None

    async def monitor():
        try:
            while await proc.stdout.read(4096):
                pass
        finally:
            closed.set()

    task = None
    try:
        for _ in range(128):
            line = await proc.stdout.readline()
            if not line:
                break
            found = re.search(r'https://(' + HOST + r')(?=[/\s\x1b]|$)', line.decode('ascii', 'ignore'))
            if found and found[1].split('.')[0] not in ('admin','www','docs'):
                task = asyncio.create_task(monitor())
                yield found[1]
                return
        raise ConnectionError
    finally:
        if proc.returncode is None:
            proc.kill()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await proc.communicate()


@asynccontextmanager
async def https_view(window):
    import base64
    runner = web.AppRunner(window.app, access_log=None, handler_cancellation=True, shutdown_timeout=1)
    trace = TraceConfig()
    async def refuse_redirect(*args):
        raise ConnectionError
    trace.on_request_redirect.append(refuse_redirect)
    async with ClientSession(timeout=ClientTimeout(total=8), trace_configs=[trace], trust_env=False) as client:
        expected = Path(__file__).with_name('viewer.html').read_bytes()
        async with client.get(CLIENT, allow_redirects=False) as response:
            if (response.status != 200 or response.content_type != 'text/html' or
                    await response.content.readexactly(len(expected)) != expected or await response.content.read(1)):
                raise ConnectionError
        await asyncio.to_thread(screen)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'view.sock'
            await runner.setup()
            try:
                await web.UnixSite(runner, str(path)).start()
                async with relay(path, window.closed) as host:
                    # Confirm WSS (including certificate and WS upgrade). This
                    # cannot authenticate/consume a link: no proof is sent.
                    async with client.ws_connect('wss://'+host+'/view', origin=ORIGIN) as ws:
                        if len(await ws.receive_bytes(timeout=4)) != 32:
                            raise ConnectionError
                    key = base64.urlsafe_b64encode(window.key).decode('ascii').rstrip('=')
                    yield CLIENT + '#' + host + ':' + key
            finally:
                await window.close()
                await runner.cleanup()
