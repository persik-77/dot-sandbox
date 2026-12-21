"""Run with DOT_TEST_LOCAL_CHROME=1; all navigations intercepted."""
import asyncio
import ntboot
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import binding071 as binding
import performance070 as perf
from transport import Browser, TransportError

URL = 'https://chatgpt.com/dots/fixture'
HTML = '''<button data-testid=profile-button>Profile</button>
<form><textarea></textarea><button type=button data-testid=send-button>Send</button></form>
<script>window.n=0;document.querySelector('form button').onclick=()=>{
  ++n; document.querySelector('textarea').value='';
  document.body.insertAdjacentHTML('beforeend','<article data-message-author-role=assistant>B'+'hello|worker|ok|Ehello</article>');
}</script>'''


class Pins(unittest.TestCase):
    def test_exact_parent(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for url in (URL+'?private', URL+'#wrong', URL+'/../other', 'https://chatgpt.com/dots/', 'http://chatgpt.com/dots/x'):
            with self.assertRaises(ValueError):
                binding.remember(root, url)
        binding.remember(root, URL)
        self.assertEqual((root/'browser-target071').stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            binding.remember(root, URL+'other')
        (root/'transport-target').symlink_to(root/'browser-target071')
        with self.assertRaises(OSError):
            binding.saved(root)


@unittest.skipUnless(os.getenv('DOT_TEST_LOCAL_CHROME') == '1', 'opt-in offline Chrome')
class Pairing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pw = await self.enterAsyncContext(async_playwright())
        browser = await pw.chromium.launch(**ntboot.launch_browser(),headless=not bool(os.getenv('DISPLAY')),
            args=['--host-resolver-rules=MAP * ~NOTFOUND','--disable-background-networking'])
        self.addAsyncCleanup(browser.close)
        self.driver = Browser()
        self.ctx = self.driver.context = await browser.new_context(service_workers='block')
        await self.ctx.route('**/*',lambda r:r.fulfill(content_type='text/html',body=HTML))
        self.page = await self.ctx.new_page()
        await self.page.goto(URL)

    async def test_stock_greeting(self):
        p = self.page
        await p.goto('https://chatgpt.com/dots/'+'a'*64+'~'+'b'*32)
        await p.locator('[data-testid=profile-button]').evaluate('(e,s)=>e.outerHTML=s', '<button aria-label="Open profile menu" aria-haspopup="menu">Profile</button><div data-message-id="a" data-content-search-unit-key>Dots is in preview and can make mistakes. Check key details before letting your dot take actions. Control which apps your dot can access proactively in settings.</div><article data-message-id data-dot-message="true"><div>dot</div><p data-message-id data-markdown-copy-link-urls>Hi! I\'m your dot, an AI assistant. I can spot ways to help before you ask and learn to get work done your way.</p></article><article data-message-id data-dot-message="true"><div>dot</div><p data-message-id data-markdown-copy-link-urls>Want to give me a name?</p></article><article data-message-id data-dot-message="true"><div>dot</div><p data-message-id data-markdown-copy-link-urls>I’ll start looking for ways to help. Anything top of mind?</p></article>')
        await binding.discover(self.driver,self.home,timeout=3)
        self.assertTrue(self.driver.available())
        await p.locator('form button').evaluate('e=>{e.removeAttribute("data-testid");e.setAttribute("aria-label","Send")}')
        self.assertEqual(await p.locator(self.driver.send_selector).count(),1)
        await p.fill('textarea','draft')
        await self.driver.probe()
        self.assertFalse(self.driver.available())
        await p.fill('textarea','')
        await p.locator('article p').last.evaluate("e=>e.textContent+='other'")
        await self.driver.probe()
        self.assertFalse(self.driver.available())

    async def test_long_spaced(self):
        d = await self.background()
        await self.page.locator('textarea').evaluate("e=>e.outerHTML='<div contenteditable=true></div>'")
        await self.page.evaluate("()=>{document.querySelector('form button').onclick=()=>{++n}}")
        import server,json
        content='Start https://example.com/doc test.xyz '+('a  b '*2000)+'end'
        messages=[dict(role='user',content=content)]
        prompt=server.prompt({},(messages,[],None,'gpt-6.2-astra','ultra'),'hello',None,checked=([],False))[0]
        self.assertEqual(json.loads(prompt[prompt.index('{'):])['messages'],messages)
        self.assertNotIn('https://',prompt)
        self.assertNotIn('test.xyz',prompt)
        await self.page.bring_to_front()
        await d._submit(prompt, None, asyncio.Event(), 'hello')
        self.assertEqual(await self.page.evaluate('n'),1)
        self.assertEqual(await self.page.locator('[contenteditable=true]').inner_text(),prompt)

    async def test_no_enter_foreign_and_ambiguous(self):
        p = self.page
        other = await self.ctx.new_page()
        await other.goto(URL+'-other')
        await other.fill('textarea','foreign')
        with patch('builtins.input',side_effect=AssertionError):
            await self.reject()
            self.assertEqual(await other.input_value('textarea'),'foreign')
            await other.close()
            await p.evaluate("document.body.insertAdjacentHTML('beforeend','<article>old</article>')")
            await self.reject()
            await p.reload()
            await p.fill('textarea',' ')
            await self.reject()
            await p.fill('textarea','')
            await p.evaluate("document.querySelector('[data-testid=profile-button]').remove()")
            await self.reject()
            await p.reload()
            await binding.discover(self.driver,self.home,timeout=4)
        self.assertEqual(binding.saved(self.home),(URL,None))
        self.assertEqual(await p.evaluate('n'),0)

    async def reject(self):
        with self.assertRaises(TimeoutError):
            await binding.discover(self.driver,self.home,timeout=1.35)
        self.assertFalse((self.home/'browser-target071').exists())

    async def background(self):
        d = self.driver
        await binding.discover(d,self.home,timeout=4)
        perf.bind_state(d,self.home)
        cdp = await self.ctx.new_cdp_session(self.page)
        await cdp.send('Emulation.setFocusEmulationEnabled',{'enabled':False})
        other = await self.ctx.new_page()
        await other.bring_to_front()
        await self.page.wait_for_function('!document.hasFocus()',polling=50,timeout=2500)
        await d.probe()
        self.assertTrue(d.available())
        return d

    async def test_background_lost_ack(self):
        d = await self.background()
        evaluate = self.page.evaluate
        async def lost(script,*args,**kwargs):
            value = await evaluate(script,*args,**kwargs)
            if 'button.click()' in script:
                raise ConnectionError
            return value
        with patch.object(self.page,'evaluate',lost):
            self.assertEqual([x async for x in d.turn('payload','hello',asyncio.Event())],['worker|ok'])
        self.assertEqual(await evaluate('n'),1)
        self.assertFalse(await evaluate('document.hasFocus()'))
        self.assertFalse(perf.stats(d).pending)
        self.assertEqual(binding.saved(self.home),(URL,perf.fingerprint(d)))
        await binding.discover(d,self.home,timeout=4)  # pinned, now has history
        await self.page.evaluate("history.pushState({},'', '/dots/unrelated')")
        with self.assertRaises(TransportError):
            await anext(d.turn('payload','another',asyncio.Event()))
        self.assertEqual(await evaluate('n'),1)

    async def test_replacement_at_fill_and_before_click(self):
        d = await self.background()
        evaluate = self.page.evaluate
        async def swapped(script,*args,**kwargs):
            if marker in script:
                await evaluate("document.querySelector('textarea').value='owner'")
            return await evaluate(script,*args,**kwargs)
        for marker in ('const safe=', 'button.click()'):
            with patch.object(self.page,'evaluate',swapped), self.assertRaises(TransportError):
                await anext(d.turn('payload','tag'+str(len(marker)),asyncio.Event()))
            self.assertEqual(await self.page.input_value('textarea'),'owner')
            self.assertEqual(await evaluate('n'),0)
            await evaluate("document.querySelector('textarea').value=''")
        self.assertTrue((self.home/'verify-delivery').exists())
        restarted = Browser()
        restarted.url = URL
        perf.bind_state(restarted,self.home)
        with self.assertRaises(TransportError):
            await anext(restarted.turn('payload','new',asyncio.Event()))

    async def test_hidden_rich_composer_and_late_history(self):
        await self.page.evaluate('''() => {
            document.querySelector('textarea').outerHTML='<div contenteditable="true"><p><br></p></div>';
            document.querySelector('form button').onclick=()=>{
                ++n;
                const a=document.createElement('article'); a.textContent='Bhello|worker|ok|Ehello';
                document.body.append(a);
            }
        }''')
        d = await self.background()
        await self.page.evaluate("document.body.insertAdjacentHTML('beforeend','<article>late history</article>')")
        with self.assertRaises(TransportError):
            await anext(d.turn('payload','foreign',asyncio.Event()))
        await self.page.evaluate("document.querySelector('article').remove();document.querySelector('p').innerHTML='<img>'")
        with self.assertRaises(TransportError):
            await anext(d.turn('payload','rich',asyncio.Event()))
        self.assertEqual(await self.page.locator('img').count(),1)
        await self.page.evaluate("document.querySelector('p').innerHTML='<br>'")
        self.assertEqual([x async for x in d.turn('payload','hello',asyncio.Event())],['worker|ok'])
        self.assertEqual(await self.page.evaluate('n'),1)
        self.assertFalse(await self.page.evaluate('document.hasFocus()'))
