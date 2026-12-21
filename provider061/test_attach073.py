import asyncio, tempfile, unittest, os
import ntboot
from pathlib import Path
from attach073 import Lease

class Attach(unittest.TestCase):
    def test_refusals(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); f=p/'DevToolsActivePort'
            for s in ('1234\nws://remote','0\n/devtools/browser/abcd','1234\n/devtools/browser/../page','1234\n/devtools/browser/abc\n1'):
                f.write_text(s)
                with self.assertRaises((ValueError,OSError)): Lease(p)
            f.unlink();f.symlink_to('/dev/null')
            with self.assertRaises((ValueError,OSError)): Lease(p)
            with self.assertRaises((ValueError,OSError)): Lease(Path('.'))

    def test_exclusive(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'profile'
            ntboot.private_dir(p)
            (p/'DevToolsActivePort').write_text('12345\n/devtools/browser/12345678-2222-4444-9999-123456789012')
            a=Lease(p)
            try:
                with self.assertRaises(OSError): Lease(p)
                with self.assertRaises((ValueError,OSError)): a.endpoint()
            finally: a.close()

@unittest.skipUnless(os.getenv('DOT_TEST_LOCAL_CHROME')=='1','isolated local Chrome required')
class RealChrome(unittest.IsolatedAsyncioTestCase):
    async def test_detach_restart_and_pin(self):
        from playwright.async_api import async_playwright
        from test_binding071 import URL, HTML
        import performance070 as perf
        from transport import Browser
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);profile=root/'chrome';profile.mkdir(mode=0o700)
            state=root/'client';state.mkdir(mode=0o700)
            async with async_playwright() as pw:
                ctx=await pw.chromium.launch_persistent_context(str(profile),**ntboot.launch_browser(),headless=True,
                    args=['--remote-debugging-port=0','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
                try:
                    await ctx.route('**/*',lambda r:r.fulfill(content_type='text/html',body=HTML))
                    page=ctx.pages[0];await page.goto(URL)
                    for i in range(2):
                        b=Browser();b.attach_path=profile
                        await b.start(state)
                        try:
                            perf.bind_state(b,state)
                            self.assertTrue(b.available())
                            self.assertTrue(b.supports_images)
                            if i==0:
                                await page.evaluate('window.sentinel=517')
                                with self.assertRaises(OSError): Lease(profile)
                            else:
                                self.assertEqual(await page.evaluate('sentinel'),517)
                                await page.fill('textarea','draft');await b.probe()
                                self.assertFalse(b.available());self.assertEqual(await page.input_value('textarea'),'draft')
                                await page.fill('textarea','');await b.probe()
                                self.assertTrue(b.available())
                                await b.peer.close()
                                await asyncio.sleep(.1)
                                await asyncio.wait_for(b.recovery,10)
                                self.assertTrue(b.available())
                                self.assertEqual(await page.evaluate('sentinel'),517)
                                other=await ctx.new_page();await other.goto(URL+'2');await asyncio.sleep(.2)
                                self.assertFalse(b.matches());await other.close()
                                await asyncio.sleep(.1)
                                await page.evaluate("""() => {
                                    document.querySelector('form button').onclick=()=>{
                                        ++window.n;document.querySelector('textarea').value='';
                                        let a=document.createElement('article');a.dataset.messageAuthorRole='assistant';
                                        a.textContent='Bhello|worker|first';document.body.appendChild(a);
                                        window.finish=()=>{a.textContent+=' second|Ehello'};
                                    };
                                }""")
                                source=b.turn('payload','hello',asyncio.Event())
                                self.assertEqual(await asyncio.wait_for(anext(source),6),'worker|first')
                                self.assertFalse(b.terminal)
                                await page.evaluate('finish()')
                                self.assertEqual([x async for x in source],['worker|first second'])
                        finally:await b.close()
                        self.assertFalse(page.is_closed())
                        self.assertEqual(await page.evaluate('n'),i)
                    import sys, subprocess, json, http.client
                    env=dict(os.environ,DOT_HOME=str(state),DOT_PORT='18779')
                    (state/'owner').write_text('dot061');(state/'owner').chmod(0o600)
                    import secrets
                    key=secrets.token_hex(32);(state/'key').write_text(key);(state/'key').chmod(0o600)
                    def health():
                        with subprocess.Popen([sys.executable,'-IB',str(Path(__file__).with_name('manage.py')),
                              'serve','--attach',str(profile)],env=env,stdout=subprocess.DEVNULL) as child:
                            try:
                                import time
                                for _ in range(60):
                                    if child.poll() is not None:raise AssertionError('provider exited')
                                    c=http.client.HTTPConnection('127.0.0.1',18779,timeout=4)
                                    try:
                                        c.request('GET','/health',headers={'Authorization':'Bearer '+key})
                                        return json.loads(c.getresponse().read())
                                    except ConnectionRefusedError:time.sleep(.15)
                                    finally:c.close()
                                raise TimeoutError
                            finally:child.terminate()
                    for _ in range(2):
                        report=await asyncio.to_thread(health)
                        self.assertTrue(report['ready'] and report['benchmark073'] and report['image_transport'])
                        self.assertEqual(await page.evaluate('sentinel'),517)
                        self.assertEqual(await page.evaluate('n'),1)
                finally:await ctx.close()
