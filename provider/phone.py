"""Short-lived Linux login, never a proxy to the Provider or DevTools."""
import asyncio
from contextlib import asynccontextmanager
import os
import re
import secrets
import socket
import tempfile
import time
from aiohttp import web, WSMsgType
from .provider_display import rfb

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Dot · Private Chrome</title><style>body{background:#12151d;color:white;font:18px system-ui;margin:12vh auto;width:min(88%,380px)}input,button{box-sizing:border-box;font:inherit;width:100%;padding:14px;border:0;border-radius:10px;margin:6px 0}button{background:#95e6ce}</style>
<h2>Open private Chrome</h2>Enter the one-time code from your VPS terminal. Never enter your ChatGPT password here.
<form><input aria-label="Access code" inputmode=numeric autocomplete=off required maxlength=10><button>Connect</button></form><p></p>
<script>document.forms[0].onsubmit=async e=>{e.preventDefault();const i=document.querySelector('input'),p=document.querySelector('p');try{let r=await fetch('/unlock',{method:'POST',body:i.value.trim()});i.value='';if(r.ok)location.replace('/vnc.html#autoconnect=1&resize=scale&path=screen&reconnect=1');else p.textContent='Incorrect code or link expired.'}catch{p.textContent='Connection lost. Reopen this link.'}}</script>"""

class Phone:
    def __init__(self):
        self.origin = ''
        self.code = f'{secrets.randbelow(10**10):010d}'
        self.session = secrets.token_urlsafe(32)
        self.used = False
        self.attempts = 0
        self.active = None
        self.closed = asyncio.Event()
        self.expires = time.monotonic()+900
        self.app = web.Application(middlewares=[self.guard], client_max_size=128)
        self.app.router.add_get('/', self.page)
        self.app.router.add_post('/unlock', self.unlock)
        self.app.router.add_get('/screen', self.view)
        self.app.router.add_static('/', '/usr/share/novnc/', follow_symlinks=False)
        self.app.on_response_prepare.append(self.headers)

    async def headers(self, req, response):
        response.headers.update({'Cache-Control':'private, no-store', 'Referrer-Policy':'no-referrer',
            'X-Frame-Options':'DENY', 'Content-Security-Policy':"default-src 'self'; connect-src 'self' wss://" + self.origin[8:] + "; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})

    def live(self):
        return not self.closed.is_set() and time.monotonic() < self.expires

    def paired(self, req):
        return self.used and secrets.compare_digest(req.cookies.get('__Host-dot','').encode(), self.session.encode())

    @web.middleware
    async def guard(self, req, handler):
        if (not self.live() or not self.origin or req.headers.getall('Host',[]) != [self.origin[8:]]
                or req.headers.getall('X-Forwarded-Proto',[]) != ['https'] or req.query_string):
            raise web.HTTPForbidden()
        if req.path in ('/unlock','/screen') and req.headers.getall('Origin',[]) != [self.origin]:
            raise web.HTTPForbidden()
        if req.path not in ('/', '/unlock') and not self.paired(req):
            raise web.HTTPForbidden()
        return await handler(req)

    async def page(self, req):
        if self.paired(req):
            raise web.HTTPFound('/vnc.html#autoconnect=1&resize=scale&path=screen&reconnect=1')
        return web.Response(text=PAGE,content_type='text/html')

    async def unlock(self, req):
        raw = await req.read()
        if self.used or not self.live():
            raise web.HTTPForbidden()
        if not secrets.compare_digest(self.code.encode(),raw):
            self.attempts += 1
            if self.attempts >= 5:
                self.closed.set()
            raise web.HTTPForbidden()
        self.used = True
        response = web.Response(status=204)
        response.set_cookie('__Host-dot',self.session,secure=True,httponly=True,samesite='Lax',path='/',max_age=900)
        return response

    async def view(self, req):
        ws = web.WebSocketResponse(protocols=('binary',), compress=False, max_msg_size=1048576, timeout=1, heartbeat=10)
        if self.active or not ws.can_prepare(req).ok:
            raise web.HTTPForbidden()
        self.active = ws
        try:
            await ws.prepare(req)
            loop = asyncio.get_running_loop()
            async with rfb() as local:
                async def send():
                    while chunk := await loop.sock_recv(local,65536):
                        await ws.send_bytes(chunk)
                async def receive():
                    async for msg in ws:
                        if msg.type != WSMsgType.BINARY or not self.live():
                            break
                        await loop.sock_sendall(local,msg.data)
                tasks=[asyncio.create_task(fn()) for fn in (send,receive)]
                try:
                    await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
        finally:
            self.active = None
            await ws.close()
        return ws

@asynccontextmanager
async def quick(window):
    runner = web.AppRunner(window.app, access_log=None, handler_cancellation=True, shutdown_timeout=2)
    await runner.setup()
    proc = task = None
    async def monitor():
        while await proc.stderr.readline():
            pass
        window.closed.set()
    try:
        listener = socket.create_server(('127.0.0.1',0))
        await web.SockSite(runner,listener).start()
        with tempfile.TemporaryDirectory() as home:
            try:
                binary = '/usr/local/bin/cloudflared' if os.path.isfile('/usr/local/bin/cloudflared') else '/usr/bin/cloudflared'
                proc = await asyncio.create_subprocess_exec(binary,'tunnel','--no-autoupdate',
                    '--metrics','127.0.0.1:0','--protocol','http2','--url','http://127.0.0.1:'+str(listener.getsockname()[1]),
                    cwd=home,env={'HOME':home,'PATH':'/usr/bin:/bin'},stdin=-3,stdout=-3,stderr=-1)
                while line := await proc.stderr.readline():
                    match = re.search(rb'https://[a-z0-9-]{1,63}\.trycloudflare\.com(?=\s|$)',line)
                    if match:
                        window.origin = match[0].decode()
                    if window.origin and b'Registered tunnel connection' in line:
                        break
                else:
                    raise RuntimeError('Quick Tunnel unavailable')
                task = asyncio.create_task(monitor())
                yield window.origin+' '+window.code
            finally:
                window.closed.set()
                if proc and proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
                if task:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
    finally:
        if window.active:
            await window.active.close(drain=False)
        await runner.cleanup()
