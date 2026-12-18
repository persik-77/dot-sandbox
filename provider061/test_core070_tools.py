"""Local Hermes/OpenCode wire shapes, not invocations of either client."""
import asyncio
import json
import secrets
import sys
import types
from unittest.mock import patch

from test_core070 import Local, user, image, txt, file

TOOLS = [dict(type='function', function=dict(name='read', parameters={
    'type':'object', 'properties':{'line':{'type':'integer'}}, 'required':['line'], 'additionalProperties':False}))]


class Wire(Local):
    async def delta(self, r):
        frame = await asyncio.wait_for(r.content.readuntil(b'\n\n'), 1)
        return json.loads(frame.removeprefix(b'data: '))['choices'][0]['delta']

    async def test_declared_tools_progressive_text(self):
        go, end = asyncio.Event(), asyncio.Event()
        async def producer(*args):
            yield 'h|{"content":"Hi\\uD83C'
            await go.wait()
            yield 'h|{"content":"Hi\\uD83C\\uDF0A\\n\\"word\\"'
            await end.wait()
            yield 'h|{"content":"Hi\\uD83C\\uDF0A\\n\\"word\\" done"}'
        setattr(self.driver, 'turn', producer)
        try:
            r = await asyncio.wait_for(self.post(tools=TOOLS, stream=True), 2)
            self.assertEqual(await self.delta(r), {'role':'assistant'})
            self.assertEqual(await self.delta(r), {'content':'Hi'})
            go.set()
            self.assertEqual(await self.delta(r), {'content':'🌊\n"word"'})
        finally:
            go.set();end.set()
        self.assertEqual(await self.delta(r), {'content':' done'})
        self.assertEqual((await r.text()).count('[DONE]'),1)

    async def test_hermes_round_trip_and_foreign_binding(self):
        self.driver.answer = '{"calls":[{"name":"read","arguments":{"line":3}}]}'
        r = await self.post('start', tools=TOOLS, stream=True)
        await self.delta(r)
        call, = (await self.delta(r))['tool_calls']
        self.assertEqual(call.pop('index'), 0)
        self.assertEqual(json.loads(call['function']['arguments']), {'line':3})
        self.assertIn('[DONE]',await r.text())
        fresh = secrets.token_hex(8)
        self.assertNotIn(fresh, self.driver.sent[-1][0])
        messages = [user('start'), dict(role='assistant',tool_calls=[call]), dict(role='tool',tool_call_id=call['id'],content=fresh)]
        self.driver.answer = '{"content":"test"}'
        self.assertEqual((await self.post(messages=messages, tools=TOOLS, headers={'X-Dot-Binding':'other'})).status,409)
        async def echo(prompt, tag, cancel):
            self.assertIn('Continue only helper h1', prompt)
            self.assertIn(call['id'], prompt)
            self.assertNotIn('"start"', prompt)
            data = json.loads(prompt.split('literal |. ',1)[1])
            yield 'h1|'+json.dumps({'content':data['messages'][-1]['content']})
        setattr(self.driver, 'turn', echo)
        obj = await self.ok(messages=messages, tools=TOOLS)
        self.assertEqual(obj['choices'][0]['message']['content'],fresh)
        self.assertEqual((await self.post(messages=messages, tools=TOOLS)).status,409)

    async def test_reject_stale_bound_tool_result(self):
        self.driver.answer = '{"calls":[{"name":"read","arguments":{"line":3}}]}'
        obj = await self.ok(tools=TOOLS)
        msg = obj['choices'][0]['message']
        msgs = [user('changed'),msg,dict(role='tool',tool_call_id=msg['tool_calls'][0]['id'],content='result')]
        self.assertEqual((await self.post(messages=msgs,tools=TOOLS)).status,409)
        self.assertEqual(len(self.driver.sent),1)

    async def test_opencode_indexed_parallel_and_replay(self):
        self.driver.answer = json.dumps({'calls':[{'name':'read','arguments':dict(line=i)} for i in [3,5]]})
        data = []
        for _ in range(2):
            r = await self.post(tools=TOOLS, stream=True, headers={'Idempotency-Key':'opencode'})
            await self.delta(r)
            calls = (await self.delta(r))['tool_calls']
            self.assertEqual([x['index'] for x in calls],[0,1])
            self.assertEqual(len({x['id'] for x in calls}), 2)
            self.assertIn('tool_calls', await r.text())
            data.append(calls)
        self.assertEqual(data[0], data[1])
        self.assertEqual(len(self.driver.sent),1)

    async def test_never_emit_partial_or_invalid_call(self):
        for source in ('{"calls":[{"name":"read","arguments":',
                       '{"calls":[{"name":"read","arguments":{"line":1,"line":2}}]}',
                       '{"calls":[{"name":"read","arguments":{"line":1},"extra":1}]}',
                       '{"calls":[{"name":"read","arguments":{"line":"1"}}]}',
                       '{"calls":[{"name":"denied","arguments":{"line":1}}]}'):
            self.driver.answer = source
            r = await self.post(tools=TOOLS, stream=True)
            self.assertEqual(r.status,409)
            self.assertNotIn('tool_calls', await r.text())

    async def test_reject_ambiguous_request_before_send(self):
        r = await self.client.post('/v1/chat/completions', headers=self.h,
            data='{"model":"astra-6.2-high","messages":[{"role":"user","content":"1","content":"2"}]}')
        self.assertEqual(r.status,400)
        for schema in ({'$ref':'https://example.org'}, {'type':'not-a-type'}):
            r = await self.post(tools=[dict(type='function',function=dict(name='x',parameters=schema))])
            self.assertEqual(r.status,400)
        self.assertFalse(self.driver.sent)


class Integration(Local):
    async def test_health_local_and_no_provider_call(self):
        self.assertEqual((await self.client.get('/health')).status,401)
        self.assertEqual((await self.client.get('/health',headers={**self.h,'Origin':'https://example.org'})).status,401)
        self.assertEqual((await self.client.get('/health',headers=self.h)).status,503)
        for ready in (False,True):
            def health(driver):
                self.assertIs(driver,self.driver)
                return dict(ready=ready, browser=ready, authorization='unverified', transport='fixture')
            with patch.dict(sys.modules,{'performance070':types.SimpleNamespace(health=health)}):
                r = await self.client.get('/health', headers=self.h)
                self.assertEqual(r.status,200)
                doc = await r.json()
                self.assertEqual(doc['ready'],ready)
                self.assertEqual(doc['core']['queue_length'],0)
                self.assertIn('gpt-6.2-astra',doc['core']['requested_profiles'])
                self.assertNotIn(self.key,str(doc))
        self.assertFalse(self.driver.sent)

    async def test_failed_health_redacted(self):
        def faulty(driver):
            raise RuntimeError('private exception')
        with patch.dict(sys.modules,{'performance070':types.SimpleNamespace(health=faulty)}):
            r = await self.client.get('/health',headers=self.h)
            self.assertEqual(r.status,503)
            self.assertNotIn('private exception',await r.text())

    async def test_no_reupload_on_exact_history(self):
        original = user([txt('describe'),image(),file('a.py')])
        first = await self.ok(messages=[original])
        follow = [original, first['choices'][0]['message'], user('what color?')]
        obj = await self.ok(messages=follow)
        self.assertEqual(len(self.prepared),1)
        self.assertEqual(len(self.reads),1)
        self.assertTrue(obj['dot']['resumed'])
        self.assertNotIn('base64', self.driver.sent[-1][0])
        self.assertIsNone(self.driver.sent[-1][1])

    async def test_long_document_reselect_without_reupload(self):
        # 200 labelled blocks, extractor double, not a real PDF or OCR test.
        data = ''.join(f'\nPage {i}: token{i} at section{i}\n'+'padding '*100 for i in range(1,201)).encode()
        obj = await self.ok([file('report.txt',data),txt('token1')])
        self.assertTrue(obj['dot']['attachments'][0]['sampled'])
        for i in range(189,201):
            obj = await self.ok('token'+str(i),headers={'X-Dot-Resume':obj['id']})
            q=self.driver.sent[-1][0]
            self.assertIn(f'Page {i}: token{i}',q)
            self.assertIn('report.txt',q)
            self.assertLessEqual(len(q),45000)
        self.assertEqual(len(self.reads),1)
        await self.ok([file('report.txt',data+b'changed'),txt('token199')])
        await self.ok([file('report.txt',data)],headers={'X-Dot-Binding':'other'})
        self.assertEqual(len(self.reads),3)
