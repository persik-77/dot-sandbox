"""Synthetic Chat Completions through auth, SQLite and preparation, without a listener."""
import asyncio
import base64
import io
import json
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import make_mocked_request
from PIL import Image

import server
from test_docs070_pdf import pdf


CHAT = '/hermes/v1/chat/completions'
BASE = 'gpt-6.2-astra'


def user(content):
    return dict(role='user', content=content)


def text(value):
    return dict(type='text', text=value)


def uri(mime, data):
    return 'data:'+mime+';base64,'+base64.b64encode(data).decode('ascii')


def photo(side=160) -> dict:
    pixels = random.Random(73).randbytes(side*side*3)
    buf = io.BytesIO()
    Image.frombytes('RGB', (side, side), pixels).save(buf, 'PNG')
    return dict(type='image_url', image_url=dict(url=uri('image/png',buf.getvalue())))


async def inline(fn, *args, **kwargs):
    return fn(*args, **kwargs)


class Boundary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(asyncio, 'to_thread', inline))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.sent = []
        self.answer = 'ok'
        self.worker = 'worker'
        workers = {}
        self.driver = SimpleNamespace(supports_images=True)
        async def turn(prompt, tag, cancel, *, images=()):
            self.sent.append((prompt,images))
            # A fresh dispatch allocates an ID; an exact resume must keep it.
            if 'Launch exactly ONE fresh built-in helper' in prompt:
                workers[self.worker] = self.worker+'-'+tag
            yield workers[self.worker]+'|'+self.answer
        self.driver.turn = turn
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = server.app(root,'f'*48,self.driver)
        self.app.freeze()
        self.addAsyncCleanup(self.app.cleanup)

    async def request(self, body=None, path=CHAT, headers=None, oversize=False):
        h = {'Authorization':'Bearer '+'f'*48, 'Host':'localhost','Content-Type':'application/json', **(headers or {})}
        transport = Mock()
        transport.is_closing.return_value = False
        payload = Mock(readany=AsyncMock(side_effect=[json.dumps(body).encode(),b'']))
        req = make_mocked_request('POST' if body else 'GET',path,headers=h,app=self.app,transport=transport,
                                  payload=payload,client_max_size=1 if oversize else 32*1024**2)
        response = await self.app._handle(req)
        assert isinstance(response,server.web.Response) and isinstance(response.body,bytes)
        return response.status, json.loads(response.body)

    async def post(self, messages, **kw):
        return await self.request(dict(model=BASE,reasoning_effort='max',messages=messages,**kw))

    def payload(self):
        return json.loads(self.sent[-1][0].split('literal |. ',1)[1])

    async def test_short_chat_then_photo_and_exact_resume(self):
        h = {'X-Dot-Client':'hermes-'+'a'*24,'X-Dot-Binding':'dot-auto','X-Dot-Conversation':'demo'}
        body: dict = dict(model=BASE,reasoning_effort='high',messages=[user('hello')])
        status, first = await self.request(body,headers=h)
        self.assertEqual(status,200)
        self.assertEqual(self.payload()['messages'],body['messages'])
        p = photo()
        self.assertGreater(len(p['image_url']['url']),45000)
        body['messages'] += [first['choices'][0]['message'],user([text('what?'),p])]
        status, second = await self.request(body,headers=h)
        self.assertEqual(status,200)
        self.assertTrue(second['dot']['resumed'])
        self.assertEqual(second['dot']['visual_input'],'dot_description')
        prompt, images = self.sent[-1]
        self.assertEqual(len(images),1)
        self.assertLess(len(prompt),3000)
        body['messages'] += [second['choices'][0]['message'],user('again')]
        status, third = await self.request(body,headers=h)
        self.assertEqual(status,200)
        self.assertTrue(third['dot']['resumed'])
        self.assertFalse(self.sent[-1][1])
        for s in (prompt,str(second),self.out.getvalue(),self.err.getvalue()):
            self.assertFalse('base64,' in s or p['image_url']['url'][80:140] in s)

    async def test_mixed_caption_fits_once_not_double_escaped(self):
        caption = 'a"b\n'*6000
        status, result = await self.post([user([text(caption),photo()])])
        self.assertEqual(status,200)
        self.assertEqual(self.payload()['messages'][0]['content'][0],text(caption))
        self.assertEqual(result['dot']['browser_units'],len(self.sent[0][0]))

    async def test_same_wire_budget_for_different_image_sizes(self):
        costs = []
        for side in (12,256):
            status, result = await self.post([user([photo(side)])])
            self.assertEqual(status,200)
            costs.append(result['dot']['browser_units'])
        self.assertEqual(costs[0],costs[1])

    async def test_oversized_inline_image_text_is_not_silently_removed(self):
        literal = 'Example: data:image/png;base64,AAAA'
        self.assertEqual((await self.post([user(literal)]))[0],200)
        self.assertEqual(self.payload()['messages'],[user(literal)])
        url = photo()['image_url']['url']
        status, result = await self.post([user([text('literal '+url)])])
        self.assertEqual(status,413)
        self.assertEqual(result['error']['code'],'image_in_text')
        self.assertFalse(url[80:140] in str(result)+self.out.getvalue()+self.err.getvalue())
        self.assertEqual(len(self.sent),1)

    async def test_multiimage_pdf_and_tools(self):
        doc = dict(type='file',file=dict(filename='demo.pdf',file_data=uri('application/pdf',pdf(['BETA 73']))))
        call = dict(type='function',id='old',function=dict(name='read',arguments='{}'))
        messages = [dict(role='system',content='Keep every safety rule.'),dict(role='developer',content='Do not act.'),
                    user('first'),dict(role='assistant',content=None,tool_calls=[call]),
                    dict(role='tool',tool_call_id='old',content='signed result'),
                    user([photo(32),text('compare'),doc,photo()])]
        tool = dict(type='function',function=dict(name='read',parameters={'type':'object'}))
        self.answer = '{"calls":[{"name":"read","arguments":{}}]}'
        status, obj = await self.post(messages,tools=[tool])
        self.assertEqual(status,200)
        self.assertEqual(obj['choices'][0]['finish_reason'],'tool_calls')
        self.assertEqual([a.get('image') for a in obj['dot']['attachments']],[1,None,2])
        prompt, images = self.sent[-1]
        self.assertFalse('base64,' in prompt)
        self.assertIn('BETA 73',prompt)
        self.assertIn('page 1',prompt)
        self.assertEqual([Image.open(io.BytesIO(i['buffer'])).width for i in images],[32,160])
        self.assertEqual(self.payload()['messages'][:-1],messages[:-1])
        self.assertEqual(self.payload()['tools']['read'],tool['function'])

    async def test_mandatory_and_schema_fail_closed_before_send(self):
        for role in ('system','developer','user'):
            status, obj = await self.post([dict(role=role,content='exact data '*5000),user([text('ok'),photo()])],stream=True)
            self.assertEqual(status,413)
            self.assertEqual(obj['error']['code'],'browser_prompt_too_large')
            self.assertEqual(obj['error']['param'],'messages')
            self.assertEqual(obj['error']['details']['limit'],45000)
            self.assertNotIn('exact data',str(obj))
        tool = dict(type='function',function=dict(name='read',description='t'*45000))
        status, obj = await self.post([user('q')],tools=[tool])
        self.assertEqual(status,413)
        self.assertEqual(obj['error']['code'],'browser_schema_too_large')
        self.assertEqual(obj['error']['param'],'tools')
        fmt = dict(type='json_schema',json_schema=dict(name='x',schema={'type':'object','description':'x'*45000}))
        status, obj = await self.post([user('q')],response_format=fmt)
        self.assertEqual(status,413)
        self.assertEqual(obj['error']['param'],'response_format')
        self.assertFalse(self.sent)

    async def test_sampled_pdf_followup_with_and_without_photo(self):
        pages = pdf([f'Line {i}' for i in range(1,51)])
        doc = dict(type='file',file=dict(filename='long.pdf',file_data=uri('application/pdf',pages)))
        history = [user([text('page 1'),doc])]
        for page in (1,35,50):
            body = dict(model=BASE,reasoning_effort='high',messages=history)
            status, obj = await self.request(body,headers={'X-Dot-Binding':'pages'})
            self.assertEqual(status,200)
            self.assertTrue(obj['dot']['attachments'][-1]['sampled'])
            self.assertIn(f'Line {page}',self.sent[-1][0])
            self.assertEqual(len(self.sent[-1][1]),int(page==35))
            self.assertEqual(obj['dot']['resumed'],page!=1)
            history.append(obj['choices'][0]['message'])
            history.append(user([photo(),text('page 35')] if page==1 else 'page 50'))

    async def test_browser_counts_exact_utf16_wire_not_tokens(self):
        status, _ = await self.post([user('')])
        self.assertEqual(status,200)
        room = 45000-len(self.sent[-1][0])
        exact = '🌊'*(room//2)+'x'*(room%2)
        self.assertEqual((await self.post([user(exact)]))[0],200)
        self.assertEqual(len(self.sent[-1][0].encode('utf-16-le'))//2,45000)
        status, obj = await self.post([user(exact+'!')])
        self.assertEqual(status,413)
        self.assertEqual(obj['error']['details']['actual'],45001)
        self.assertEqual(len(self.sent),2)

    async def test_title_auto_only_with_explicit_signal(self):
        base = dict(model=BASE,messages=[user('title_generation')])
        for extra in ({},{'reasoning_effort':'Auto'},{'reasoning_effort':None}):
            body = {**base,**extra}
            self.assertEqual((await self.request(body))[0],400)
            status, obj = await self.request(dict(body,metadata={'task':'title_generation'}))
            self.assertEqual(status,200)
            self.assertEqual(obj['dot']['requested_effort'],'high')
            self.assertIn('reasoning_effort=high.',self.sent[-1][0])
        marked = dict(base,task='title_generation')
        for level in ('high','xhigh','max','ultra'):
            status, obj = await self.request(dict(marked,reasoning_effort=level))
            self.assertEqual(status,200)
            self.assertEqual(obj['dot']['requested_effort'],level)
        preset = dict(base,model='astra-6.2-ultra',reasoning_effort='auto')
        status, obj = await self.request(preset,'/v1/chat/completions',{'X-Dot-Task':'title_generation'})
        self.assertEqual(status,200)
        self.assertEqual(obj['dot']['requested_effort'],'ultra')
        for body in (dict(marked,reasoning_effort='bogus'),dict(marked,model='astra-6.2-ultra',reasoning_effort='max')):
            status, obj = await self.request(body)
            self.assertEqual(status,400)
            self.assertEqual(obj['error']['code'],'invalid_reasoning_effort')

    async def test_media_and_http_failures_are_distinct_and_private(self):
        bad = dict(type='image_url',image_url=dict(url='data:image/png;base64,PRIVATE!'))
        status, obj = await self.post([user([bad])])
        self.assertEqual(status,400)
        self.assertEqual(obj['error']['code'],'invalid_attachment')
        self.assertNotIn('PRIVATE',str(obj)+self.out.getvalue()+self.err.getvalue())
        status, obj = await self.post([user([photo(12)]*7)])
        self.assertEqual(status,413)
        self.assertEqual(obj['error']['code'],'attachment_limit')
        self.driver.supports_images = False
        status, obj = await self.post([user([photo()])])
        self.assertEqual(status,422)
        self.assertEqual(obj['error']['code'],'image_transport_unavailable')
        status, obj = await self.request(dict(model=BASE),oversize=True)
        self.assertEqual(status,413)
        self.assertEqual(obj['error']['code'],'request_body_too_large')
        self.assertFalse(self.sent)

    async def test_title_does_not_replace_main_history_or_override_nested_effort(self):
        h = {'X-Dot-Binding':'main'}
        main = dict(model=BASE,reasoning_effort='max',messages=[user('first')])
        status, first = await self.request(main,headers=h)
        self.assertEqual(status,200)
        self.worker = 'separate'
        title = dict(model=BASE,task='title_generation',reasoning={'effort':'xhigh'},messages=[user('title')])
        status, obj = await self.request(title,headers=h)
        self.assertEqual(status,200)
        self.assertEqual(obj['dot']['requested_effort'],'xhigh')
        self.assertEqual((await self.request(dict(title,reasoning_effort='max'),headers=h))[0],400)
        self.worker = 'worker'
        turn = dict(main,messages=[user('first'),first['choices'][0]['message'],user([photo()])])
        status, obj = await self.request(turn,headers=h)
        self.assertEqual(status,200)
        self.assertTrue(obj['dot']['resumed'])

    async def test_discovery_names_wire_units(self):
        for path in ('/hermes/v1/models','/v1/models'):
            status, obj = await self.request(path=path)
            self.assertEqual(status,200)
            for model in obj['data']:
                self.assertEqual(model['dot']['browser_limit_utf16'],45000)
                self.assertEqual(model['dot']['image_transport'],model['id']!='dot-auto')

    async def test_client_explains_browser_limit_without_changing_profile(self):
        import clients071
        record = dict(client='hermes-'+'a'*24,port=12345)
        with patch('builtins.input',return_value='нет'),patch.object(clients071,'status') as status:
            self.assertFalse(clients071.confirm(record,'synthetic'))
            status.assert_not_called()
        self.assertIn('45000',self.out.getvalue())
        self.assertIn('image_url',self.out.getvalue())
