"""Synthetic TLS origins on loopback. Never contact an external tunnel."""
import asyncio
import ntboot
import base64
from contextlib import asynccontextmanager
import hashlib
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, TCPConnector, UnixConnector, WSServerHandshakeError, web
from aiohttp.abc import AbstractResolver

if importlib.util.find_spec('cryptography') is None:
    raise unittest.SkipTest('requires pinned cryptography; run in Provider env')
import login071 as login


class RelayHosts(unittest.TestCase):
    def test_free_relay(self):
        import re
        for host in ('test.lhr.life', 'test.app.lhr.life'):
            self.assertIsNotNone(re.fullmatch(login.HOST,host))
        for host in ('foo.bar.lhr.life','test.app.lhr.life.example','app.lhr.life:443'):
            self.assertIsNone(re.fullmatch(login.HOST,host))


class EncryptedLogin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        cert, key = folder/'cert.pem', folder/'key.pem'
        sp.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=fixture',
                '-addext','subjectAltName=DNS:persik-77.github.io,DNS:test.lhr.life,IP:127.0.0.1',
                '-keyout',key,'-out',cert],capture_output=True,check=True)
        pub = sp.check_output(['openssl','x509','-pubkey','-noout','-in',cert])
        self.pin = base64.b64encode(hashlib.sha256(sp.check_output(
            ['openssl','pkey','-pubin','-outform','der'], input=pub)).digest()).decode()
        self.trust = ssl.create_default_context(cafile=str(cert))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        self.traffic = []
        self.hits = []
        self.window = login.Window()
        self.viewer = Path(login.__file__).with_name('viewer071.html').read_bytes()
        async def page(req):
            self.hits.append(req.raw_path)
            return web.Response(body=self.viewer,content_type='text/html')
        self.path = folder/'local.sock'
        self.app = web.Application()
        self.app.router.add_get('/dot-sandbox/provider061/viewer071.html',page)
        self.app.router.add_get('/view',self.forward)
        self.runner = web.AppRunner(self.app,access_log=None,shutdown_timeout=1)
        await self.runner.setup()
        self.addAsyncCleanup(self.runner.cleanup)
        site = web.TCPSite(self.runner,'127.0.0.1',0,ssl_context=tls)
        await site.start()
        self.port = self.runner.addresses[0][1]
        self.base = 'https://127.0.0.1:'+str(self.port)
        self.client = ClientSession(connector=TCPConnector(ssl=self.trust))
        self.addAsyncCleanup(self.client.close)

    async def forward(self,req):
        self.hits.append(req.raw_path)
        if not self.path.exists():
            raise web.HTTPGone()
        async with ClientSession(connector=UnixConnector(path=str(self.path))) as client:
            try:
                back = await client.ws_connect('http://localhost/view',origin=req.headers['Origin'])
            except WSServerHandshakeError:
                raise web.HTTPForbidden()
            front = web.WebSocketResponse()
            await front.prepare(req)
            async def pump(src,dest):
                async for msg in src:
                    self.traffic.append(msg.data)
                    await dest.send_bytes(msg.data)
            tasks = [asyncio.create_task(pump(a,b)) for a,b in ((front,back),(back,front))]
            try:
                await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in tasks:t.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
                await back.close()
                await front.close()
        return front

    @asynccontextmanager
    async def local(self):
        runner = web.AppRunner(self.window.app,access_log=None,shutdown_timeout=1)
        await runner.setup()
        try:
            await web.UnixSite(runner,str(self.path)).start()
            yield
        finally:
            await self.window.close()
            await runner.cleanup()

    async def test_preview_origin_bad_proof_replay_expiry_no_api(self):
        async with self.local():
            for path in ('/health','/v1/models','/v1/chat/completions','/vnc.html'):
                async with ClientSession(connector=UnixConnector(path=str(self.path))) as c:
                    async with c.get('http://localhost'+path) as response:
                        self.assertEqual(response.status,404)
            url = self.base+'/view'
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect(url,origin='https://wrong.invalid')
            proof = os.urandom(48)
            salts = set()
            for _ in range(2):
                async with self.client.ws_connect(url,origin=login.ORIGIN) as ws:
                    salts.add(await ws.receive_bytes(timeout=2))
                    await ws.send_bytes(proof)
                    await ws.receive(timeout=2)
                    self.assertTrue(ws.closed)
            self.assertEqual(len(salts),2)
            self.assertFalse(self.window.used)
            self.window.expires = 0
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect(url,origin=login.ORIGIN)

    async def test_killing_owner_revokes_socket_and_parent_bound_child(self):
        # Use the actual PDEATHSIG trampoline, with a sleeping process in
        # place of ssh. It holds stdout, so EOF proves both processes exited.
        code = '''import asyncio, os, sys
sys.path.insert(0,sys.argv[1])
import login071 as login
async def run():
    window=login.Window()
    runner=login.web.AppRunner(window.app,access_log=None)
    await runner.setup()
    await login.web.UnixSite(runner,sys.argv[2]).start()
    p=await asyncio.create_subprocess_exec('/usr/bin/python3','-IBS','-c',login._EXEC,str(os.getpid()),
        sys.executable,'-IBS','-c','import time; print("ready",flush=True);time.sleep(20)')
    await p.wait()
asyncio.run(run())'''
        p = await asyncio.create_subprocess_exec(sys.executable,'-IB','-c',code,
            str(Path(login.__file__).parent),str(self.path),stdout=sp.PIPE)
        try:
            self.assertEqual(await asyncio.wait_for(p.stdout.readline(),4),b'ready\n')
            async with ClientSession(connector=UnixConnector(path=str(self.path))) as c:
                async with c.ws_connect('http://localhost/view',origin=login.ORIGIN) as ws:
                    self.assertEqual(len(await ws.receive_bytes(timeout=2)),32)
                    p.kill()
                    await ws.receive(timeout=3)
                    self.assertTrue(ws.closed)
                with self.assertRaises(OSError):
                    await c.ws_connect('http://localhost/view',origin=login.ORIGIN)
            self.assertEqual(await asyncio.wait_for(p.stdout.read(),3),b'')
        finally:
            if p.returncode is None:p.kill()
            await p.wait()

    @unittest.skipUnless(os.getenv('DOT_TEST_PRIVATE_XVFB')=='1', 'only on a test-only private Xvfb')
    async def test_repeat_valid_encrypted_record_revokes_viewer(self):
        async with self.local():
            async with self.client.ws_connect(self.base+'/view',origin=login.ORIGIN) as ws:
                challenge = await ws.receive_bytes(timeout=2)
                salt = os.urandom(32)
                key = login.HKDF(algorithm=login.hashes.SHA256(), length=32, salt=challenge+salt,
                                 info=b'dot-view-071').derive(self.window.key)
                box = login.AESGCM(key)
                await ws.send_bytes(salt+box.encrypt(bytes(12),b'',None))
                poll = box.encrypt(bytes(11)+b'\1',bytes(9),None)
                await ws.send_bytes(poll)
                encrypted = await ws.receive_bytes(timeout=4)
                self.assertTrue(box.decrypt(b'\x00\x00\x00\x01'+bytes(8),encrypted,None).startswith(b'\xff\xd8'))
                await ws.send_bytes(poll)
                await ws.receive(timeout=3)
                self.assertTrue(ws.closed)
                self.assertTrue(self.window.closed.is_set())

    @unittest.skipUnless(os.getenv('DOT_TEST_PRIVATE_XVFB')=='1', 'only on a test-only private Xvfb')
    async def test_browser_tls_via_recording_relay(self):
        from playwright.async_api import async_playwright
        @asynccontextmanager
        async def tunnel(path,closed):
            self.path = path
            yield 'test.lhr.life'
        class Resolver(AbstractResolver):
            async def resolve(_,host,port=0,family=0):
                assert host in ('persik-77.github.io','test.lhr.life')
                return [{'hostname':host, 'host':'127.0.0.1', 'port':self.port, 'family':socket.AF_INET, 'proto':0, 'flags':0}]
            async def close(_):pass
        def session(**kw):
            return ClientSession(connector=TCPConnector(resolver=Resolver(),ssl=self.trust),**kw)
        rules = 'MAP persik-77.github.io 127.0.0.1:%s,MAP test.lhr.life 127.0.0.1:%s,MAP * ~NOTFOUND' % (self.port,self.port)
        async with async_playwright() as pw:
            args = ['--host-resolver-rules='+rules,'--disable-background-networking','--no-proxy-server',
                    '--ignore-certificate-errors-spki-list='+self.pin]
            view = await pw.chromium.launch(**ntboot.launch_browser(),headless=True,args=args)
            remote = await pw.chromium.launch(**ntboot.launch_browser(),headless=False,args=args)
            page = await remote.new_page()
            await page.set_content('<input autofocus><div style="height:3000px;background:#158812"></div>')
            client = await view.new_page(viewport={'width':390,'height':844},has_touch=True)
            errors = []
            client.on('pageerror',lambda e: errors.append(type(e).__name__))
            with patch.object(login,'relay',tunnel),patch.object(login,'ClientSession',session):
                async with login.https_view(self.window) as link:
                    self.assertTrue(__import__('re').fullmatch(login.LINK,link))
                    await client.goto(link,timeout=5000)
                    self.assertFalse(self.window.used)
                    self.assertFalse(await client.evaluate('location.hash'))
                    await client.tap('#start',timeout=3000)
                    await client.locator('canvas').wait_for(timeout=6000)
                    self.assertTrue(self.window.used)
                    self.assertTrue(await client.evaluate('''() => document.querySelector('canvas').getContext('2d').getImageData(500,500,1,1).data[1]>75'''))
                    await client.tap('input')
                    await client.keyboard.type('aB3!')
                    await page.wait_for_function('document.querySelector("input").value === "aB3!"',timeout=4000)
                    await client.locator('canvas').hover()
                    await client.mouse.wheel(0,200)
                    await page.wait_for_function('window.scrollY>0',timeout=4000)
                    with self.assertRaises(WSServerHandshakeError):
                        await self.client.ws_connect(self.base+'/view',origin=login.ORIGIN)
                    self.assertFalse(errors)
                    self.assertFalse(any(b'aB3!' in m or b'JFIF' in m or self.window.key in m for m in self.traffic))
                    self.assertTrue(all('#' not in h and '?' not in h for h in self.hits))
                    await client.tap('#exit')
                    await asyncio.wait_for(self.window.closed.wait(),3)
                self.assertFalse(self.path.exists())
                with self.assertRaises(WSServerHandshakeError):
                    await self.client.ws_connect(self.base+'/view',origin=login.ORIGIN)
            await view.close()
            await remote.close()
