"""Loopback SSE with independent producer barriers. No displays or external APIs."""
import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from aiohttp import ClientPayloadError
from aiohttp.test_utils import AioHTTPTestCase
from server import app, MODELS
from transport import TransportError


class Source:
    def __init__(self):
        self.step = asyncio.Queue()
        self.stopped = asyncio.Event()
        self.submissions = 0

    async def turn(self, prompt, tag, cancel):
        self.submissions += 1
        try:
            while True:
                value = await self.step.get()
                if value is None:
                    return
                if isinstance(value, Exception):
                    raise value
                yield value
        finally:
            self.stopped.set()


class Delivery(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.driver = Source()
        self.headers = {'Authorization': 'Bearer '+'e'*48, 'Idempotency-Key': 'local'}
        return app(self.tmp.name, 'e'*48, self.driver)

    async def tearDownAsync(self):
        self.driver.step.put_nowait(None)
        await super().tearDownAsync()
        self.tmp.cleanup()

    async def call(self, stream=True, **extra):
        body = dict(model=next(iter(MODELS)), messages=[{'role':'user','content':'hello'}], stream=stream)
        body.update(extra)
        return await asyncio.wait_for(self.client.post('/v1/chat/completions', json=body, headers=self.headers), 2)

    async def delta(self, response):
        packet = await asyncio.wait_for(response.content.readuntil(b'\n\n'), 2)
        return json.loads(packet.removeprefix(b'data: '))['choices'][0]['delta']

    async def opened(self):
        self.driver.step.put_nowait('one|start')
        response = await self.call()
        self.assertEqual(await self.delta(response), {'role':'assistant'})
        self.assertEqual(await self.delta(response), {'content':'start'})
        return response

    async def incomplete(self, response):
        try:
            data = await asyncio.wait_for(response.read(), 1)
        except ClientPayloadError:
            data = b''
        self.assertNotIn(b'[DONE]', data)
        self.assertNotIn(b'"stop"', data)
        with sqlite3.connect(Path(self.tmp.name)/'turns.db') as db:
            self.assertEqual(db.execute('select result from jobs').fetchall(), [(None,)])
        self.assertEqual((await self.call()).status, 409)
        self.assertEqual(self.driver.submissions, 1)

    async def test_helper_switch_after_first_fragment(self):
        response = await self.opened()
        self.driver.step.put_nowait('two|start leaked')
        self.driver.step.put_nowait(None)
        await self.incomplete(response)

    async def test_cancel_stalled_delivery(self):
        response = await self.opened()
        r = await self.client.delete('/v1/requests/local', headers=self.headers)
        self.assertTrue((await r.json())['local_cancelled'])
        await asyncio.wait_for(self.driver.stopped.wait(), 1)
        await self.incomplete(response)

    async def test_disconnected_client(self):
        response = await self.opened()
        response.close()
        await asyncio.wait_for(self.driver.stopped.wait(), 1)
        self.assertEqual((await self.call()).status, 409)

    async def test_broken_source(self):
        response = await self.opened()
        self.driver.step.put_nowait(TransportError('offline'))
        await self.incomplete(response)

    async def test_regression(self):
        response = await self.opened()
        self.driver.step.put_nowait('one|sta')
        self.driver.step.put_nowait(None)
        await self.incomplete(response)

    async def test_empty_terminal_does_not_confirm_stale_text(self):
        from transport import Desktop
        from unittest.mock import patch
        desktop = Desktop('unused')
        pages = ['Babc|one|draft','Babc||Eabc']
        with patch.object(desktop,'send'), patch.object(desktop,'read',side_effect=pages):
            with self.assertRaises(TransportError):
                _ = [s async for s in desktop.turn('fixture','abc',asyncio.Event())]

    async def test_long_real_barriers_and_plain(self):
        response = await self.opened()
        text = 'start'
        for chunk in ('Δ'*3000, ' 🌊\n'*900, 'end'):
            self.driver.step.put_nowait('one|'+text)  # duplicate observation
            text += chunk
            self.driver.step.put_nowait('one|'+text)
            self.assertEqual(await self.delta(response), {'content':chunk})
            self.assertFalse(self.driver.stopped.is_set())
        self.driver.step.put_nowait(None)
        self.assertEqual((await response.text()).count('[DONE]'), 1)
        self.headers['Idempotency-Key'] = 'plain'
        self.driver.step.put_nowait('one|'+text)
        self.driver.step.put_nowait(None)
        self.assertEqual((await (await self.call(False)).json())['choices'][0]['message']['content'], text)

    async def test_final_only_not_sliced(self):
        self.driver.step.put_nowait('one|'+'a'*12000)
        self.driver.step.put_nowait(None)
        data = await (await self.call()).text()
        self.assertEqual(data.count('"content":'), 1)
        self.assertIn('a'*12000, data)

    async def test_tool_call_and_bound_result(self):
        tools = [dict(type='function',function=dict(name='read',parameters={'type':'object'}))]
        self.driver.step.put_nowait('one|{"calls":[{"name":"read","arguments":{}}]}')
        self.driver.step.put_nowait(None)
        response = await self.call(tools=tools)
        await self.delta(response)
        call, = (await self.delta(response))['tool_calls']
        self.assertEqual(call.pop('index'), 0)
        self.assertEqual(call['function']['name'], 'read')
        self.assertIn('[DONE]', await response.text())
        self.headers['Idempotency-Key'] = 'followup'
        self.driver.step.put_nowait('one|{"content":"ok"}')
        self.driver.step.put_nowait(None)
        response = await self.call(False, tools=tools, messages=[dict(role='assistant',tool_calls=[call]),
                                   dict(role='tool',tool_call_id=call['id'],content='result')])
        self.assertEqual((await response.json())['choices'][0]['message']['content'], 'ok')
