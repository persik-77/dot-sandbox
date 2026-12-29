import asyncio
from test_core070 import Local
from test_core070_tools import TOOLS

class ActiveSteer(Local):
    async def test_fence(self):
        entered,release=asyncio.Event(),asyncio.Event()
        original=self.driver.turn
        async def hold(*a,**kw):
            async for piece in original(*a,**kw):
                entered.set();await release.wait();yield piece
        self.driver.turn=hold
        old={'Idempotency-Key':'a','X-Dot-Steerable':'1'}
        new={'Idempotency-Key':'b','X-Dot-Supersede':'a'}
        self.driver.answer='{"calls":[{"name":"read","arguments":{"line":1}}]}'
        first=asyncio.create_task(self.post('old',headers=old,tools=TOOLS))
        try:
            await asyncio.wait_for(entered.wait(),3)
            foreign=await self.post('other',headers={**new,'X-Dot-Binding':'other'})
            self.assertEqual(foreign.status,409)
            update=asyncio.create_task(self.post('new',headers=new))
            async with asyncio.timeout(3):
                while not update.done():
                    if (await self.client.get('/v1/requests/b',headers=self.h)).status==200:break
                    await asyncio.sleep(.01)
        finally:release.set()
        before,after=await asyncio.gather(first,update)
        self.assertEqual(before.status,409)
        self.assertEqual((await before.json())['error']['code'],'superseded')
        self.assertEqual(after.status,200)
        self.assertEqual(len(self.driver.sent),2)
        self.assertNotIn('old',self.driver.sent[-1][0].split('messages')[-1])
        self.assertNotEqual((await self.post('old',headers=old,tools=TOOLS)).status,200)
        self.assertEqual(len(self.driver.sent),2)

    async def test_unconfirmed_is_not_accepted(self):
        started,release=asyncio.Event(),asyncio.Event()
        original=self.driver.turn
        async def hold(*a,**kw):
            started.set();await release.wait()
            async for piece in original(*a,**kw):yield piece
        self.driver.turn=hold
        first=asyncio.create_task(self.post('old',headers={'Idempotency-Key':'a','X-Dot-Steerable':'1'}))
        try:
            await asyncio.wait_for(started.wait(),3)
            result=await asyncio.wait_for(self.post('new',headers={'Idempotency-Key':'b','X-Dot-Supersede':'a'}),2)
            self.assertEqual(result.status,409)
        finally:release.set()
        self.assertEqual((await first).status,200)
        self.assertEqual(len(self.driver.sent),1)

    async def test_no_partial_output(self):
        r=await self.post(headers={'Idempotency-Key':'a','X-Dot-Steerable':'1'},stream=True)
        self.assertEqual(r.status,400)
        self.assertFalse(self.driver.sent)
