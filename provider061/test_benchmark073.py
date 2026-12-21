"""Offline boundary tests only. No listener, browser, credentials or background workers."""
from contextlib import contextmanager
from http.client import HTTPResponse, IncompleteRead
import io
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock, patch

import benchmark073 as gate
import perf073
import performance070 as perf
import server
import test_auto073 as auto
import transport


BENCH = {'X-Dot-Benchmark':'073','X-Dot-Client':'hermes-'+'d'*24}
QUESTIONS = list(gate.schedule())


class Observed(unittest.IsolatedAsyncioTestCase):
    frames: list[bytes]
    d: Any
    asyncSetUp = auto.Routes.asyncSetUp
    open = auto.Routes.open
    send = auto.Routes.send
    source = auto.Routes.source

    def reader(self, answer, direct=False):
        # Real Browser Python path and ledger; scripted Playwright boundary only.
        self.d.page.evaluate.side_effect = [False, True, True]
        async def open_reader(script, args):
            mark, end = args[:2]
            name = 'DIRECT:'+mark[1:-1] if direct else 'PRIVATE_CHILD'
            start = mark + name + '|'
            snapshots = [dict(value=start+answer[0], ms=dict(dom_first=10,dom_hold=0,dom_last=10,dom_terminal=None)),
                         dict(value=start+answer+end, ms=dict(dom_first=10,dom_hold=0,dom_last=200,dom_terminal=200)), None]
            async def change(*_):
                self.clock += .01 if len(snapshots)==3 else .19 if len(snapshots)==2 else 0
                return snapshots.pop(0)
            return SimpleNamespace(evaluate=change,dispose=AsyncMock())
        self.d.page.evaluate_handle = AsyncMock(side_effect=open_reader)

    async def test_real_scope_and_terminal_metrics(self):
        self.clock = 100.0
        for mod in (perf,transport):
            self.enterContext(patch.object(mod,'time',monotonic=lambda:self.clock))
        self.assertTrue((await self.send(path='/health'))['benchmark073'])
        previous, history = None, []
        for trial in QUESTIONS[:3]:
            start = self.clock
            self.reader(trial.answers[0],not trial.effort)
            head = {**BENCH,'Idempotency-Key':trial.scenario}
            if previous:head['X-Dot-Benchmark-Previous'] = previous[0]
            body = trial.body(history)
            response = await self.send(body,path=auto.HERMES,**head)
            frames = self.frames
            self.assertIs(self.d.page.evaluate_handle.call_args.args[1][5], True)  # benchmark flag precedes boundary and prompt
            path = '/v1/requests/'+trial.scenario
            self.assertNotIn('benchmark',await self.send(path=path,**{'X-Dot-Client':BENCH['X-Dot-Client']}))
            await self.send(None,404,path=path,**{**BENCH,'X-Dot-Binding':'other'})
            status = await self.send(path=path,**BENCH)
            self.assertNotIn('PRIVATE_CHILD',json.dumps(status)+self.out.getvalue()+json.dumps(response))
            self.assertEqual(status['benchmark']['ms']['request_end'],200)
            ans = gate.Answer(trial)
            for i,frame in enumerate(frames):
                ans.event(frame[:-2],start+.02 if i<2 and trial.effort else start+.21)
            row = gate.validate(ans,status,previous,start,start+.22)
            self.assertEqual(row['incremental'],bool(trial.effort))
            self.assertNotIn('helper',status['benchmark']['ms'])
            if trial.scenario == 'ordinary':
                previous = status['id'],status['benchmark']['helper']
                history = body['messages']+[dict(role='assistant',content=ans.text)]
                await self.send(body,409,path=auto.HERMES,**head)  # no cached measurement
                await self.send(body,409,path=auto.HERMES,**{k:v for k,v in head.items() if k!='X-Dot-Benchmark'})
            self.clock += 1
        self.assertNotIn('benchmark',await self.send(path='/v1/requests/ordinary',**BENCH))
        self.assertNotIn(previous[1],json.dumps(await self.send(path='/health')))
        self.assertEqual(self.d.page.evaluate.await_count,9)

    async def test_no_fresh_fallback_for_unproved_followup(self):
        self.source(['new|unexpected'])
        h = {**BENCH,'Idempotency-Key':'missing','X-Dot-Benchmark-Previous':'chatcmpl-'+'0'*64}
        await self.send(QUESTIONS[1].body([]),409,path=auto.HERMES,**h)
        self.assertFalse(self.turns)

    async def test_benchmark_never_retries_even_positively_unsent(self):
        class Unsent(transport.TransportError):
            definitely_unsent = True
        self.d._submit = AsyncMock(side_effect=Unsent())
        h = {**BENCH,'Idempotency-Key':'once'}
        await self.send(QUESTIONS[1].body([]),503,path=auto.HERMES,**h)
        status = await self.send(path='/v1/requests/once',**BENCH)
        self.assertEqual((status['stage'],status['attempts']),('unsent',1))
        self.assertNotIn('benchmark',status)
        self.d._submit.assert_awaited_once()

    async def test_unbound_browser_cannot_start(self):
        self.d.bound_page = None
        self.source(['new|unexpected'])
        self.assertFalse((await self.send(path='/health'))['benchmark073'])
        await self.send(QUESTIONS[1].body([]),409,path=auto.HERMES,**BENCH,**{'Idempotency-Key':'unbound'})
        self.assertFalse(self.turns)

    async def test_unknown_helper_is_not_an_identity(self):
        self.source(['UNKNOWN|55','UNKNOWN|55 11'])
        with self.assertLogs(level='WARNING'):
            await self.send(QUESTIONS[1].body([]),409,path=auto.HERMES,**BENCH,**{'Idempotency-Key':'unproved'})
        state=await self.send(path='/v1/requests/unproved',**BENCH)
        self.assertEqual((state['stage'],state['attempts']),('unknown',1))
        self.assertNotIn('benchmark',state)
        self.assertTrue(perf.stats(self.d).pending)


class Reader(unittest.TestCase):
    def test_animation_reveal_and_buffer_delay(self):
        subprocess.run(['node','--single-threaded','--v8-pool-size=1',str(Path(__file__).with_name('test_reveal073.cjs'))],
                       input=perf073.READER,text=True,timeout=5,check=True)


class Fixture:
    """In-memory protocol oracle; never exposed as a benchmark input."""
    def __init__(self):
        self.posts = []
        self.gets = []
        self.now = 1000.
        self.delay = lambda t: 1.
        self.modify = lambda t,s,e: None

    def get(self,path,headers):
        if path == '/health':
            return dict(ready=True,browser=True,authorized=True,transport='Browser',benchmark073=True,last_error=None,
                        queue_length=0,busy=False,pending_verification=False)
        self.gets.append(path)
        assert path == '/v1/requests/'+self.posts[-1]['Idempotency-Key']
        assert headers['X-Dot-Binding'] == self.posts[-1]['X-Dot-Binding']
        return self.status

    @contextmanager
    def request(self,path,headers,payload):
        t = QUESTIONS[len(self.posts)]
        b = json.loads(payload)
        assert path == gate.CHAT and b['stream'] and b['messages'][-1]['content'] == t.question
        assert server.prepare(b,hermes=True)[-2:] == (gate.ASTRA if t.effort else None,t.effort)
        warm, direct = t.scenario == 'followup', not t.effort
        if warm:
            assert headers['X-Dot-Binding'] == self.posts[-1]['X-Dot-Binding']
            assert headers['X-Dot-Benchmark-Previous'] == self.status['id']
            assert b['messages'][:-1] == self.history
        else:
            assert len(b['messages']) == 1 and 'X-Dot-Benchmark-Previous' not in headers
        self.posts.append(headers)
        self.history = b['messages'] + [dict(role='assistant',content=t.answers[0])]
        ident = 'chatcmpl-'+format(len(self.posts),'064x')
        name = None if direct else format(t.index+(10 if t.scenario=='difficult' else 0),'064x')
        ms = dict(history=1,queue=1,attachments=1,before_driver=10,transfer=10,send_guard=1,send_fence=1,
                  preflight=1,fill=1,click_ack=2,first_frame=120,first_text=120,submit_to_text=100,
                  helper_seen=None if direct else 120,submit_to_helper=None if direct else 100,
                  first_visible=320 if direct else 120,first_write=321 if direct else 121,
                  dom_first=100,dom_last=300,dom_terminal=300,dom_hold=0,terminal=320,full=320,
                  ledger_complete=1,request_end=325)
        proof = dict(transport='Browser',warm=True,start=self.now+self.delay(t)-.15,ms=ms,
                     previous=self.status['id'] if warm else None,helper=name,streaming='incremental')
        self.status = dict(stage='complete',attempts=1,id=ident,benchmark=proof)
        dot = dict(requested_model=gate.ASTRA if not direct else None,requested_effort=t.effort,resumed=warm,
                   confirmed_model=None,confirmed_effort=None,attachments=[],text_deltas=1 if direct else 2,
                   streaming='single-text-delta' if direct else 'observed-prefixes',source='multiple-prefixes')
        if t.model == gate.AUTO:dot.update(auto=True,route='dot-direct' if direct else 'dot-helper')
        def chunk(delta,stop=None):
            return dict(object='chat.completion.chunk',id=ident,model=t.model,created=123,
                        choices=[dict(index=0,delta=delta,finish_reason=stop)])
        parts = [t.answers[0]] if direct else t.answers[0].split(' ',1)
        if not direct:parts[1] = ' '+parts[1]
        events = [chunk(dict(role='assistant')),*(chunk(dict(content=p)) for p in parts),dict(chunk({},'stop'),dot=dot)]
        self.modify(t,self.status,events)
        data = [b'data: '+json.dumps(e).encode()+b'\n\n' for e in events]+[b'data: [DONE]\n\n']
        self.now = proof['start'] + .01
        def read(_):
            if not data:return b''
            if len(data) == 4:self.now = proof['start']+.15
            if len(data) == 3:self.now = proof['start']+.35
            return data.pop(0)
        yield SimpleNamespace(headers=Mock(get_content_type=lambda:'text/event-stream'),chunked=True,read1=read)


class Gate(unittest.TestCase):
    def execute(self,fixture):
        self.records=[]
        with patch.object(gate,'emit',side_effect=lambda **v:self.records.append(v)), \
             patch.object(gate,'time',monotonic=lambda:fixture.now,sleep=lambda _:None):
            return gate.run(fixture)

    def test_complete_ordered_matrix_and_no_sensitive_logs(self):
        f=Fixture()
        self.assertTrue(self.execute(f))
        self.assertEqual(len(f.posts),40)
        self.assertEqual(len(set(f.gets)),40)
        self.assertEqual(len({t.question for t in QUESTIONS}),40)
        self.assertEqual([r['incremental'] for r in self.records[-4:]],[0,10,10,10])
        log = json.dumps(self.records)
        for secret in ('chatcmpl-',gate.LABEL,'pencils',f.status['benchmark']['helper']):
            self.assertNotIn(secret,log)

    def test_no_benchmark_from_bad_status_or_source(self):
        for corrupt in (lambda s,e:s.update(stage='unknown'),lambda s,e:s.update(attempts=2),
                        lambda s,e:s.update(attempts=True),lambda s,e:s.pop('benchmark'),
                        lambda s,e:s.update(error={}),lambda s,e:e[-1]['dot'].update(error='unknown'),
                        lambda s,e:s['benchmark']['ms'].update(dom_terminal=999999),
                        lambda s,e:s['benchmark']['ms'].update(first_visible=290),
                        lambda s,e:s['benchmark']['ms'].update(first_write=None),
                        lambda s,e:s['benchmark']['ms'].update(transfer=float('nan')),
                        lambda s,e:s.update(id='other'),lambda s,e:e[-1]['dot'].update(streaming='cached-final'),
                        lambda s,e:e[-1]['dot'].update(requested_effort='low'),lambda s,e:e.pop(),
                        lambda s,e:e.insert(1,e[0]),lambda s,e:e[1].update(id='chatcmpl-'+'f'*64),
                        lambda s,e:e[1]['choices'][0]['delta'].update(content='Thinking...'),
                        lambda s,e:e[1]['choices'][0]['delta'].update(content='0'),lambda s,e:e[1].update(error={})):
            f=Fixture()
            f.modify=lambda t,s,e:corrupt(s,e) if t.scenario=='ordinary' else None
            with self.assertRaises((gate.Invalid,KeyError)):
                self.execute(f)
            self.assertEqual((len(f.posts),len(f.gets)),(2,2))

    def test_no_reused_evidence_or_wrong_helper(self):
        for case in ('id','helper','link','fresh','resume'):
            f=Fixture()
            def modify(t,s,e):
                if case=='id' and t.scenario=='ordinary':
                    s['id']='chatcmpl-'+format(1,'064x')
                    for event in e:event['id']=s['id']
                if t.scenario=='followup':
                    if case=='helper':s['benchmark']['helper']='e'*64
                    if case=='link':s['benchmark']['previous']=None
                    if case=='resume':e[-1]['dot']['resumed']=False
                if case=='fresh' and t.scenario=='difficult':s['benchmark']['helper']=format(1,'064x')
            f.modify=modify
            with self.assertRaises(gate.Invalid):self.execute(f)
            self.assertLessEqual(len(f.posts),4)

    def test_single_delayed_or_buffered_not_incremental(self):
        for mode in ('final','late','same'):
            f=Fixture()
            def modify(t,s,e):
                if t != QUESTIONS[1]:return
                if mode=='final':
                    e[1]['choices'][0]['delta']['content']=t.answers[0]
                    e.pop(2)
                    e[-1]['dot'].update(text_deltas=1,source='final-only',streaming='single-text-delta')
                    s['benchmark']['streaming']='final_only'
                else:s['benchmark']['ms']['dom_last']=120 if mode=='late' else 100
            f.modify=modify
            self.assertFalse(self.execute(f))
            self.assertEqual(self.records[-3]['incremental'],9)

    def test_median_not_mean_or_fastest_subset(self):
        for slow,expected in [(4,True),(5,False)]:
            f=Fixture()
            f.delay=lambda t:16 if t.scenario=='ordinary' and t.index<=slow else 1
            self.assertEqual(self.execute(f),expected)
            self.assertAlmostEqual(self.records[-3]['median_first_ms'],1000 if expected else 8500)
        for subset in (QUESTIONS[:-1], QUESTIONS[:1]*2):
            with patch.object(gate,'schedule',return_value=subset), self.assertRaises(gate.Invalid):
                self.execute(Fixture())

    def test_interruption_gets_one_lookup_never_a_retry(self):
        f=Fixture()
        f.modify=Mock(side_effect=ConnectionError('PRIVATE'))
        with self.assertRaises(ConnectionError):self.execute(f)
        self.assertEqual((len(f.posts),len(f.gets)),(1,1))
        self.assertNotIn('PRIVATE',json.dumps(self.records))

    def test_fragmented_data_and_coalesced_events(self):
        f=Fixture()
        with f.request(gate.CHAT,{'Idempotency-Key':'a','X-Dot-Binding':'c'},json.dumps(QUESTIONS[0].body([]))) as r:
            raw=b''.join(iter(lambda:r.read1(128), b''))
        for size in (1,7,len(raw)):
            stream=io.BytesIO(raw)
            a=gate.Answer(QUESTIONS[0])
            a.read(SimpleNamespace(read1=lambda _:stream.read(size)))
            self.assertTrue(a.done)
        for bad in (raw[:-1],raw+b'data: [DONE]\n\n',raw+raw):
            with self.assertRaises(gate.Invalid):gate.Answer(QUESTIONS[0]).read(io.BytesIO(bad))

    def test_http_client_on_memory_stream_only(self):
        # Exercise the actual stdlib chunk decoder and the one-shot adapter.
        trial=QUESTIONS[0]
        payload=json.dumps(trial.body([])).encode()
        with Fixture().request(gate.CHAT,{'Idempotency-Key':'a','X-Dot-Binding':'c'},payload) as r:
            data=b''.join(iter(lambda:r.read1(128), b''))
        preamble=b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n'
        stream=preamble + b''.join(b'%x\r\n'%len(p)+p+b'\r\n' for p in (data[:9],data[9:]))
        dot=gate.LocalDot.__new__(gate.LocalDot)
        dot.port,dot.home,dot.auth=12345,None,'fixture'
        with patch.object(gate,'HTTPConnection') as factory:
            conn=factory.return_value
            dot.connect=Mock(side_effect=ConnectionError())
            with self.assertRaises(ConnectionError),dot.request(gate.CHAT,{},payload):self.fail()
            conn.request.assert_not_called()
            dot.connect=Mock()
            for ending in (b'0\r\n\r\n',b''):
                wire=HTTPResponse(Mock(makefile=lambda *_:io.BytesIO(stream+ending)))
                wire.begin()
                conn.getresponse.return_value=wire
                with dot.request(gate.CHAT,{},payload) as response:
                    a=gate.Answer(trial)
                    if ending:
                        a.read(response)
                        self.assertTrue(a.done)
                    else:
                        with self.assertRaises(IncompleteRead):a.read(response)
            self.assertEqual(conn.request.call_count,2)
            self.assertEqual(conn.close.call_count,3)

    def test_truncation_duplicate_fields_and_label(self):
        with self.assertRaises(gate.Invalid):gate.parse(b'{"a":1,"a":2}')
        for raw in (b'',b'data: [DONE]\n\n',b'data: partial'):
            with self.assertRaises(gate.Invalid):gate.Answer(QUESTIONS[0]).read(io.BytesIO(raw))
        a=gate.Answer(QUESTIONS[0])
        def push(at,delta):
            event=dict(id='chatcmpl-'+'0'*64,created=1,object='chat.completion.chunk',model=gate.AUTO,
                       choices=[dict(index=0,delta=delta,finish_reason=None)])
            a.event(b'data: '+json.dumps(event).encode(),at)
        push(1,dict(role='assistant'))
        for i,v in enumerate([' ','[Dot',' direct] ','H','ello!'],2):push(i,dict(content=v))
        self.assertEqual((a.first,a.last),(5,6))
