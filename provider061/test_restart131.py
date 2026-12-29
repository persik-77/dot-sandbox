import asyncio, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

@unittest.skipUnless(sys.platform=='linux' and os.getenv('DOT_TEST_LOCAL_CHROME')=='1','local Linux Chrome required')
class Restart(unittest.IsolatedAsyncioTestCase):
    async def test_restart_pinned_profile(self):
        from playwright.async_api import async_playwright
        from test_binding071 import URL, HTML
        import performance070 as perf
        from transport import Browser
        import ntboot
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,DOT_REATTACH_PROFILE='1'):
            profile=Path(tmp)/'chrome';profile.mkdir(mode=0o700)
            state=Path(tmp)/'client';state.mkdir(mode=0o700)
            async with async_playwright() as pw:
                async def launch():
                    ctx=await pw.chromium.launch_persistent_context(str(profile),**ntboot.launch_browser(),headless=True,
                        args=['--remote-debugging-port=0','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
                    await ctx.route('**/*',lambda r:r.fulfill(content_type='text/html',body=HTML))
                    await ctx.pages[0].goto(URL)
                    return ctx
                ctx=await launch();b=Browser();b.attach_path=profile
                try:
                    await b.start(state);perf.bind_state(b,state);self.assertTrue(b.available());peer=b.peer
                    from playwright.async_api import Error
                    cdp=await ctx.new_cdp_session(ctx.pages[0])
                    try:await asyncio.wait_for(cdp.send('Browser.crash'),5)
                    except (Error,TimeoutError):pass
                    async with asyncio.timeout(8):
                        while peer.is_connected():await asyncio.sleep(.1)
                    ctx=await launch()
                    async with asyncio.timeout(32):
                        while b.peer is peer or not b.available():await asyncio.sleep(.2)
                    self.assertEqual(b.page.url,URL)
                    (profile/'Profile 2').mkdir()
                    with self.assertRaises(ValueError):b.lease._binary()
                    self.assertEqual(await b.page.input_value('textarea'),'')
                finally:
                    await b.close();await ctx.close()
