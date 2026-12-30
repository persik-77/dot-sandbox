import asyncio, tempfile, unittest, os
import ntboot
from pathlib import Path
import binding as binding, performance as perf
from transport import Browser, TransportError
from test_binding import URL, HTML


@unittest.skipUnless(os.getenv('DOT_TEST_LOCAL_CHROME')=='1','local Chrome')
class Boundary(unittest.IsolatedAsyncioTestCase):
    async def test_native_dot_articles(self):
        import existing_browser
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(**ntboot.launch_browser(),headless=True,
                args=['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
            try:
                page=await browser.new_page()
                await page.route('**/*',lambda r:r.fulfill(content_type='text/html',body=HTML))
                await page.goto(URL)
                await page.evaluate("""()=>{
                  window.add=(id,person,text)=>{
                    let a=document.createElement('article');a.dataset.messageId=id;
                    a.dataset.dotQuoteAuthor=person;if(person==='dot')a.dataset.dotMessage='true';
                    let c=document.createElement('div');c.dataset.dotSelectableMessage='';c.textContent=text;
                    a.append(c,document.createElement('time'));a.lastChild.textContent='Yesterday';document.body.append(a);
                  };add('u','You','question');add('d','dot','previous answer');
                }""")
                handle,stamp=await existing_browser.capture(page)
                await page.evaluate("""()=>{add('a','You','prompt');add('b','dot','');
                  window.reply=document.body.lastChild;window.echo=reply.previousElementSibling;echo.hidden=true}""")
                self.assertTrue(await handle.evaluate("x=>x.reply('prompt')===null"))
                await page.evaluate('reply.remove()')
                self.assertTrue(await handle.evaluate("x=>x.reply('prompt')===null"))
                await page.evaluate("document.body.lastChild.hidden=false")
                self.assertTrue(await handle.evaluate("x=>x.reply('prompt')===null"))
                await page.evaluate("""()=>{const u=document.body.lastElementChild;
                  u.replaceWith(u.cloneNode(true));add('b','dot','');document.body.lastChild.firstChild.remove()}""")
                self.assertTrue(await handle.evaluate("x=>x.reply('prompt')===null"))
                await page.evaluate("""()=>{let e=document.createElement('div');e.dataset.dotSelectableMessage='';
                    e.innerText='safe';document.body.lastChild.prepend(e)}""")
                self.assertTrue(await handle.evaluate("x=>x.reply('prompt').innerText.includes('safe')"))
                next_handle,stamp2=await existing_browser.advance(page,handle,'prompt','safe')
                self.assertNotEqual(stamp,stamp2)
                self.assertEqual(stamp2,await next_handle.evaluate('x=>x.hash()'))
                with self.assertRaises(ValueError):
                    await existing_browser.advance(page,handle,'prompt','unobserved')
                self.assertFalse(await handle.evaluate("x=>x.reply('other')"))
                for mutation in ["a.dataset.dotQuoteAuthor='guest'", "a.removeAttribute('data-dot-message')",
                                 "a.dataset.messageId='a'", "a.dataset.messageAuthorRole='assistant'",
                                 "a.appendChild(a.firstChild.cloneNode(true))"]:
                    await page.evaluate("()=>{let a=document.querySelector('article:last-child');window.keep=a.cloneNode(true);"+mutation+"}")
                    with self.assertRaises(ValueError):await existing_browser.capture(page)
                    await page.evaluate('document.body.lastElementChild.replaceWith(keep)')
                await page.evaluate("document.querySelector('article').firstChild.textContent='foreign'")
                self.assertFalse(await handle.evaluate("x=>x.reply('prompt')"))
            finally:await browser.close()

    async def test_history(self):
        from playwright.async_api import async_playwright
        with tempfile.TemporaryDirectory() as tmp, self.subTest('isolated'):
            root=Path(tmp); profile=root/'profile';profile.mkdir(mode=0o700)
            state=root/'client';state.mkdir(mode=0o700)
            async with async_playwright() as pw:
                ctx=await pw.chromium.launch_persistent_context(str(profile),**ntboot.launch_browser(),headless=True,
                    args=['--remote-debugging-port=0','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
                try:
                    await ctx.route('**/*',lambda r:r.fulfill(content_type='text/html',body=HTML))
                    page=ctx.pages[0];await page.goto(URL)
                    await page.evaluate("""()=>{
                      window.push=(role,text)=>{let a=document.createElement('article');a.dataset.messageAuthorRole=role;a.dataset.messageId='m'+document.querySelectorAll('article').length;a.textContent=text;document.body.appendChild(a);};
                      push('user','private old');push('assistant','Bold|worker|not new|Eold');
                      document.querySelector('form button').onclick=()=>{
                        ++n;let e=document.querySelector('textarea');push('user',n===2?'foreign':e.value);e.value='';
                        push('assistant',n===1?'Bhello|worker|ok|Ehello':'Bwrong|worker|bad|Ewrong');};
                    }""")
                    def driver():
                        b=Browser();b.attach_path=profile;b.existing_pin=binding.digest(URL);return b
                    b=driver();await b.start(state)
                    try:
                        perf.bind_state(b,state)
                        with self.assertRaises(TransportError):
                            async for x in b.turn('payload','old',asyncio.Event()): self.fail(x)
                        self.assertEqual(await page.evaluate('n'),0)
                        self.assertEqual([x async for x in b.turn('payload','hello',asyncio.Event())],['worker|ok'])
                        self.assertNotIn('private old',(state/'existing-boundary').read_text())
                    finally:await b.close()
                    with self.assertRaises(ValueError):await BrowserWithProfile(profile).start(state)
                    await page.evaluate("push('user','other');push('assistant','other reply')")
                    with self.assertRaises(ValueError):await driver().start(state)
                    await page.evaluate('document.body.lastElementChild.remove();document.body.lastElementChild.remove()')
                    b=driver();await b.start(state)
                    try:
                        perf.bind_state(b,state)
                        with self.assertRaises(TransportError):
                            async for x in b.turn('second','wrong',asyncio.Event()): self.fail(x)
                        self.assertTrue((state/'verify-delivery').exists())
                        with self.assertRaises(TransportError):
                            async for x in b.turn('second','again',asyncio.Event()): self.fail(x)
                        self.assertEqual(await page.evaluate('n'),2)
                    finally:await b.close()
                    with self.assertRaises(ValueError):await driver().start(state)
                finally:await ctx.close()


def BrowserWithProfile(profile):
    b=Browser();b.attach_path=profile;return b