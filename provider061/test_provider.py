import contextlib,tempfile,unittest,json,asyncio
from aiohttp.test_utils import AioHTTPTestCase
from server import app,MODELS

from typing import Callable

class Fake:
    handler: Callable | None
    def __init__(self): self.sent=[];self.handler=None
    async def turn(self, prompt, tag, cancel):
        if self.handler:
            async for v in self.handler(prompt,tag,cancel):yield v
            return
        self.sent.append(prompt)
        if 'Launch exactly ONE fresh built-in helper' in prompt:self.helper='/root/test/'+tag
        yield self.helper+'|hello'
        await asyncio.sleep(.01)
        yield self.helper+'|hello world'

class Suite(AioHTTPTestCase):
    async def get_application(self):
        self.tmp=tempfile.TemporaryDirectory();self.fake=Fake()
        self.h={'Authorization':'Bearer '+'a'*64}
        return app(self.tmp.name,'a'*64,self.fake)
    async def tearDownAsync(self):
        await super().tearDownAsync();self.tmp.cleanup()
    async def send(self,msg,model='astra-6.2-ultra',**kw):
        return await self.client.post('/v1/chat/completions',headers=self.h,json=dict(messages=msg,model=model,**kw))
    async def test_no_store_claim(self):
        import sqlite3
        from pathlib import Path
        self.h.update({'X-Dot-Store':'none','Idempotency-Key':'no-store'})
        msg=[dict(role='user',content='test')]
        self.assertEqual((await self.send(msg)).status,200)
        with contextlib.closing(sqlite3.connect(Path(self.tmp.name)/'turns.db')) as db:
            self.assertEqual(db.execute('select result from jobs').fetchall(),[(None,)])
        self.assertEqual((await self.send(msg)).status,409)
        self.assertEqual(len(self.fake.sent),1)

    async def test_auth(self):
        self.assertEqual((await self.client.get('/v1/models')).status,401)
        self.assertEqual(len((await (await self.client.get('/v1/models',headers=self.h)).json())['data']),5)
    async def test_large(self):
        r=await self.send([dict(role='system',content='rules'),dict(role='user',content='x'*170000),dict(role='assistant',content='ok'),dict(role='user',content='now')]);self.assertEqual(r.status,200);self.assertIn('rules',self.fake.sent[0]);self.assertIn('now',self.fake.sent[0])
    async def test_replay(self):
        self.h['Idempotency-Key']='same';m=[dict(role='user',content='x')]
        a=await (await self.send(m)).json();b=await (await self.send(m)).json();self.assertEqual(a,b);self.assertEqual(len(self.fake.sent),1);self.assertEqual((await self.send(m,'astra-6.2-max')).status,409)
    async def test_stream(self):
        r=await self.send([dict(role='user',content='test')],stream=True);v=await r.text();self.assertIn('hello',v);self.assertIn(' world',v);self.assertIn('[DONE]',v)
    async def test_no_fallback(self):
        self.assertEqual((await self.send([dict(role='user',content='x')],'native')).status,400);self.assertFalse(self.fake.sent)
    async def test_binding(self):
        self.h['X-Dot-Binding']='a';m=[dict(role='user',content='old-msg')];a=await (await self.send(m)).json();m+=[a['choices'][0]['message'],dict(role='user',content='next')];await self.send(m);self.assertNotIn('old-msg',self.fake.sent[-1]);await self.send(m,'astra-6.2-high');self.assertIn('old-msg',self.fake.sent[-1]);self.assertIn('gpt-6.2-astra',self.fake.sent[-1])
    async def test_isolated_replay(self):
        self.h['Idempotency-Key']='same';m=[dict(role='user',content='x')]
        for binding in ['first','second']:
            self.h['X-Dot-Binding']=binding
            self.assertEqual((await self.send(m)).status,200)
        self.assertEqual(len(self.fake.sent),2)
    async def test_stateless(self):
        for _ in range(2):await self.send([dict(role='user',content='x')])
        self.assertEqual(len(self.fake.sent),2)
    async def test_driver_owned_draft(self):
        from transport import Desktop
        self.assertFalse(Desktop.owns('text','test'))
        self.assertFalse(Desktop.owns('partial','full partial'))
        self.assertTrue(Desktop.owns('whole','whole'))
    async def test_tool_resume(self):
        self.h['X-Dot-Binding']='test'
        m=[dict(role='user',content='remember-me')];a=await (await self.send(m)).json()
        m.extend([dict(a['choices'][0]['message'],tool_calls=[],refusal=None),dict(role='user',content='next')]);await self.send(m)
        self.assertNotIn('remember-me',self.fake.sent[-1])
    async def test_cancel_queued(self):
        entered=asyncio.Event();release=asyncio.Event()
        async def hold(prompt,tag,cancel):
            entered.set();await release.wait();yield 'helper|ok'
        self.fake.handler=hold
        async def call(key):
            return await self.client.post('/v1/chat/completions',headers={**self.h,'Idempotency-Key':key},json=dict(model=next(iter(MODELS)),messages=[dict(role='user',content='a')]))
        first=asyncio.create_task(call('first'));await asyncio.wait_for(entered.wait(),2)
        second=asyncio.create_task(call('second'));await asyncio.sleep(.05)
        try:
            self.assertEqual((await self.client.delete('/v1/requests/second',headers=self.h)).status,200)
        finally:release.set()
        self.assertEqual((await first).status,200);self.assertNotEqual((await second).status,200)
    async def test_frames(self):
        from transport import frame
        self.assertEqual(frame('prefix B123|a|text|E1','123'),('a|text',False))
        self.assertEqual(frame('prefix B123|a|text|E123','123'),('a|text',True))
    async def test_schema(self):
        from server import valid
        valid({'type':'integer'},3)
        with self.assertRaises(ValueError):valid({'type':'integer'},'3')
        with self.assertRaises(ValueError):valid({'$ref':'https://example.org/'},3)
    async def test_fail_closed(self):
        from transport import TransportError
        async def broken(*args):
            raise TransportError('unknown delivery')
            yield ''
        self.fake.handler=broken
        self.assertEqual((await self.send([dict(role='user',content='x')])).status,409)
        self.assertEqual((await self.send([dict(role='user',content='z')])).status,409)
    async def test_real_time(self):
        released=asyncio.Event()
        async def hold(*args):
            yield 'worker|first'
            await released.wait()
            yield 'worker|first second'
        self.fake.handler=hold
        try:
            response=await asyncio.wait_for(self.send([dict(role='user',content='x')],stream=True),2)
            await asyncio.wait_for(response.content.readuntil(b'first'),2)
        finally:released.set()
        end=await response.text();self.assertIn(' second',end);self.assertIn('[DONE]',end)
    async def test_marker(self):
        from transport import frame
        for i in range(1,6):
            self.assertEqual(frame('Babc|id|one'+'|Eabc'[:i],'abc'),('id|one',i==5))
    async def test_browser_wait(self):
        from transport import Browser
        self.assertTrue(callable(Browser.wait_change))
    async def test_missing_terminator(self):
        from transport import Accessible,TransportError
        import sys
        transport=Accessible('test')
        transport.command=[sys.executable,'-c',"import sys,json;sys.stdin.readline();print(json.dumps(dict(kind='text',value='Btag|worker|first')))"]
        with self.assertRaises(TransportError):
            _=[x async for x in transport.turn('test','tag',asyncio.Event())]
if __name__=='__main__':unittest.main()
