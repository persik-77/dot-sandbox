"""Opt-in real Chromium on intercepted, synthetic DOM only. Run under heavy.lock."""
import asyncio
import ntboot
import os
import sys
import types
import unittest
from unittest.mock import patch

from transport import Browser, TransportError


if os.environ.get('DOT_TEST_LOCAL_CHROME') == '1':
    from playwright.async_api import async_playwright
    import performance070 as perf

    class LocalChrome(unittest.IsolatedAsyncioTestCase):
        async def asyncSetUp(self):
            p = await async_playwright().start()
            self.addAsyncCleanup(p.stop)
            browser = await p.chromium.launch(**ntboot.launch_browser(), headless=True,
                args=['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
            self.addAsyncCleanup(browser.close)
            d = self.driver = Browser()
            self.page = d.page = await browser.new_page(service_workers='block')
            d.url = 'https://chatgpt.com/dots/offline-fixture'
            await self.page.route('**/*', lambda route: route.fulfill(content_type='text/html', body='''
                <div data-testid="composer"><textarea></textarea><button data-testid="send-button"
                onclick="window.n++;document.querySelector('textarea').value=''">Send</button></div>
                <article data-message-author-role="assistant"></article><footer>PRIVATE</footer>
                <script>window.n=0</script>'''))
            await self.page.goto(d.url)
            await self.page.bring_to_front()
            self.cancel = asyncio.Event()

        async def render(self, value):
            await self.page.evaluate('(s)=>document.querySelector("article").innerText=s', value)

        async def test_unscoped_textarea_never_sent(self):
            await self.page.evaluate('''() => {
                const wrapper=document.querySelector('[data-testid=composer]');
                wrapper.replaceWith(...wrapper.children);
            }''')
            with self.assertRaisesRegex(TransportError,'submit guard failed'):
                await self.driver._submit('fixture',None,self.cancel,'t')
            self.assertEqual(await self.page.evaluate('window.n'),0)

        async def test_observed_prefixes_before_final_and_no_footer(self):
            d = self.driver
            stream = d.turn('fixture', 't', self.cancel)
            task = asyncio.create_task(anext(stream))
            await self.page.wait_for_function('window.n===1',timeout=2000)
            text = 'first'
            await self.render('Bt|worker|'+text)
            self.assertEqual(await asyncio.wait_for(task,2), 'worker|first')
            for part in ('Δ'*4096, '\n🌊', ' end'):
                text += part
                await self.render('Bt|worker|'+text+'|E')
                self.assertEqual(await asyncio.wait_for(anext(stream),2), 'worker|'+text)
            await self.render('Bt|worker|'+text+'|Et')
            self.assertEqual([s async for s in stream], [])
            self.assertEqual(perf.health(d)['streaming'], 'incremental')
            self.assertEqual(await self.page.evaluate('window.n'),1)

        async def test_attachment_before_send_and_recheck(self):
            async def attach(page, images):
                self.assertEqual(images,[{'buffer':b'fixture'}])
                self.assertEqual(await page.evaluate('window.n'),0)
                await page.evaluate("history.pushState({},'', '/dots/other')")
            with patch.dict(sys.modules, vision070=types.SimpleNamespace(attach=attach)):
                with self.assertRaises(TransportError):
                    await anext(self.driver.turn('fixture','t',self.cancel,images=[{'buffer':b'fixture'}]))
            self.assertEqual(await self.page.evaluate('window.n'),0)

        async def test_reload_read_only_and_duplicates(self):
            d = self.driver
            stream = d.turn('fixture', 't', self.cancel)
            task = asyncio.create_task(anext(stream))
            await self.page.wait_for_function('window.n===1',timeout=2000)
            await self.render('Bt|worker|part')
            self.assertEqual(await asyncio.wait_for(task,2),'worker|part')
            task = asyncio.create_task(anext(stream))
            await asyncio.sleep(.05)
            await self.page.reload()
            await self.render('Bt|worker|part two|Et')
            self.assertEqual(await asyncio.wait_for(task,3),'worker|part two')
            self.assertEqual([s async for s in stream], [])
            self.assertEqual(await self.page.evaluate('window.n'),0)

        async def test_preflight_once_and_ack_lost_no_resubmit(self):
            d = self.driver
            guard = d.guard
            calls = 0
            async def transient():
                nonlocal calls
                calls += 1
                if calls==1:raise ConnectionError('preflight interrupted')
                await guard()
            evaluate = self.page.evaluate
            async def lost_ack(script,*args,**kwargs):
                result = await evaluate(script,*args,**kwargs)
                if 'button.click()' in script:raise ConnectionError('no acknowledgement')
                return result
            with patch.object(d,'guard',transient), patch.object(self.page,'evaluate',lost_ack):
                stream = d.turn('fixture','t',self.cancel)
                task = asyncio.create_task(anext(stream))
                await self.page.wait_for_function('window.n===1',timeout=2000)
                await self.render('Bt|worker|recovered|Et')
                self.assertEqual(await asyncio.wait_for(task,2),'worker|recovered')
                self.assertEqual([s async for s in stream], [])
                self.assertIsNone(d.submitted_at)
                self.assertEqual(await self.page.evaluate('window.n'),1)
                self.assertFalse(perf.stats(d).pending)

        async def test_cancel_after_click_preserves_uncertainty(self):
            d = self.driver
            stream = d.turn('fixture','t',self.cancel)
            task = asyncio.create_task(anext(stream))
            await self.page.wait_for_function('window.n===1',timeout=2000)
            self.cancel.set()
            await self.render('Bt|worker|late|Et')
            with self.assertRaises(TransportError):await asyncio.wait_for(task,2)
            self.assertEqual(perf.health(d)['last_error'],'cancelled_locally')
            self.assertTrue(perf.health(d)['pending_verification'])
            with self.assertRaises(TransportError):
                await anext(d.turn('fixture','x',asyncio.Event()))
            self.assertEqual(await self.page.evaluate('window.n'),1)

        async def test_image_success_then_new_text_turn(self):
            d = self.driver
            seen = []
            async def attach(page,images):
                self.assertEqual(page.url,d.url)
                self.assertEqual(await page.evaluate('window.n'),0)
                seen.extend(images)
            with patch.dict(sys.modules, vision070=types.SimpleNamespace(attach=attach)):
                for n,tag in enumerate(('img','next'),start=1):
                    opts = {'images':[{'buffer':b'fixture'}]} if n==1 else {}
                    stream = d.turn('fixture',tag,self.cancel,**opts)
                    task = asyncio.create_task(anext(stream))
                    await self.page.wait_for_function(f'window.n==={n}',timeout=2000)
                    await self.render('B'+tag+'|worker|'+tag+'|E'+tag)
                    self.assertEqual(await asyncio.wait_for(task,2),'worker|'+tag)
                    self.assertEqual([s async for s in stream], [])
                    self.assertEqual(perf.health(d)['last_ms']['upload'] is None,n==2)
            self.assertEqual(seen,[{'buffer':b'fixture'}])

        async def test_draft_and_login_and_recovery(self):
            d = self.driver
            await self.page.fill('textarea', 'draft')
            with self.assertRaises(TransportError):
                await anext(d.turn('fixture','t',self.cancel))
            self.assertEqual(await self.page.evaluate('window.n'),0)
            await self.page.evaluate('document.body.innerHTML=`<button data-testid="login-button">Log in</button>`')
            await d.probe()
            self.assertFalse(perf.health(d)['authorized'])
            self.assertFalse(perf.health(d)['ready'])
            await self.page.reload()
            await d.probe()
            self.assertTrue(perf.health(d)['ready'])
            await self.page.close()
            self.assertFalse(perf.health(d)['browser'])
            self.assertFalse(perf.health(d)['ready'])

        async def test_stale_response_attachment_and_focus_never_sent(self):
            d = self.driver
            await self.render('Bstale|worker|not this turn|Estale')
            with self.assertRaises(TransportError):
                await anext(d.turn('fixture','stale',self.cancel))
            await self.page.evaluate('document.body.insertAdjacentHTML("beforeend",`<button data-testid="remove-file">Remove</button>`)')
            with self.assertRaises(TransportError):
                await anext(d.turn('fixture','leftover',self.cancel))
            await self.page.evaluate('document.querySelector("[data-testid=remove-file]").remove();document.hasFocus=()=>false')
            with self.assertRaises(TransportError):
                await anext(d.turn('fixture','focus',self.cancel))
            self.assertEqual(await self.page.evaluate('window.n'),0)
            self.assertEqual(await self.page.input_value('textarea'),'')
