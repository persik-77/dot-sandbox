"""Production JS observer -> Browser.turn -> authenticated loopback SSE. No Chrome."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from typing import Any

from aiohttp.test_utils import AioHTTPTestCase
import manage
import performance070 as perf
import server
import transport


class Page:
    url='https://chatgpt.com/dots/fixture'
    proc: Any

    def is_closed(self):return False

    def write(self,**obj):
        self.proc.stdin.write((json.dumps(obj)+'\n').encode())

    async def evaluate_handle(self,script,args):
        self.write(script=script,args=args)
        return self

    async def evaluate(self,code,args=None):
        if args is None:
            self.write(close=True)
            return
        self.write(next=args)
        return json.loads(await self.proc.stdout.readline())

    async def dispose(self):
        self.proc.stdin.close()
        await self.proc.wait()


class Delivery(AioHTTPTestCase):
    async def get_application(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.page=page=Page()
        page.proc=await asyncio.create_subprocess_exec('node',str(Path(__file__).with_suffix('.cjs')),
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
        self.addAsyncCleanup(self.stop)
        d: Any = transport.Browser()
        self.d=d
        d.url=page.url
        d.bound_page=d.page=page
        d.context=SimpleNamespace(pages=[page])
        perf.bind_state(d,root)
        self.submissions=0
        async def submit(prompt,images,cancel,tag):
            self.submissions+=1
            await d._open_reader(tag,prompt=prompt)
            perf.sending(d)
            self.prefix=f'B{tag}|helper|'
            self.end=f'|E{tag}'
            for part in self.initial:
                self.show(part,self.final_only)
            d.submitted_at=time.monotonic()
        d._submit=submit
        api=server.app(root,'e'*48,d)
        manage.instrument(api,d)
        return api

    async def stop(self):
        if self.page.proc.returncode is None:
            self.page.proc.kill()
            await self.page.proc.wait()

    def show(self,text,final=False):
        self.page.write(snapshot=self.prefix+text+(self.end if final else ''))

    async def request_stream(self,initial,final_only=False,**options):
        self.initial,self.final_only=initial,final_only
        headers={'Authorization':'Bearer '+'e'*48,'X-Dot-Binding':'main','Idempotency-Key':'fixture',
                 'X-Dot-Helper-Stream':'authenticated'}  # must not turn a relay into proof
        body=dict(model='dot-auto',messages=[dict(role='user',content='Explain rain')],stream=True,**options)
        self.start=time.monotonic()
        self.response=await asyncio.wait_for(self.client.post('/v1/chat/completions',json=body,headers=headers),4)
        self.assertEqual(self.response.status,200)
        self.assertEqual(self.response.content_type,'text/event-stream')
        self.assertEqual((await self.event())['choices'][0]['delta'],{'role':'assistant'})

    async def event(self):
        block=await asyncio.wait_for(self.response.content.readuntil(b'\n\n'),3)
        self.assertTrue(block.startswith(b'data: '))
        return json.loads(block[6:])

    async def text(self,expected):
        chunk=(await self.event())['choices'][0]
        self.assertEqual(chunk['delta'],{'content':expected})
        self.assertIsNone(chunk['finish_reason'])

    async def finish(self,count):
        end=await self.event()
        self.assertEqual(end['choices'][0]['finish_reason'],'stop')
        self.assertEqual(end['dot']['text_deltas'],count)
        self.assertEqual(end['dot']['source'],'multiple-prefixes' if count>1 else 'final-only')
        self.assertEqual(end['dot']['stream_source'],'parent-dom')
        self.assertEqual(end['dot']['direct_helper_stream'],'unverified')
        self.assertIsNone(end['dot']['confirmed_model'])
        self.assertEqual(await asyncio.wait_for(self.response.read(),2),b'data: [DONE]\n\n')
        self.assertEqual(self.submissions,1)

    async def test_barrier(self):
        await self.request_stream(['α'])
        await self.text('α')
        first=perf.ms(self.start,time.monotonic())
        self.assertFalse(self.d.terminal)
        self.show('αβ')
        await self.text('β')
        self.assertFalse(self.d.terminal)
        release=perf.ms(self.start,time.monotonic())
        self.show('αβγ',True)
        await self.text('γ')
        await self.finish(3)
        t=perf.stats(self.d).last
        self.assertLess(t['first_write'],t['terminal'])
        print('fixture ms: client first, release final DOM, EOF',first,release,perf.ms(self.start,time.monotonic()))

    async def test_content_envelope(self):
        header='{"content":"'
        tool=dict(type='function',function=dict(name='item',parameters={'type':'object'}))
        await self.request_stream([header,header+'α',header+'αβ'],tools=[tool])
        await self.text('α')
        await self.text('β')
        self.assertFalse(self.d.terminal)
        self.show(header+'αβγ"}',True)
        await self.text('γ')
        await self.finish(3)

    async def test_final_only(self):
        await self.request_stream(['αβγ'],final_only=True)
        await self.text('αβγ')
        await self.finish(1)
