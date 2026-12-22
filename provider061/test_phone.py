import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp.test_utils import TestClient, TestServer
from provider061.phone import Phone

@unittest.skipUnless(Path('/usr/share/novnc/vnc.html').is_file(), 'Linux noVNC viewer required')
class Access(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p = Phone()
        self.p.origin = 'https://test.trycloudflare.com'
        self.h = {'Host':self.p.origin[8:], 'Origin':self.p.origin, 'X-Forwarded-Proto':'https'}
        self.c = TestClient(TestServer(self.p.app))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)

    async def unlock(self, code, **changes):
        return await self.c.post('/unlock',data=code, headers={**self.h, **changes})

    async def test_access(self):
        self.assertEqual((await self.c.get('/vnc.html',headers=self.h)).status,403)
        self.assertEqual((await self.unlock(self.p.code, Origin='https://bad.example')).status,403)
        self.assertEqual((await self.unlock(self.p.code, Host='localhost')).status,403)
        self.assertEqual((await self.unlock(self.p.code)).status,204)
        self.assertEqual((await self.unlock(self.p.code)).status,403)
        h=dict(self.h,Cookie='__Host-dot='+self.p.session)
        for _ in range(2):
            self.assertEqual((await self.c.get('/vnc.html',headers=h)).status,200)
        self.p.expires=0
        self.assertEqual((await self.c.get('/vnc.html',headers=h)).status,403)

    async def test_lock(self):
        for _ in range(5):
            self.assertEqual((await self.unlock('invalid')).status,403)
        self.assertTrue(self.p.closed.is_set())
        self.assertEqual((await self.unlock(self.p.code)).status,403)
