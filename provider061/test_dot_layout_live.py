"""Synthetic Chromium regression for the Dot composer without a primary-action marker."""
import asyncio
import unittest
from test_binding071 import Pairing as _Pair, TransportError, binding


class DotLayout(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = _Pair.asyncSetUp

    async def mount(self):
        await self.page.locator('form').evaluate("""e=>e.outerHTML=`
            <div data-composer-body><div data-composer-footer-responsive data-composer-rows>
            <div data-composer-scroll-through-inset><div data-composer-input data-composer-layout>
            <div data-composer-input-layout><div data-composer-markdown role=textbox contenteditable=true><p><br></p></div></div></div></div>
            <div data-composer-trailing-controls><button type=button aria-label=Dictate></button>
            <div><button type=button aria-label=Send data-state=closed onclick="window.n++">
            <svg></svg></button></div></div></div></div>`""")
        await binding.discover(self.driver, self.home, timeout=4)

    async def test_unmarked_owner(self):
        await self.mount()
        await self.driver._submit('release check', None, asyncio.Event(), 'tag1')
        self.assertEqual(await self.page.evaluate('n'), 1)

    async def test_unmarked_refusals(self):
        await self.mount()
        for change in [
            "b.removeAttribute('data-state')",
            "b.removeAttribute('type')",
            "b.querySelector('svg').remove()",
            "b.setAttribute('data-state','open')",
            "d.remove()",
            "d.setAttribute('aria-label','Other')",
            "tr.append(d.cloneNode(true))",
            "d.setAttribute('data-composer-primary-action','')",
            "tr.append(b.cloneNode(true))",
            "tr.after(b)",
            "f.append(tr.cloneNode(true))",
            "e.closest('[data-composer-input]').removeAttribute('data-composer-layout')",
            "b.outerHTML='<form>'+b.outerHTML+'</form>'",
            "b.closest('[data-composer-body]').removeAttribute('data-composer-body')",
            "document.body.insertAdjacentHTML('beforeend','<div style=\"position:fixed;inset:0;z-index:9999\"></div>')",
        ]:
            with self.subTest(change=change):
                await self.page.evaluate("""()=>{
                    const b=document.querySelector('[aria-label=Send]'),d=document.querySelector('[aria-label=Dictate]'),
                        tr=b.closest('[data-composer-trailing-controls]'),f=b.closest('[data-composer-rows]'),
                        e=document.querySelector('[contenteditable]');
                    const saved=document.body.innerHTML;
                    window.restoreBody=()=>{document.body.innerHTML=saved};
                """ + change + "}")
                with self.assertRaises(TransportError):
                    await self.driver._submit('do not send', None, asyncio.Event(), 'tag2')
                self.assertEqual(await self.page.evaluate('n'), 0)
                await self.page.evaluate('restoreBody()')


del _Pair
