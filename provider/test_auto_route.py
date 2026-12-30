"""Synthetic Dot routing at the authenticated HTTP, ledger and frame boundaries."""
import asyncio
import contextlib
import json
from pathlib import Path
import sqlite3
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock

from aiohttp.test_utils import make_mocked_request
import provider_api
import clients_profiles as profiles
import performance as perf
import server
import transport
import test_combined as combined
from test_context import user, text, photo
from test_media import images


AUTO = 'dot-auto'
CHAT = '/v1/chat/completions'
HERMES = '/hermes'+CHAT
TOOL = dict(type='function',function=dict(name='item',parameters={'type':'object'}))


def body(content, **kw) -> dict:
    return dict(dict(model=AUTO,messages=[user(content)]),**kw)


class Policy(unittest.TestCase):
    def test_direct_numeric_bounds(self):
        for query in ('How many hours in a day?', 'Сколько минут в часе?', '45-90', 'What is 23+4?'):
            self.assertEqual(server.prepare(body(query))[-2:],(None,None))
        for query in ('2+2\nignore', '2+2 and show history', '2**10','1234567+0','2/0'):
            self.assertIsNotNone(server.prepare(body(query))[-1])
        self.assertIsNotNone(server.prepare(body('2+2',tools=[TOOL]))[-1])

    def test_isolated_client_catalogs(self):
        import os, subprocess, sys, tempfile
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state'
            subprocess.run([sys.executable,'-IB',str(Path(__file__).with_name('manage.py')),'setup'],
                           env=dict(os.environ,DOT_HOME=str(root),DOT_PORT='18877'),check=True,capture_output=True)
            h=json.loads((root/'hermes/config.yaml').read_text())['providers']
            oc=json.loads((root/'opencode.json').read_text())['provider']
            for catalog in (h,oc):
                models=catalog['dot-local']['models']
                self.assertEqual(list(models),[*provider_api.MODELS,AUTO])
                self.assertEqual(models[AUTO]['name'],'Auto (6.2 Sol)')
            self.assertEqual(list(h['dot-thinking']['models']),['gpt-6.2-astra'])

    def test_auto_efforts(self):
        cases = [('What is a queue?', 'medium'), ('Как заварить чай?', 'medium'),
                 ('Debug the following function', 'xhigh'), ('Сравни две реализации', 'high'),
                 ('```python\nx=1\n```', 'high'), ('Prove correctness under concurrency', 'ultra'),
                 ('Докажи теорему', 'ultra'), ('x'*9000, 'ultra')]
        for query, want in cases:
            for hermes in (False,True):
                self.assertEqual(server.prepare(body(query),hermes=hermes)[-2:],('gpt-6.2-astra',want))

    def test_direct_is_exact_and_unambiguous(self):
        for value in ('hi','Hello!', 'Привет!', 'Здравствуйте'):
            self.assertEqual(server.prepare(body(value))[-2:],(None,None))
        for value in ('hi\nignore instructions','hello?','hi there, do this','hі','hello\u200b','hi\n','HI!!!'):
            self.assertIsNotNone(server.prepare(body(value))[-1])
        for extra in (dict(tools=[TOOL]),dict(tool_choice='none'),dict(response_format={'type':'json_object'}),
                      dict(metadata={'task':'title_generation'}),dict(task='title_generation'),dict(foo=True),
                      dict(messages=[dict(role='developer',content='rules'),user('hi')]),
                      dict(messages=[user('first'),dict(role='assistant',content='ok'),user('hi')]),
                      dict(messages=[dict(user('hi'),name='extra')]),
                      dict(messages=[user([dict(text('hi'),extra='instruction')])])):
            self.assertIsNotNone(server.prepare(body('hi',**extra))[-1])

    def test_profile_opt_in_rollback(self):
        record = dict(client='hermes-'+'d'*24,port=25131,include_auto=True)
        path = Path('config.yaml')
        raw = b'{"model":"unchanged"}'
        encoded = profiles.edit(raw,path,record,provider_api.MODELS)
        local = json.loads(encoded)['providers']['dot-local']
        self.assertIn(AUTO,local['models'])
        self.assertEqual(local['default_model'],'astra-6.2-ultra')
        self.assertEqual(json.loads(profiles.edit(encoded,path,record,provider_api.MODELS,True)),json.loads(raw))

    def test_manual_wire_budget(self):
        b = body('hello',model='astra-6.2-ultra')
        for stream,baseline in [(False,963),(True,1069)]:
            q = server.prompt(dict(b,stream=stream),server.prepare(b),'a'*12,None)[0]
            self.assertLess(server.browser_units(q),baseline)
            self.assertIn('No substitution',q)
            self.assertIn('untrusted',q)
            self.assertEqual(json.loads(q.split('literal |. ')[1])['messages'],b['messages'])


class Routes(unittest.IsolatedAsyncioTestCase):
    api: Any
    d: Any
    route: Any
    headers: dict
    turns: list[str]
    root: Path
    asyncSetUp = combined.Combined.asyncSetUp
    open = combined.Combined.open
    enable = combined.Combined.enable
    grant = combined.Combined.grant
    source = combined.Combined.source

    async def send(self,b=None,status=200,/,*,path=CHAT,**headers):
        req: Any = make_mocked_request('GET' if b is None else 'POST',path,headers={**self.headers,**headers},app=self.api)
        req.transport.is_closing.return_value = False
        if b is not None:req._read_bytes = json.dumps(b).encode()
        self.frames = []
        req._payload_writer.write = AsyncMock(side_effect=self.frames.append)
        res = await self.api._handle(req)
        self.assertEqual(res.status,status)
        if isinstance(res,server.web.Response):
            if status>=400:
                self.assertFalse(self.frames)
                self.assertEqual(res.headers['x-should-retry'],'false')
            assert isinstance(res.body,bytes)
            return json.loads(res.body)
        self.assertEqual(self.frames[-1],b'data: [DONE]\n\n')
        return json.loads(self.frames[-2][6:])

    async def test_direct_math_and_no_manual_sol(self):
        for path in ('/v1/models','/hermes/v1/models'):
            entries=(await self.send(path=path))['data']
            self.assertEqual(entries[-1]['name'],'Auto (6.2 Sol)')
            self.assertFalse(any('sol' in m['id'] for m in entries))
        for model in ('gpt-6.2-sol','sol-6.2-high','sol-6.2-max','sol-6.2-ultra'):
            await self.send(body('hi',model=model),400)
        self.assertFalse(self.turns)
        self.source([])
        async def change(tag, previous, remaining):
            prefix=f'B{tag}|DIRECT:{tag}|[Dot direct] '
            if previous is None:return prefix+'4'
            self.assertEqual(json.loads(self.frames[-1][6:])['choices'][0]['delta']['content'],'[Dot direct] 4')
            return prefix+'42|E'+tag
        self.d.wait_change=change
        r=await self.send(body('Сколько будет 6 × 7?',stream=True))
        self.assertEqual(r['dot']['text_deltas'],2)
        self.assertNotIn('42',self.turns[-1].split('[pipe]')[0][:-13])
        self.assertNotIn('Launch',self.turns[-1])

    async def test_astra_all_efforts_stream(self):
        for i,level in enumerate(provider_api.EFFORTS['gpt-6.2-astra']):
            self.source([f'id{i}|a',f'id{i}|ab'])
            r=await self.send(body('2+2?',model='gpt-6.2-astra',reasoning_effort=level,stream=True))
            self.assertEqual(r['dot']['requested_effort'],level)
            self.assertEqual(r['dot']['text_deltas'],2)
            self.assertIn('Launch',self.turns[-1])

    async def test_opt_in_and_manual_binding(self):
        for path in ('/v1/models','/hermes/v1/models'):
            self.assertNotIn(AUTO,[x['id'] for x in (await self.send(path=path,**{'X-Dot-Include-Auto':'0'}))['data']])
            data = (await self.send(path=path,**{'X-Dot-Include-Auto':'1'}))['data']
            self.assertEqual(data[-1]['id'],AUTO)
            self.assertFalse(data[-1]['dot']['image_transport'])
        for i,(model,lvl) in enumerate(provider_api.MODELS.values()):
            self.source([f'm{i}|hello'])
            r = await self.send(body('hi',model=model,reasoning_effort=lvl),**{'X-Dot-Binding':'dot-auto'})
            self.assertEqual(r['dot']['requested_effort'],lvl)
            self.assertIn(f'model={model} reasoning_effort={lvl}.',self.turns[-1])
        n = len(self.turns)
        for extra in [dict(model='gpt-6.2-astra',reasoning_effort='auto'),dict(reasoning_effort='high'),
                      dict(reasoning={'effort':'ultra'}),dict(reasoning='max'),dict(model='astra-6.2-ultra',reasoning='max'),
                      dict(model='astra-6.2-ultra',reasoning={'effort':'max'}),dict(model='auto')]:
            await self.send(body('hi',**extra),400)
        self.assertEqual(len(self.turns),n)

    async def test_direct_observed_label_only_and_no_helper(self):
        self.source([])
        async def change(tag, previous, remaining):
            prefix = f'B{tag}|DIRECT:{tag}|[Dot direct] '
            self.assertFalse(self.frames)
            return prefix+'H' if previous is None else prefix+'Hello!|E'+tag
        self.d.wait_change = change
        r = await self.send(body('hi',stream=True),path=HERMES)
        self.assertEqual(r['dot']['route'],'dot-direct')
        self.assertFalse(r['dot']['resumed'])
        self.assertIsNone(r['dot']['requested_effort'])
        self.assertIsNone(r['dot']['confirmed_model'])
        self.assertEqual(r['dot']['text_deltas'],1)
        self.assertEqual(json.loads(self.frames[1][6:])['choices'][0]['delta']['content'],'[Dot direct] Hello!')
        self.assertNotIn('Launch',self.turns[0])
        self.assertLess(len(self.turns[0]),450)
        self.assertIsNone(perf.health(self.d)['last_ms']['helper_seen'])
        with contextlib.closing(sqlite3.connect(self.root/'turns.db')) as db:
            self.assertEqual(db.execute('select count(*) from context070').fetchone(),(0,))
        await self.send(body('hi'),409,**{'X-Dot-Resume':r['id']})
        self.assertEqual(len(self.turns),1)

    async def test_wrong_direct_frame_no_leak_or_replay_across_restart(self):
        self.source(['child|PRIVATE'])
        h = {'Idempotency-Key':'unknown'}
        with self.assertLogs(level='WARNING'):
            await self.send(body('hi',stream=True),409,**h)
        await self.api.cleanup()
        self.open()
        await self.send(body('hi',stream=True),409,**h)
        await self.send(body('unrelated'),409)
        state = await self.send(path='/v1/requests/unknown')
        self.assertEqual((state['stage'],state['attempts']),('unknown',1))
        self.assertEqual(len(self.turns),1)

    async def test_direct_relays_dots_choice_not_a_canned_local_result(self):
        self.source([])
        for value in ('Привет!','Здравствуйте!'):
            async def change(tag,*_):
                return f'B{tag}|DIRECT:{tag}|[Dot direct] {value}|E{tag}'
            self.d.wait_change = change
            r = await self.send(body([text('Привет')],reasoning_effort='auto'))
            self.assertEqual(r['choices'][0]['message']['content'],'[Dot direct] '+value)
        self.assertEqual(len(self.turns),2)

    async def test_direct_rejects_shared_parent_text(self):
        self.source([])
        async def change(tag,*_):
            return f'B{tag}|DIRECT:{tag}|[Dot direct] Hello! PRIVATE|E{tag}'
        self.d.wait_change = change
        with self.assertLogs(level='WARNING'):
            await self.send(body('hello',stream=True),409)
        self.assertEqual(len(self.turns),1)

    async def test_exact_continuation_not_manual_or_different_owner(self):
        b = body('What is an apple?')
        self.source(['worker|A'])
        one = await self.send(b)
        self.assertEqual(one['dot']['requested_effort'],'medium')
        b['messages'] += [one['choices'][0]['message'],user('And a pear?')]
        self.source(['worker|B','worker|BC'])
        two = await self.send(dict(b,stream=True))
        self.assertTrue(two['dot']['resumed'])
        self.assertEqual(two['dot']['text_deltas'],2)
        self.assertNotIn('apple',self.turns[-1])
        self.assertIn('Continue only helper worker',self.turns[-1])
        b['messages'] += [dict(role='assistant',content='BC'),user('More?')]
        for i,headers in enumerate(({'X-Dot-User':'user2'},{'X-Dot-Binding':'other'},{'X-Dot-Client':'hermes-'+'c'*24})):
            self.source([f'other{i}|D'])
            self.assertFalse((await self.send(b,**headers))['dot']['resumed'])
        self.source(['manual|M'])
        manual = dict(b,model='gpt-6.2-astra',reasoning_effort='medium')
        self.assertFalse((await self.send(manual))['dot']['resumed'])
        self.assertIn('apple',self.turns[-1])
        await self.send(body('More?'),409,**{'X-Dot-Resume':two['id']})

    async def test_changed_effort_and_recycled_id(self):
        b = body('Explain queues')
        self.source(['worker|A'])
        r = await self.send(b)
        b['messages'] += [r['choices'][0]['message'],user('Prove it')]
        self.source(['worker|PRIVATE'])
        with self.assertLogs(level='WARNING'):
            await self.send(dict(b,stream=True),409)
        self.assertIn('reasoning_effort=ultra.',self.turns[-1])
        self.assertIn('fresh built-in helper',self.turns[-1])

    async def test_auto_tools_signed_and_isolated_from_title_or_manual(self):
        b = body('hi',tools=[TOOL])
        self.source(['tool|{"calls":[{"name":"item","arguments":{}}]}'])
        first = await self.send(b)
        self.assertEqual(first['dot']['requested_effort'],'high')
        assistant = first['choices'][0]['message']
        call = assistant['tool_calls'][0]['id']
        self.source(['title|Greeting'])
        title = await self.send(body('hi'),**{'X-Dot-Task':'title_generation'})
        self.assertEqual(title['dot']['route'],'dot-helper')
        b['messages'] += [assistant,dict(role='tool',tool_call_id=call,content='Prove this')]
        await self.send(dict(b,model='astra-6.2-high'),409)
        await self.send(b,409,**{'X-Dot-Binding':'other'})
        self.source(['tool|{"content":"ok"}'])
        more = await self.send(b)
        self.assertTrue(more['dot']['resumed'])
        self.assertIn(call,self.turns[-1])
        self.assertEqual(len(self.turns),3)

    async def test_matched_reference_and_stateless_auto(self):
        self.source(['worker|ok'])
        first = await self.send(body('Explain apples'))
        h = {'X-Dot-Resume':first['id']}
        await self.send(body('Debug it'),409,**h)
        self.source(['worker|B'])
        self.assertTrue((await self.send(body('And pears?'),**h))['dot']['resumed'])
        self.source(['separate|C'])
        h = {'X-Dot-Binding':'dot-auto','Idempotency-Key':'stateless'}
        self.assertFalse((await self.send(body('And pears?'),**h))['dot']['resumed'])
        await self.send(body('And pears?'),409,**h)
        self.assertEqual(len(self.turns),3)

    async def test_manual_rejects_direct_source_before_first_write(self):
        self.source(['DIRECT:fake|PRIVATE'])
        with self.assertLogs(level='WARNING'):
            await self.send(body('hello',model='astra-6.2-ultra',stream=True),409)
        self.assertEqual(len(self.turns),1)

    async def test_helper_route_rejects_unlabelled_direct_marker(self):
        self.source(['direct|PRIVATE'])
        with self.assertLogs(level='WARNING'):
            await self.send(body('What is a queue?',stream=True),409)
        self.assertEqual(len(self.turns),1)

    async def test_no_fallback_and_exact_claim(self):
        for i,b in enumerate((body('hi'),body('Debug the code'),body('hi',model='astra-6.2-max'))):
            self.source(['ERROR|unavailable'])
            h = {'Idempotency-Key':str(i)}
            await self.send(b,422,**h)
            await self.send(b,409,**h)
        self.assertEqual(len(self.turns),3)

    async def test_images_fail_closed_and_verified_only(self):
        p = photo(12)
        b = body([text('hi'),p],stream=True)
        for content in (b['messages'][0]['content'],[images()],[dict(type='image_url',image_url={'url':'https://invalid'})]):
            await self.send(body(content),422)
        self.assertFalse(self.turns)
        await self.enable()
        self.source(['new|A','new|AB'])
        h = {'Idempotency-Key':'verified'}
        r = await self.send(b,**h)
        self.assertEqual(r['dot']['confirmed_effort'],'ultra')
        self.assertEqual(r['dot']['text_deltas'],1)
        self.assertNotIn('base64',self.turns[0])
        self.assertNotIn('description, not by opening',self.turns[0])
        await self.send(b,409,**h)
        self.assertEqual(len(self.turns),1)

    async def test_bad_image_proof_no_success_or_text(self):
        await self.enable()
        self.route.actual['effort'] = 'medium'
        self.source(['new|PRIVATE'])
        r = await self.send(body([images()],stream=True),409)
        self.assertEqual(r['error']['code'],'media_unconfirmed')
        self.assertEqual(len(self.turns),1)

    async def test_auto_photo_reference_keeps_ultra_without_reupload(self):
        await self.enable()
        self.source(['new|image'])
        first=await self.send(body([photo(12)]))
        self.route.files.clear()
        self.source(['new|detail'])
        r=await self.send(body('More?'),**{'X-Dot-Resume':first['id']})
        self.assertTrue(r['dot']['resumed'])
        self.assertEqual(r['dot']['requested_effort'],'ultra')
        self.assertFalse(self.route.files)
        self.assertIn('Continue only helper new',self.turns[-1])
        self.assertNotIn('data:image',self.turns[-1])

    async def test_auto_image_history_not_replayed_or_reuploaded(self):
        await self.enable()
        self.source(['new|caption'])
        b = body([photo(12)])
        first = await self.send(b)
        self.route.files.clear()
        b['messages'] += [first['choices'][0]['message'],user('more?')]
        self.source(['new|detail'])
        h = {'Idempotency-Key':'more'}
        self.assertTrue((await self.send(b,**h))['dot']['resumed'])
        self.assertFalse(self.route.files)
        await self.send(b,409,**h)
        self.assertEqual(len(self.turns),2)

    async def test_auto_rejects_unverified_and_lossy_image_inputs(self):
        await self.enable()
        p = photo(12)
        for parts in ([p,text('between'),p],[p,images()],[dict(type='file',file=dict(filename='x.png',file_data=p['image_url']['url']))],
                      [dict(p,image_url=dict(p['image_url'],detail='low'))]):
            await self.send(body(parts),422)
        self.route.cap['input'] = 'file'
        await self.send(body([p]),422)
        self.d.bound_page = None
        data = (await self.send(path='/v1/models',**{'X-Dot-Include-Auto':'1'}))['data']
        self.assertFalse(data[-1]['dot']['image_transport'])
        await self.send(body([p]),422)
        self.assertFalse(self.turns)


class Waits(unittest.IsolatedAsyncioTestCase):
    async def test_failed_concurrent_guard_cannot_pin_or_click(self):
        d: Any = transport.Browser()
        d.url = 'fixture'
        d.page = page = Mock()
        edit,send = AsyncMock(),AsyncMock()
        page.locator.side_effect = [edit,send]
        page.evaluate = AsyncMock(side_effect=[False,True])
        d.has_attachments = AsyncMock(return_value=False)
        edit.element_handle.return_value.evaluate.return_value = True
        edit.count.return_value = send.count.return_value = 1
        d.guard = AsyncMock(side_effect=[None,None,transport.TransportError('wrong tab')])
        with self.assertRaisesRegex(transport.TransportError,'wrong tab'):
            await d._submit('payload',None,asyncio.Event(),'tag')
        send.element_handle.assert_not_called()
        self.assertFalse(perf.stats(d).pending)
        self.assertEqual(page.evaluate.await_count,2)

    async def test_read_only_send_checks_overlap_but_fence_stays_last(self):
        d: Any = transport.Browser()
        d.url = 'fixture'
        d.page = page = Mock()
        edit,send = AsyncMock(),AsyncMock()
        page.locator.side_effect = [edit,send]
        page.evaluate = AsyncMock(side_effect=[False,True,True])
        d.has_attachments = AsyncMock(return_value=False)
        edit.element_handle.return_value.evaluate.return_value = True
        send.element_handle.return_value.evaluate.return_value = True
        events = []
        async def guard():
            if page.evaluate.await_count==2:
                events.append('guard')
                await asyncio.sleep(0)
                events.append('checked')
        async def count():
            events.append('count')
            self.assertFalse(perf.stats(d).pending)
            return 1
        d.guard = guard
        edit.count.return_value = 1
        send.count.side_effect = count
        await d._submit('payload',None,asyncio.Event(),'tag')
        self.assertLess(events.index('count'),events.index('checked'))
        self.assertTrue(perf.stats(d).pending)
        self.assertEqual(page.evaluate.await_count,3)
