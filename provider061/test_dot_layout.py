from test_binding071 import Pairing, binding, asyncio, TransportError
import unittest
_Base=Pairing
del Pairing
class Actual(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=_Base.asyncSetUp
    async def test_vps_owner(self):
        p=self.page
        await p.locator('form').evaluate('e=>e.outerHTML=`<div data-composer-footer-responsive data-composer-rows><div><div><div data-composer-input><div role=presentation data-composer-input-layout><div data-composer-markdown role=textbox contenteditable=true><p><br></p></div></div></div></div></div><div></div><div data-composer-trailing-controls><div><div><div><button type=button aria-label=Send data-composer-primary-action onclick="window.n++">Send</button></div></div></div></div></div>`')
        await binding.discover(self.driver,self.home,timeout=4)
        await self.driver._submit('hello owner',None,asyncio.Event(),'tag1')
        self.assertEqual(await p.evaluate('n'),1)
        await p.evaluate("()=>{document.querySelector('[contenteditable]').innerHTML='<p><br></p>'; document.body.append(document.querySelector('[data-composer-trailing-controls]'))}")
        with self.assertRaises(TransportError):
            await self.driver._submit('foreign',None,asyncio.Event(),'tag2')
        self.assertEqual(await p.evaluate('n'),1)
