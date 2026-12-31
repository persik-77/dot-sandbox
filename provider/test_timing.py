"""Offline regressions for Dot 0.7.3. No browser, sockets or worker threads."""
import asyncio
import os
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import provider_api
from core_state import Ledger
import timing
import performance as perf
from transport import Accessible, Browser, Desktop, TransportError


class Recovery(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_only_on_pinned_response(self):
        d=Browser();d.page=AsyncMock();d.existing_pin='bound';d.url='https://chatgpt.com/dots/fixture'
        d.boundary=AsyncMock();d.matches=lambda: True
        event=asyncio.Event();event.dot_detached=True
        with patch.dict(os.environ,DOT_STOP_OWN_TURN='1'):
            await d._stop_own(event,'tag','request',None)
            await d._stop_own(event,'tag','request','Bforeign|text')
            d.boundary.evaluate.assert_not_awaited()
            await d._stop_own(event,'tag','request','Btag|worker|in progress')
            await d._stop_own(event,'tag','request','Btag|worker|more')
            d.boundary.evaluate.assert_awaited_once()
            self.assertFalse(event.is_set())
            script=d.boundary.evaluate.call_args.args[0]
            subprocess.run(['node','-e',"""
const assert=require('node:assert/strict');
const fn=require('node:vm').runInThisContext('('+require('node:fs').readFileSync(0,'utf8')+')');
let clicks=0, opacity='0';const article={};
const button={closest:()=>article,parentElement:article,getBoundingClientRect:()=>({width:4,height:4,x:0,y:0}),
 contains:n=>n===button,getAttribute:()=>null,click:()=>clicks++};article.getAttribute=()=>null;
global.document={hasFocus:()=>true,querySelectorAll:()=>[button],elementFromPoint:()=>button};
global.location={href:'fixture'};global.getComputedStyle=x=>({visibility:'visible',opacity:x===article?opacity:'1'});
const b={reply:()=>({innerText:'Btag|worker|in progress',closest:()=>article})};
const args=['fixture','prompt','Btag|worker|in progress','|Etag'];
assert.equal(fn(b,args),false);assert.equal(clicks,0);opacity='1';assert.equal(fn(b,args),true);assert.equal(clicks,1);
"""],input=script,text=True,check=True,timeout=5)

    async def test_stalled_rearm_respects_route_timeout(self):
        d=Browser();d.page=AsyncMock();d.peer=Mock();d.existing_pin='bound'
        d.matches=lambda: True
        d._submit=AsyncMock();d.submitted_at=1
        d.wait_change=AsyncMock(side_effect=OSError())
        d._close_reader=AsyncMock()
        async def stalled(*args):await asyncio.sleep(2)
        d._open_reader=AsyncMock(side_effect=stalled)
        with patch('transport.route_limit',return_value=.1):
            start=time.monotonic()
            with self.assertRaises((TransportError,TimeoutError)):
                await anext(d._respond('q','tag',asyncio.Event(),None))
            self.assertLess(time.monotonic()-start,1)
        d._submit.assert_awaited_once()
        d._open_reader.assert_awaited_once()

    async def test_pinned_rearm_requires_live_boundary_and_echo(self):
        d=Browser();d.page=AsyncMock();d.existing_pin='bound';d.url='https://chatgpt.com/dots/fixture'
        d.boundary=AsyncMock();d.boundary.evaluate.return_value=0
        with self.assertRaises(TransportError):await d._open_reader('tag',True)
        d.boundary.evaluate.return_value=6
        with self.assertRaises(TransportError):await d._open_reader('tag',True,'exact')
        d.boundary.evaluate.return_value=0
        await d._open_reader('tag',True,'exact')
        self.assertEqual(d.page.evaluate_handle.call_args.args[1][-2:],[d.boundary,'exact'])


class Local(unittest.TestCase):
    def test_exact_observer_in_node(self):
        subprocess.run(['node', str(Path(__file__).with_suffix('.cjs'))],
                       input=timing.READER, text=True, timeout=5, check=True)

    def test_paste_never_replaces_pending_clipboard_with_probe(self):
        d=Desktop('fixture')
        d.x=Mock(); d.guard=lambda:None
        d.put=Mock(); d.get=lambda:'hi'
        d._paste_owner=17
        d._clipboard_owner=Mock(return_value=17)
        with patch('transport.sleep'):
            with self.assertRaises(TransportError):d.selected()
        d.put.assert_not_called()
        d._clipboard_owner=Mock(side_effect=[17,17,21,21])
        with patch('transport.sleep'):self.assertEqual(d.selected(),'hi')
        d.put.assert_not_called()

    def test_x11_early_ack_or_fail_closed(self):
        for copies, expected in [(['', 'hi', 'hi'],1), (['', 'h', 'hi','hi'],1), (['','foreign','hi','hi'],0),
                                 (['', 'h', 'h', 'h'],0), (['', 'hi','foreign'],0)]:
            d = Desktop('fixture')
            calls = []
            d.x = Mock(side_effect=lambda *a: calls.append(a))
            d.guard = lambda: None
            d.click_area = lambda index: None
            d.locate = lambda: d.url_hash
            d.put = lambda v: None
            d._clipboard_owner = lambda: 17
            d.get = lambda: 'hi'
            d.selected = iter(copies).__next__
            with patch('transport.sleep') as wait:
                if expected:
                    d.send('hi')
                    self.assertLess(sum(c.args[0] for c in wait.call_args_list), .28+.45)
                else:
                    with self.assertRaises(TransportError):d.send('hi')
            self.assertEqual(calls.count(('key','Return')),expected)
            self.assertEqual(calls.count(('key','ctrl+v')),1)


class Context(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.open()

    def open(self):
        self.db = Ledger(self.root)
        self.addCleanup(self.db.db.close)

    def save(self, k, scope, helper='worker', remote='parent'):
        self.db.enqueue(k, scope, 'digest', 'tag')
        self.db.stage(k, 'sending')
        self.db.stage(k, 'submitted')
        ctx = (scope, 2, 'history', 'profile', helper, 'chatcmpl-'+k, remote, False, '{}')
        self.db.complete(k, None, ctx, helper, remote)

    def test_recycled_helper_not_resumable_by_either_owner(self):
        self.save('one', 'Alice')
        self.save('two', 'Bob')
        self.assertIsNone(self.db.previous('Alice', 'parent'))
        self.assertIsNone(self.db.previous('Bob', 'parent'))
        self.db.db.close()
        self.open()
        self.save('three', 'Bob')
        self.assertIsNone(self.db.previous('Bob', 'parent'))
        self.save('four', 'Bob', 'new')
        self.assertEqual(self.db.previous('Bob', 'parent')[3], 'new')

    def test_valid_same_owner_only_and_no_result_cache(self):
        headers = {'X-Dot-Client':'hermes-'+'a'*24, 'X-Dot-Binding':'dot-auto', 'X-Dot-Conversation':'one'}
        owner = lambda h: provider_api.owner('fixture', h, 'u')
        scope = owner(headers)
        self.save('one', scope)
        self.save('two', scope)
        self.assertEqual(self.db.previous(scope, 'parent')[4], 'chatcmpl-two')
        self.assertIsNone(self.db.previous(scope, 'other'))
        for field, value in [('X-Dot-User','v'), ('X-Dot-Conversation','two'), ('X-Dot-Client','hermes-'+'b'*24)]:
            foreign = owner({**headers, field:value})
            self.assertIsNone(self.db.previous(foreign, 'parent'))
            self.assertFalse(self.db.helper_allowed(foreign, 'parent', 'worker'))
        self.assertIsNone(self.db.previous(None, 'parent'))
        self.assertEqual(self.db.one('SELECT count(result) FROM jobs'), (0,))
        self.db.forget(scope)
        self.assertIsNone(self.db.previous(scope, 'parent'))

    def test_context_must_belong_to_completed_dispatch(self):
        self.save('one', 'Alice')
        self.db.db.execute("UPDATE context070 SET scope='Bob'")
        self.assertIsNone(self.db.previous('Bob', 'parent'))

    def test_server_hook_only_exact_continuation_can_reuse(self):
        gate = self.db.accept_helper
        self.assertTrue(gate('Alice', 'parent', 'worker', None))
        self.save('one', 'Alice')
        self.assertTrue(gate('Alice', 'parent', 'worker', 'worker'))
        self.assertFalse(gate('Bob', 'parent', 'worker', None))
        self.assertIsNone(self.db.previous('Alice','parent'))
        self.assertFalse(gate('Alice', 'parent', 'worker', 'worker'))
        self.assertFalse(gate(None, 'parent', 'worker', None))
        self.assertFalse(gate('Alice', 'parent', 'wrong', 'worker'))
        self.assertTrue(gate('Alice', 'other', 'worker', None))
        self.save('two', 'Alice', 'different')
        self.assertFalse(gate('Alice', 'parent', 'different', None))

    def test_expired_unknown_or_forgotten_context_cannot_resume(self):
        self.save('one', 'Alice')
        self.db.db.execute('UPDATE context070 SET ts=0')
        self.assertIsNone(self.db.previous('Alice','parent'))
        self.save('two', 'Alice', 'other')
        self.db.stage('two','unknown')
        self.assertIsNone(self.db.previous('Alice','parent'))
        self.db.stage('two','inspected')
        self.save('three','Alice','fresh')
        self.db.forget('Alice')
        self.assertFalse(self.db.accept_helper('Alice','parent','fresh','fresh'))


class Observation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d = self.driver = Browser()
        d.url = 'https://chatgpt.com/dots/fixture'
        d.page = Mock(url=d.url)
        d.page.is_closed.return_value = False
        self.clock = 100.0

    async def test_warm_accessible_prepare_commit_and_echo(self):
        d = Accessible('parent')
        proc = Mock(returncode=None)
        proc.stdin.drain = AsyncMock()
        d.proc = proc
        d._spawn = AsyncMock(side_effect=AssertionError('unexpected cold start'))
        for tag in ('a','b'):
            events = [dict(kind='prepared'),dict(kind='submitted'),dict(kind='echo'),
                      dict(kind='text',value=f'B{tag}|worker|Hi|E{tag}'),dict(kind='done')]
            def read():
                return json.dumps(dict(events.pop(0),tag=tag,at=time.monotonic())).encode()
            proc.stdout.readline = AsyncMock(side_effect=read)
            self.assertEqual([s async for s in d.turn('hi',tag,asyncio.Event())],['worker|Hi'])
            self.assertEqual(json.loads(proc.stdin.write.call_args.args[0]),{'submit':tag})
            self.assertIs(d.proc,proc)
            times = perf.health(d)['last_ms']
            for name in ('worker_prepare','worker_start','echo','send_fence'):
                self.assertIsNotNone(times[name])

    def setup_page(self, events, lost=False):
        d = self.driver
        editor, send, reader = AsyncMock(), AsyncMock(), AsyncMock()
        editor.count.return_value = send.count.return_value = 1
        editor.element_handle.return_value.evaluate.return_value = True
        send.element_handle.return_value.evaluate.return_value = True
        d.guard = AsyncMock()
        d.has_attachments = AsyncMock(return_value=False)
        d.page.locator.side_effect = [editor,send]
        d.page.evaluate_handle = AsyncMock(return_value=reader)
        d.page.evaluate = AsyncMock(side_effect=[False,True,ConnectionError() if lost else True])
        reader.evaluate.side_effect = [*events,None]
        return reader

    async def test_probe_rechecks_binding_and_composer(self):
        d = self.driver
        for dirty,drift,ready in [(False,False,True),(True,False,False),(False,True,False)]:
            login,editor,stop,profile = [AsyncMock() for _ in range(4)]
            login.count.return_value = stop.count.return_value = 0
            editor.count.return_value = profile.count.return_value = 1
            editor.is_editable.return_value = editor.evaluate.return_value = True
            d.page.locator.side_effect = [login,editor,stop,profile]
            d.page.evaluate = AsyncMock(return_value=True)
            d.has_attachments = AsyncMock(return_value=dirty)
            with patch.object(d,'matches',side_effect=[True,not drift]):
                await d.probe()
            self.assertEqual(d.available(),ready)

    async def test_real_submit_path_repeated_greetings_no_replay(self):
        d = self.driver
        for tag,answer in [('x','A'),('y','B')]:
            reader = self.setup_page(['B'+tag+'|w|'+answer+'|E'+tag])
            with perf.request_scope(d):
                result = [s async for s in d.turn('hi',tag,asyncio.Event())]
                self.assertEqual(result,['w|'+answer])
                perf.mark('first_visible')
                perf.mark('first_write')
                with perf.stage('ledger_complete'):pass
            self.assertIsNone(d._reader)
            reader.dispose.assert_awaited_once()
            self.assertIs(d.page.evaluate.call_args.args[1][-2], reader)
            self.assertIsNone(d.page.evaluate.call_args.args[1][-1])  # no existing-chat boundary in this fixture
            self.assertEqual(d.page.evaluate_handle.call_args.args[0], timing.READER)
            self.assertEqual(sum('button.click()' in c.args[0] for c in d.page.evaluate.call_args_list),1)
            times = provider_api.public_health(perf.health(d),perf,provider_api.MODELS)['last_ms']
            for name in ('preflight','fill','send_guard','send_fence','click_ack','terminal','request_end',
                         'first_visible','first_write','ledger_complete'):
                self.assertIsNotNone(times[name],name)
            self.assertGreaterEqual(times['first_write'],times['first_visible'])
        self.assertEqual(perf.health(d)['samples'],2)

    async def test_missing_ack_never_backdates_transfer_or_resubmits(self):
        d = self.driver
        reader = self.setup_page(['Bt|worker|A', 'Bt|worker|AB|Et'],lost=True)
        stream = d.turn('hi','t',asyncio.Event())
        self.assertEqual(await anext(stream),'worker|A')
        self.assertEqual(reader.evaluate.await_count,1)
        self.assertEqual([x async for x in stream],['worker|AB'])
        self.assertIsNone(perf.health(d)['last_ms']['submit_to_helper'])
        self.assertFalse(perf.stats(d).pending)
        self.assertEqual(d.page.evaluate.await_count,3)
        reader.dispose.assert_awaited_once()

    async def test_abort_detaches_observer_and_keeps_fence(self):
        d = self.driver
        reader = self.setup_page(['Bt|worker|A'])
        stream = d.turn('hi','t',asyncio.Event())
        self.assertEqual(await anext(stream),'worker|A')
        await stream.aclose()
        reader.dispose.assert_awaited_once()
        self.assertIsNone(d._reader)
        self.assertTrue(perf.health(d)['pending_verification'])

    async def turn(self, events, cancel=None):
        d = self.driver
        async def submit(*args, **kwargs):
            perf.sending(d)
            self.clock = d.submitted_at = 101.047
        async def change(*args):
            self.clock, value = events.pop(0)
            return value
        with patch.object(d, '_submit', submit), patch.object(d, 'wait_change', change):
            return [x async for x in d.turn('hi', 't', cancel or asyncio.Event())]

    async def test_real_trace_arithmetic_no_synthetic_delta(self):
        d = self.driver
        with patch('performance.time', monotonic=lambda: self.clock), patch('transport.time', monotonic=lambda: self.clock):
            with perf.request_scope(d):
                self.clock = 100.028
                self.assertEqual(await self.turn([(115.499, 'Bt|worker|Hi|Et')]), ['worker|Hi'])
                self.clock = 115.513
        health = perf.health(d)
        self.assertEqual(health['streaming'], 'final_only')
        times = health['last_ms']
        self.assertEqual(times['before_driver'], 28)
        self.assertEqual(times['transfer'], 1019)
        self.assertEqual(times['helper_seen'], 15499)
        self.assertEqual(times['submit_to_helper'], 14452)
        self.assertEqual(times['submit_to_text'], 14452)
        self.assertEqual(times['request_end'], 15513)
        self.assertIsNone(times['first_write'])
        self.assertNotIn('worker|Hi', json.dumps(health))

    async def test_end_marker_only_change_still_times_terminal(self):
        with patch('performance.time', monotonic=lambda: self.clock), patch('transport.time', monotonic=lambda: self.clock):
            result = await self.turn([(101.5, 'Bt|'), (102, 'Bt|worker|A'), (103, 'Bt|worker|AB|E'), (104, 'Bt|worker|AB|Et')])
        self.assertEqual(result, ['worker|A', 'worker|AB'])
        health = perf.health(self.driver)
        self.assertEqual(health['streaming'], 'incremental')
        self.assertEqual(health['last_ms']['first_frame'], 1500)
        self.assertEqual(health['last_ms']['first_text'], 2000)
        self.assertEqual(health['last_ms']['terminal'], 4000)

    async def test_rewrite_never_completes(self):
        with self.assertRaises(TransportError):
            await self.turn([(102, 'Bt|worker|A'), (103, 'Bt|worker|B|Et')])
        self.assertTrue(perf.health(self.driver)['pending_verification'])
        self.assertEqual(perf.health(self.driver)['samples'], 0)
