"""Local chat-completions contracts only. No live Dot, browser or client."""
import asyncio
import contextlib
import base64
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import types
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer
import server


def user(content):
    return dict(role='user', content=content)


def txt(s):
    return dict(type='text', text=s)


def data_uri(data, mime='application/octet-stream'):
    return f'data:{mime};base64,' + base64.b64encode(data).decode()


def file(name, data=b'example'):
    return dict(type='file', file=dict(filename=name, file_data=data_uri(data)))


def image(url=None):
    return dict(type='image_url', image_url=dict(url=url or data_uri(b'fixture', 'image/png')))


class Driver:
    def __init__(self):
        self.sent = []
        self.answer = 'ok'
        self.helper = 'h1'
        self.submitted_at = None
        self.terminal = False

    async def turn(self, prompt, tag, cancel, *, images=None):
        self.sent.append((prompt, images))
        self.submitted_at = time.monotonic()
        self.terminal = False
        if len(self.sent)>1 and self.helper!='ERROR' and 'Launch exactly ONE fresh built-in helper' in prompt:
            self.helper = 'h'+str(len(self.sent))
        yield self.helper+'|'+self.answer
        self.terminal = True


class Local(AioHTTPTestCase):
    key = 'x'*48

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.driver = Driver()
        self.h = {'Authorization': 'Bearer '+self.key, 'X-Dot-Binding': 'chat'}
        self.reads, self.prepared = [], []
        self.mods = patch.dict(sys.modules, {
            'documents070': types.SimpleNamespace(extract=self.extract),
            'vision070': types.SimpleNamespace(prepare_image=self.vision),
            'performance070': None,
        })
        self.mods.start()
        self.addCleanup(self.mods.stop)
        return server.app(self.tmp.name, self.key, self.driver)

    def extract(self, name, data):
        self.assertNotEqual(threading.current_thread(), threading.main_thread())
        self.reads.append((name, data))
        if data == b'invalid':
            raise ValueError('private exception')
        return dict(text='page 1: '+data.decode(), warnings=['missing page'] if name.endswith('.pdf') else [],
                    images=[b'scan'] if name.endswith('.pdf') else [])

    def vision(self, url):
        self.assertNotEqual(threading.current_thread(), threading.main_thread())
        self.prepared.append(url)
        return dict(name='fixture.png', mimeType='image/png', buffer=b'png')

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmp.cleanup()

    async def post(self, content: object='q', *, headers=None, client=None, **extra):
        body = dict(model='astra-6.2-high', messages=[user(content)])
        body.update(extra)
        return await (client or self.client).post('/v1/chat/completions', json=body, headers={**self.h, **(headers or {})})

    async def ok(self, *args, **kwargs):
        r = await self.post(*args, **kwargs)
        self.assertEqual(r.status, 200, await r.text())
        return await r.json()


class Attachments(Local):
    async def test_mixed_and_scan(self):
        url = 'https://example.org/a?private=1'
        obj = await self.ok([txt('compare'), file('a/source.py'), file('b/source.py'), file('sheet.csv'),
                             file('scan.pdf'), image(url), image()])
        q, images = self.driver.sent[0]
        self.assertEqual(len(images), 3)
        self.assertEqual(self.prepared, [data_uri(b'scan', 'image/png'), url, data_uri(b'fixture', 'image/png')])
        self.assertIn('a/source.py', q)
        self.assertIn('b/source.py', q)
        self.assertIn('page 1: example', q)
        self.assertNotIn(url, q+str(obj))
        self.assertNotIn('base64,', q)
        self.assertEqual(len(obj['dot']['attachments']), 6)
        self.assertIn('partial', str(obj['dot']))

    async def test_missing_modules_and_rejections(self):
        for part in (file('../a'), file('/a'), file('bad', b'invalid'), image('file:///not-allowed'),
                     image('http://127.0.0.1/'), dict(type='audio'),
                     dict(type='file', file=dict(filename='f', file_data='data:text/plain;base64,&&&'))):
            r = await self.post([part])
            self.assertTrue(400 <= r.status < 500)
            self.assertNotIn('private exception', await r.text())
        with patch.dict(sys.modules, {'documents070': None, 'vision070': None}):
            for part in (file('a'), image()):
                self.assertEqual((await self.post([part])).status, 503)
            self.assertFalse(self.driver.sent)
            await self.ok([txt('hello')])

    async def test_no_transport_no_prepare(self):
        async def plain(prompt, tag, cancel):
            self.fail('unexpected dispatch')
            yield ''
        setattr(self.driver, 'turn', plain)
        for part in (image(), file('scan.pdf')):
            self.assertEqual((await self.post([part])).status, 422)
        self.assertFalse(self.prepared)

    async def test_limits_and_wrong_role(self):
        self.assertEqual((await self.post([image()]*20)).status, 413)
        self.assertEqual((await self.post(messages=[dict(role='system', content=[file('x')]), user('q')])).status, 400)
        self.assertFalse(self.driver.sent)

    async def test_reject_bad_envelope_before_processing(self):
        for kwargs in (dict(content=[image('data:image/webp;base64,?')]), dict(attachments=[file('x')]),
                       dict(messages=[dict(user('read'),files=['x'])]), dict(content=[image('https://[::1]/')])):
            self.assertEqual((await self.post(**kwargs)).status,400)
        self.assertFalse(self.prepared)
        self.assertFalse(self.driver.sent)

    async def test_total_image_bytes_before_prepare(self):
        with patch.object(server.inputs,'MAX_BYTES',10):
            self.assertEqual((await self.post([image(),image()])).status,413)
        self.assertFalse(self.prepared)
        self.assertFalse(self.driver.sent)


class Reasoning(Local):
    async def test_switch_and_legacy(self):
        msgs = [user('original')]
        for effort in ('Low', 'Medium', 'High', 'XHigh', 'Max', 'Ultra'):
            obj = await self.ok(model='gpt-6.2-astra', reasoning_effort=effort, messages=msgs)
            self.assertIn('reasoning_effort='+effort.lower()+'.', self.driver.sent[-1][0])
            self.assertIn('original', self.driver.sent[-1][0])
            self.assertEqual(obj['dot']['requested_effort'], effort.lower())
            self.assertIsNone(obj['dot']['confirmed_effort'])
            msgs.extend([obj['choices'][0]['message'], user('next')])
        for profile, (model, level) in server.MODELS.items():
            obj = await self.ok(model=profile, reasoning_effort=level)
            self.assertEqual(obj['dot']['requested_model'], model)
            self.assertEqual(obj['model'], profile)

    async def test_no_substitution(self):
        for model, effort in [('astra-6.2-ultra','high'), ('gpt-6.2-astra','auto'), ('gpt-6.2-astra',None),
                              ('gpt-6.2-sol','xhigh'), ('gpt-6.2-astra','unknown'), ('astra-6.2-high',True)]:
            self.assertEqual((await self.post(model=model, reasoning_effort=effort)).status, 400)
        self.assertEqual((await self.post(model='gpt-6.2-astra')).status, 400)
        self.assertFalse(self.driver.sent)

    async def test_idempotency_not_cross_effort(self):
        kw = dict(model='gpt-6.2-astra', headers={'Idempotency-Key':'r1'})
        await self.ok(**kw, reasoning_effort='low')
        self.assertEqual((await self.post(**kw, reasoning_effort='medium')).status, 409)
        self.assertEqual(len(self.driver.sent), 1)


class Compression(Local):
    async def test_decision_sources_tool_pairs(self):
        call = dict(type='function', id='history', function=dict(name='read', arguments='{}'))
        msgs = [dict(role='system', content='rules'), user('initial spec'),
                dict(role='assistant', content='background information\n'*3500+'Changed src/a.py:44\nTODO verify'),
                user('cancel option A, decision B'), dict(role='assistant', content=None, tool_calls=[call]),
                dict(role='tool', tool_call_id='history', content='receipt'), user('current request')]
        obj = await self.ok(messages=msgs)
        q = self.driver.sent[-1][0]
        self.assertLessEqual(len(q), 45000)
        self.assertTrue(obj['dot']['compressed'])
        for item in ('rules', 'initial spec', 'cancel option A, decision B', 'src/a.py:44', 'TODO verify',
                     'current request', 'receipt', 'tool_calls', 'history', 'compressed', 'source'):
            self.assertIn(item, q)
        self.assertNotIn('Older turns omitted', q)

    async def test_mandatory_too_large(self):
        for msg in (user('requirements '*5000), dict(role='system',content='rules '*9000)):
            r = await self.post(messages=[msg,user('now')])
            self.assertEqual(r.status, 413)
            self.assertIn('capacity', await r.text())
        self.assertFalse(self.driver.sent)


class Recovery(Local):
    async def restart(self, key=None):
        await self.client.close()
        self.client = TestClient(TestServer(server.app(self.tmp.name, key or self.key, self.driver)))
        await self.client.start_server()

    async def test_saved_before_finish_and_restart(self):
        self.driver.answer = '{"ok":true}'
        kw = dict(stream=True, response_format={'type':'json_object'}, headers={'Idempotency-Key':'safe'})
        with patch.object(server.Stream, 'finish', side_effect=ConnectionError):
            self.assertNotEqual((await self.post(**kw)).status, 200)
        await self.restart()
        self.assertIn('[DONE]', await (await self.post(**kw)).text())
        self.assertEqual(len(self.driver.sent), 1)

    async def test_restore_chat_after_restart_and_deny_foreign_reference(self):
        first = await self.ok([txt('secret-question'), image()])
        await self.restart()
        h = {'X-Dot-Resume':first['id']}
        for extra in ({'headers':{**h, 'X-Dot-Binding':'other'}}, {'headers':h, 'user':'other'},
                      {'headers':h,'model':'astra-6.2-max'}):
            self.assertEqual((await self.post('new', **extra)).status, 409)
        obj = await self.ok('new', headers=h)
        self.assertTrue(obj['dot']['resumed'])
        self.assertIn('Continue only helper h1', self.driver.sent[-1][0])
        self.assertIsNone(self.driver.sent[-1][1])
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual((await self.post('stale', headers=h)).status, 409)

    async def test_owner_rotation_cannot_read_cache(self):
        kw = dict(headers={'Idempotency-Key':'same'})
        first = await self.ok(**kw)
        key = 'z'*48
        await self.restart(key)
        self.h['Authorization'] = 'Bearer '+key
        self.driver.answer = 'different'
        self.assertEqual((await self.post(headers={'X-Dot-Resume':first['id']})).status, 409)
        self.assertIn('different', str(await self.ok(**kw)))

    async def test_unknown_restart_status_and_reconcile(self):
        from transport import TransportError
        kw = dict(headers={'Idempotency-Key':'lost'})
        orig = self.driver.turn
        async def unknown(*args):
            self.driver.sent.append(('submit', None))
            raise TransportError('after click')
            yield ''
        setattr(self.driver, 'turn', unknown)
        self.assertEqual((await self.post(**kw)).status, 409)
        setattr(self.driver, 'turn', orig)
        await self.restart()
        path = '/v1/requests/lost'
        self.assertEqual((await self.client.get(path, headers={**self.h, 'X-Dot-Binding':'foreign'})).status, 404)
        self.assertEqual((await (await self.client.get(path, headers=self.h)).json())['stage'], 'unknown')
        self.assertEqual((await self.post(**kw)).status, 409)
        self.assertEqual((await self.post()).status, 409)
        self.assertEqual(len(self.driver.sent), 1)
        r = await self.client.delete(path, headers={**self.h, 'X-Dot-Reconcile':'inspected'})
        self.assertEqual(r.status, 200)
        self.assertEqual((await self.post(**kw)).status, 409)
        await self.ok('different')

    async def test_cancelled_after_sending_is_not_reenqueued(self):
        from core070_inputs import InputError
        from core070_state import Ledger

        with tempfile.TemporaryDirectory() as root:
            ledger = Ledger(root)
            k, scope, claim = 'sent-then-cancelled', 'scope', 'same-body'
            ledger.enqueue(k, scope, claim, 'first-tag')
            ledger.stage(k, 'sending')
            ledger.stage(k, 'cancelled')
            with self.assertRaises(InputError) as caught:
                ledger.prior(k, claim, 'legacy')
            self.assertEqual(caught.exception.code, 'replay_unavailable')
            self.assertEqual(ledger.status(k, scope), dict(id='chatcmpl-' + k, stage='cancelled', attempts=1))
            ledger.db.close()

    async def test_only_confirmed_unsent_retry(self):
        from transport import TransportError
        class BeforeClick(TransportError):
            definitely_unsent = True
        attempts = []
        async def recover(prompt, tag, cancel):
            attempts.append(tag)
            if len(attempts)==1:
                raise BeforeClick()
            yield 'h|ok'
        setattr(self.driver, 'turn', recover)
        await self.ok()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])

    async def test_queued_cancel_is_bound(self):
        hold, entered = asyncio.Event(), asyncio.Event()
        async def slow(*args):
            entered.set()
            await hold.wait()
            yield 'h|ok'
        setattr(self.driver, 'turn', slow)
        first = asyncio.create_task(self.post('first'))
        await asyncio.wait_for(entered.wait(), 2)
        queued = asyncio.create_task(self.post('wait', headers={'Idempotency-Key':'second'}))
        path = '/v1/requests/second'
        try:
            for _ in range(50):
                await asyncio.sleep(.01)
                r = await self.client.get(path, headers=self.h)
                if r.status == 200:
                    break
            self.assertEqual((await r.json())['stage'], 'queued')
            self.assertEqual((await self.client.delete(path, headers={**self.h,'X-Dot-Binding':'other'})).status, 404)
            self.assertEqual((await self.client.delete(path, headers=self.h)).status, 200)
            self.assertEqual((await asyncio.wait_for(queued, 1)).status, 503)
        finally:
            hold.set()
            await asyncio.gather(first,queued)

    async def test_revocation_and_no_store(self):
        kw = dict(headers={'Idempotency-Key':'cached'})
        first = await self.ok([file('a.py')], **kw)
        await self.ok([file('a.py')])
        self.assertEqual(len(self.reads), 1)
        self.assertEqual((await self.client.delete('/v1/context', headers=self.h)).status, 200)
        self.assertEqual((await self.post([file('a.py')], **kw)).status, 409)
        self.assertEqual((await self.post(headers={'X-Dot-Resume':first['id']})).status, 409)
        await self.ok([file('a.py')])
        self.assertEqual(len(self.reads), 2)
        anon = await self.ok([file('a.py')], headers={'X-Dot-Store':'none'})
        self.assertEqual(len(self.reads), 3)
        self.assertEqual((await self.post(headers={'X-Dot-Resume':anon['id']})).status, 409)

    async def test_crash_claims_before_and_during_send(self):
        # Seed the durable boundary, not a second live provider.
        from core070_state import Ledger, scoped
        await self.client.close()
        ledger = Ledger(self.tmp.name)
        scope = scoped(self.key,'scope','chat',None)
        body = dict(model='astra-6.2-high',messages=[user('queued')])
        d = server.digest([body,None,True])
        ledger.enqueue(scoped(self.key,scope,'old'),scope,d,'tag')
        k = scoped(self.key,scope,'during')
        ledger.enqueue(k,scope,d,'tag2')
        ledger.stage(k,'sending')
        ledger.db.close()
        await self.restart()
        pending = await (await self.client.get('/v1/requests',headers=self.h)).json()
        self.assertEqual([x['stage'] for x in pending['data']],['queued','unknown'])
        self.assertEqual((await self.post('queued',headers={'Idempotency-Key':'during'})).status,409)
        self.assertFalse(self.driver.sent)
        path = '/v1/requests/'+pending['data'][1]['id']
        self.assertEqual((await self.client.delete(path,headers={**self.h,'X-Dot-Reconcile':'inspected'})).status,200)
        await self.ok('queued',headers={'Idempotency-Key':'old'})
        self.assertEqual(len(self.driver.sent),1)

    async def test_browser_hang_stops_without_retry(self):
        calls = []
        async def stalled(*args):
            calls.append(1)
            self.driver.submitted_at = time.monotonic()
            self.driver.terminal = False
            await asyncio.Event().wait()
            yield ''
        setattr(self.driver,'turn',stalled)
        with patch.object(server,'TURN_TIMEOUT',.05):
            r = await asyncio.wait_for(self.post(),2)
        self.assertEqual(r.status,409)
        self.assertEqual(calls,[1])

    async def test_restart_long_history_and_sample_recovery(self):
        data = b'noise '*15000+b'Page 204: zzzz'
        original = [user([file('report.txt',data),txt('spec')]),
                    dict(role='assistant',content='filler\n'*9000+'Decision: v2'),user('cancel v1')]
        first = await self.ok(messages=original)
        self.assertTrue(first['dot']['compressed'])
        await self.restart()
        self.assertEqual((await self.post('zzzz',headers={'X-Dot-Resume':first['id']})).status,409)
        self.assertEqual(len(self.driver.sent),1)
        follow = [*original, first['choices'][0]['message'], user('zzzz')]
        obj = await self.ok(messages=follow)
        self.assertTrue(obj['dot']['resumed'])
        self.assertIn('Page 204: zzzz', self.driver.sent[-1][0])
        self.assertEqual(len(self.reads),2)

    async def test_preparation_cancel_stops_next_attachment(self):
        entered, release = threading.Event(),threading.Event()
        def held(name,data):
            entered.set(); release.wait(3)
            return self.extract(name,data)
        with patch.dict(sys.modules,{'documents070':types.SimpleNamespace(extract=held)}):
            task = asyncio.create_task(self.post([file('one'),file('two')],headers={'Idempotency-Key':'p'}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait,2))
                self.assertEqual((await self.client.delete('/v1/requests/p',headers=self.h)).status,200)
            finally:
                release.set()
            self.assertEqual((await task).status,503)
        self.assertLessEqual(len(self.reads),1)
        self.assertFalse(self.driver.sent)

    async def test_private_input_not_in_db_or_timing(self):
        url='https://example.org/fixture?private=do-not-log'
        with patch('builtins.print') as output:
            await self.ok([file('f.py', b'private-content'),image(url)])
        with contextlib.closing(sqlite3.connect(Path(self.tmp.name)/'turns.db')) as db:
            recorded=' '.join(db.iterdump())+str(output.call_args_list)
        for value in (url,'private-content',data_uri(b'private-content')):
            self.assertNotIn(value,recorded)
