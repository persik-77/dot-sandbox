"""Local transport, measurement and recovery checks; no desktop or account."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from transport import Accessible, Browser, Desktop, TransportError


class Stages(unittest.TestCase):
    def test_partition(self):
        import performance as perf
        parts=perf.phases(0,1,2,3,4,8,9,10)
        self.assertEqual(parts['wait_visible'],4000)
        self.assertEqual(sum(parts.values()),10000)
        self.assertIsNone(perf.phases(0,1,2,3,None,8,9,10))
        self.assertIsNone(perf.phases(0,1,2,3,8,4,9,10))


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_no_duplicate_or_rewrite(self):
        d = Desktop('sample')
        with patch.object(d, 'send'), patch.object(d, 'read', side_effect=[
                'Bt|h|start', 'Bt|h|start', 'Bt|h|bad|Et']):
            source = d.turn('test', 't', asyncio.Event())
            self.assertEqual(await anext(source), 'h|start')
            with self.assertRaises(TransportError):
                await anext(source)

    async def test_no_retry_after_unknown_send_even_on_restart(self):
        import performance as perf
        with tempfile.TemporaryDirectory() as root:
            d = Desktop('sample')
            perf.bind_state(d, Path(root))
            def broken(_):
                perf.sending(d)
                raise TimeoutError('PRIVATE')
            with patch.object(d, 'send', side_effect=broken) as send:
                with self.assertRaises(TransportError):
                    _ = [s async for s in d.turn('PRIVATE', 't', asyncio.Event())]
                send.assert_called_once()
            other = Desktop('sample')
            perf.bind_state(other, Path(root))
            with patch.object(other, 'send') as send:
                with self.assertRaises(TransportError):
                    _ = [s async for s in other.turn('PRIVATE', 't', asyncio.Event())]
                send.assert_not_called()
            self.assertFalse(perf.health(other)['ready'])
            self.assertNotIn('PRIVATE', json.dumps(perf.health(d)))
            for f in Path(root).iterdir():
                self.assertNotIn('PRIVATE', f.read_text())

    async def test_stages_and_first_nonblank(self):
        import performance as perf
        d = Desktop('sample')
        with perf.request_scope(d), patch.object(d, 'send'), patch.object(d, 'read', side_effect=[
                'Bt|h| ', 'Bt|h| x', 'Bt|h| xy|Et']):
            with perf.stage('history'):
                await asyncio.sleep(0)
            perf.queued()
            self.assertEqual(perf.health(d)['queue_length'], 1)
            perf.acquired()
            values = [s async for s in d.turn('PRIVATE', 't', asyncio.Event())]
        self.assertEqual(values, ['h| ', 'h| x', 'h| xy'])
        health = perf.health(d)
        self.assertEqual(health['queue_length'], 0)
        self.assertEqual(health['streaming'], 'incremental')
        self.assertEqual(health['samples'], 1)
        timing = health['last_ms']
        self.assertGreater(timing['first_text'], timing['queue'])
        self.assertGreaterEqual(timing['full'], timing['first_text'])
        self.assertIsNone(timing['tool'])
        self.assertIsNotNone(timing['history'])
        self.assertNotIn('PRIVATE', json.dumps(health))

    async def test_no_parallel_turns_or_tag_reuse(self):
        d = Desktop('sample')
        with patch.object(d, 'send') as send, patch.object(d, 'read', side_effect=[
                'Bt|h|start', 'Bt|h|start end|Et']):
            first = d.turn('test', 't', asyncio.Event())
            await anext(first)
            with self.assertRaises(TransportError):
                await anext(d.turn('other', 'u', asyncio.Event()))
            self.assertEqual([x async for x in first], ['h|start end'])
            with self.assertRaises(TransportError):
                await anext(d.turn('test', 't', asyncio.Event()))
            send.assert_called_once()

    async def test_managed_target_pin_survives_restart(self):
        import performance as perf
        with tempfile.TemporaryDirectory() as root:
            first = Desktop('sample')
            perf.bind_state(first, Path(root))
            def submit(_):perf.sending(first)
            with patch.object(first,'send',side_effect=submit), patch.object(first,'read',return_value='Bt|worker|ok|Et'):
                self.assertEqual([x async for x in first.turn('fixture','t',asyncio.Event())],['worker|ok'])
            self.assertFalse((Path(root)/'verify-delivery').exists())
            other = Desktop('different')
            perf.bind_state(other, Path(root))
            self.assertFalse(perf.health(other)['ready'])
            with patch.object(other,'send') as send:
                with self.assertRaises(TransportError):
                    await anext(other.turn('followup','u',asyncio.Event()))
                send.assert_not_called()
            self.assertNotIn('sample', (Path(root)/'transport-target').read_text())

    async def test_images_rejected_before_nonbrowser_transport(self):
        for d in (Desktop('sample'),Accessible('sample')):
            with patch.object(Desktop,'send') as send, patch('asyncio.create_subprocess_exec') as spawn:
                with self.assertRaisesRegex(TransportError,'images unsupported'):
                    await anext(getattr(d,'turn')('fixture','t',asyncio.Event(),images=[{'buffer':b'fixture'}]))
                send.assert_not_called()
                spawn.assert_not_called()

    async def test_cancel_before_send(self):
        cancel = asyncio.Event()
        cancel.set()
        for d in (Desktop('sample'), Browser(), Accessible('sample')):
            with patch.object(Desktop, 'send') as send, patch('asyncio.create_subprocess_exec') as spawn:
                with self.assertRaises(TransportError):
                    await anext(d.turn('test', 't', cancel))
                send.assert_not_called()
                spawn.assert_not_called()

    async def test_warm_worker_new_request_new_guard(self):
        import performance as perf
        d = Accessible('sample')
        d.command = [sys.executable, '-IB', '-c', '''
import json, sys, time
def emit(kind, **kw):
    print(json.dumps(dict(kind=kind,at=time.monotonic(),**kw)),flush=True)
emit('ready')
for i in range(2):
    request=json.loads(sys.stdin.readline())
    tag=request['tag']
    assert request['hash']=='sample' and request['prompt']==str(i) and tag==str(i)
    emit('prepared',tag=tag)
    assert json.loads(sys.stdin.readline())=={'submit':tag}
    emit('submitted',tag=tag)
    emit('text',tag=tag,value='B'+tag+'|worker|'+str(i)+'|E'+tag)
    emit('done',tag=tag)
sys.stdin.readline()
''']
        self.addAsyncCleanup(d.close)
        await d.warm()
        pid = d.proc.pid
        for i in range(2):
            values = [s async for s in d.turn(str(i), str(i), asyncio.Event())]
            self.assertEqual(values, ['worker|'+str(i)])
            self.assertEqual(pid, d.proc.pid)
        self.assertEqual(perf.health(d)['streaming'], 'final_only')
        self.assertTrue(perf.health(d)['warm'])

    async def test_cancel_after_paste_no_submit(self):
        d = Accessible('sample')
        d.command = [sys.executable, '-IB', '-c', '''
import json,sys,time
print('{"kind":"ready"}',flush=True)
sys.stdin.readline()
time.sleep(10)
''']
        self.addAsyncCleanup(d.close)
        await d.warm()
        event = asyncio.Event()
        asyncio.get_running_loop().call_later(.05, event.set)
        with self.assertRaises(TransportError):
            await asyncio.wait_for(anext(d.turn('fixture','t',event)), 1)
        self.assertIsNone(d.proc)
        self.assertIsNone(d.submitted_at)

    async def test_x11_focus_change_blocks_paste(self):
        d = Desktop('sample')
        calls = []
        d.locate = lambda: 'sample'
        d.selected = lambda: ''
        d.x = lambda *a: calls.append(a)
        d.put = lambda _: None
        d.get = lambda: 'fixture'
        with patch('transport.sleep'), patch.object(d, 'guard', side_effect=[None, None, TransportError('focus')]):
            with self.assertRaises(TransportError):
                d.send('fixture')
        self.assertNotIn(('key','ctrl+v'),calls)
        self.assertNotIn(('key','Return'),calls)
