import asyncio
from test_core070 import Local

class Steering(Local):
    async def test_missing_target_is_not_a_new_turn(self):
        r=await self.post('replacement',headers={'Idempotency-Key':'new','X-Dot-Supersede':'absent'})
        self.assertEqual(r.status,409)
        self.assertFalse(self.driver.sent)

    async def test_replace_waiter_not_running_or_foreign(self):
        started,release=asyncio.Event(),asyncio.Event()
        original=self.driver.turn
        async def hold(*a,**kw):
            started.set()
            await release.wait()
            async for piece in original(*a,**kw):yield piece
        self.driver.turn=hold
        async def request(text,**headers):
            return await self.post(text,headers={'Idempotency-Key':text,**headers})
        first=asyncio.create_task(request('running'))
        await asyncio.wait_for(started.wait(),3)
        old=asyncio.create_task(request('obsolete'))
        try:
            async with asyncio.timeout(3):
                while True:
                    r=await self.client.get('/v1/requests/obsolete',headers=self.h)
                    if r.status==200:break
                    await asyncio.sleep(.01)
                for name,scope,target in [('foreign','other','obsolete'),('late','chat','running')]:
                    r=await request(name,**{'X-Dot-Binding':scope,'X-Dot-Supersede':target})
                    self.assertEqual(r.status,409)
                update=asyncio.create_task(request('replacement',**{'X-Dot-Supersede':'obsolete'}))
                self.assertEqual((await old).status,503)
        finally:release.set()
        self.assertEqual((await first).status,200)
        self.assertEqual((await update).status,200)
        self.assertEqual(len(self.driver.sent),2)
        self.assertIn('replacement',self.driver.sent[-1][0])
        self.assertNotIn('obsolete',self.driver.sent[-1][0])
