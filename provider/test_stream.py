"""Loopback SSE with independent producer barriers. No displays or external APIs."""
import asyncio
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from aiohttp import ClientPayloadError
from aiohttp.test_utils import AioHTTPTestCase
from server import app, MODELS
from transport import TransportError


class Source:
    def __init__(self):
        self.step = asyncio.Queue()
        self.stopped = asyncio.Event()
        self.submissions = 0
        self.submitted_at = None
        self.terminal = False

    async def turn(self, prompt, tag, cancel):
        self.submissions += 1
        self.submitted_at = time.monotonic()
        self.terminal = False
        try:
            while True:
                value = await self.step.get()
                if value is None:
                    self.terminal = True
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
        with contextlib.closing(sqlite3.connect(Path(self.tmp.name)/'turns.db')) as db:
            self.assertEqual(db.execute('select result from jobs').fetchall(), [(None,)])
        self.assertEqual((await self.call()).status, 409)
        self.assertEqual(self.driver.submissions, 1)

    async def test_helper_switch_after_first_fragment(self):
        response = await self.opened()
        self.driver.step.put_nowait('two|start leaked')
        self.driver.step.put_nowait(None)
        await self.incomplete(response)

    async def test_cancel_bound_waiter_before_active_turn_finishes(self):
        first = await self.opened()
        self.headers.update({'X-Dot-Binding':'queue', 'Idempotency-Key':'second'})
        waiter = asyncio.create_task(self.call(False))
        try:
            # Wait for the loopback request to enter the queue, not for the
            # producer to release the first turn.
            for _ in range(50):
                await asyncio.sleep(.01)
                r = await self.client.delete('/v1/requests/second', headers=self.headers)
                if r.status == 200:
                    break
                self.assertEqual(r.status, 404)
            else:
                self.fail('request did not enter the queue')
            self.assertEqual(await r.json(), {'local_cancelled':True, 'remote_cancelled':False})
            done, _ = await asyncio.wait([waiter], timeout=.5)
            self.assertIn(waiter, done)
            self.assertEqual((await waiter).status, 503)
            self.assertFalse(self.driver.stopped.is_set())
            self.assertEqual(self.driver.submissions, 1)
        finally:
            self.driver.step.put_nowait(None)
            self.assertIn('[DONE]', await first.text())
            await waiter
        # An explicit cancellation is final for this key, including SDK retries.
        for retry in ({}, {'X-Stainless-Retry-Count':'1'}):
            with self.subTest(retry=bool(retry)):
                self.headers.update(retry)
                refused = await self.call(False)
                self.assertEqual(refused.status, 409)
                self.assertEqual((await refused.json())['error']['code'], 'replay_unavailable')
                self.assertEqual(self.driver.submissions, 1)
        self.headers.pop('X-Stainless-Retry-Count', None)
        self.headers['Idempotency-Key'] = 'new-decision'
        self.driver.step.put_nowait('fresh|after')
        self.driver.step.put_nowait(None)
        self.assertEqual((await self.call(False)).status, 200)
        self.assertEqual(self.driver.submissions, 2)

    async def test_ambiguous_tool_arguments_not_delivered(self):
        tools = [dict(type='function',function=dict(name='read',parameters={'type':'object'}))]
        self.driver.step.put_nowait('one|{"calls":[{"name":"read","arguments":{"file":"a","file":"b"}}]}')
        self.driver.step.put_nowait(None)
        response = await self.call(tools=tools)
        self.assertEqual(response.status, 409)
        self.assertNotIn('tool_calls', await response.text())

    async def test_cancel_stalled_delivery(self):
        response = await self.opened()
        r = await self.client.delete('/v1/requests/local', headers=self.headers)
        self.assertTrue((await r.json())['local_cancelled'])
        await asyncio.wait_for(self.driver.stopped.wait(), 1)
        await self.incomplete(response)

    async def test_disconnected_client(self):
        response = await self.opened()
        response.close()
        await asyncio.sleep(.05)
        self.assertFalse(self.driver.stopped.is_set())
        self.driver.step.put_nowait('one|start and finished')
        self.driver.step.put_nowait(None)
        await asyncio.wait_for(self.driver.stopped.wait(), 1)
        state = await self.client.get('/v1/requests/local', headers=self.headers)
        self.assertEqual((await state.json())['stage'], 'complete')
        replay = await self.call()
        self.assertEqual(replay.status, 200)
        await replay.read()
        self.assertEqual(self.driver.submissions, 1)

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
        self.driver.step.put_nowait('fresh|'+text)
        self.driver.step.put_nowait(None)
        self.assertEqual((await (await self.call(False)).json())['choices'][0]['message']['content'], text)

    async def test_accessible_pipe_deltas_before_end_marker(self):
        # Real subprocess pipes -> transport.frame -> HTTP SSE. The producer
        # has no access to the next value until the client sees each delta.
        import sys
        import os
        from transport import Accessible
        driver = Accessible('fixture')
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        setattr(driver, 'guard_fd', read_fd)
        driver.command = [sys.executable, '-IB', '-c', '''
import json, os, sys, time
tag = json.loads(sys.stdin.readline())['tag']
value = 'B' + tag + '|worker|'
for part in ['start', 'Δ'*4096, ' end', '|E'+tag]:
    value += part
    print(json.dumps(dict(kind='text', value=value, at=time.monotonic())), flush=True)
    if not part.startswith('|E'):
        assert os.read(int(sys.argv[1]), 1) == b'+'
''', str(read_fd)]
        self.driver.turn = driver.turn
        response = await self.call()
        self.assertEqual(await self.delta(response), {'role':'assistant'})
        received = ''
        for part in ('start', 'Δ'*4096, ' end'):
            delta = await self.delta(response)
            self.assertEqual(delta, {'content':part})
            received += delta['content']
            os.write(write_fd, b'+')
        self.assertEqual(received, 'start'+'Δ'*4096+' end')
        tail = await asyncio.wait_for(response.text(), 2)
        self.assertNotIn('"content"', tail)
        self.assertEqual(tail.count('[DONE]'), 1)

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
        self.driver.step.put_nowait('fresh|{"content":"ok"}')
        self.driver.step.put_nowait(None)
        response = await self.call(False, tools=tools, messages=[dict(role='assistant',tool_calls=[call]),
                                   dict(role='tool',tool_call_id=call['id'],content='result')])
        self.assertEqual((await response.json())['choices'][0]['message']['content'], 'ok')
