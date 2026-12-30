"""Exercise the real router/middlewares and ledger without binding a socket."""
import asyncio
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest
from unittest.mock import patch

from aiohttp.test_utils import make_mocked_request
import provider_api
import server
from transport import TransportError


URL = '/v1/chat/completions'
CLIENT = 'hermes-'+'a'*24
OTHER = 'opencode-'+'a'*24
TOOLS = [dict(type='function',function=dict(name='read',parameters={'type':'object'}))]


def user(text):
    return dict(role='user',content=text)


class Driver:
    def __init__(self):
        self.sent = []
        self.answers: list | None = None
        self.entered = asyncio.Event()
        self.wait = asyncio.Event()
        self.wait.set()
        self.submitted_at = None
        self.terminal = False

    async def turn(self, prompt, tag, cancel):
        self.sent.append(prompt)
        self.submitted_at = time.monotonic()
        self.terminal = False
        self.entered.set()
        await self.wait.wait()
        for item in self.answers if self.answers is not None else [tag+'|hello']:
            if isinstance(item, Exception):
                raise item
            yield item
        self.terminal = True


class Local(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.log = io.StringIO()
        redirect = contextlib.redirect_stdout(self.log)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__,None,None,None)
        self.driver = Driver()
        self.key = 'k'*64
        path = self.root/'key'
        path.write_text(self.key)
        path.chmod(0o600)
        self.app = server.app(self.root,self.key,self.driver)
        self.app.freeze()
        await self.app.startup()
        self.addAsyncCleanup(self.app.cleanup)
        self.h = {'X-Dot-Client':CLIENT, 'X-Dot-Binding':'dot-auto'}

    def request(self, method, path, headers=None, body=None):
        h = {'Host':'127.0.0.1:18861','Authorization':'Bearer '+self.key,**self.h,**(headers or {})}
        r: Any = make_mocked_request(method,path,headers=h,app=self.app)
        r.transport.is_closing.return_value = False
        if body is not None:
            r._read_bytes = json.dumps(body).encode()
        return r

    async def send(self, path, method='GET', headers=None) -> Any:
        return await self.app._handle(self.request(method,path,headers))

    async def chat(self, text: object='question', headers=None, **kw) -> Any:
        body = dict(model='astra-6.2-ultra',messages=[user(text)])
        body.update(kw)
        r = self.request('POST',URL,headers,body)
        result: Any = await self.app._handle(r)
        if kw.get('stream') and result.status==200:
            result.frames = [c.args[0] for c in r._payload_writer.write.call_args_list]
        return result

    async def test_parallel_chat_same_claim_separate_helpers(self):
        async def route(prompt, *args):
            self.driver.sent.append(prompt)
            await asyncio.sleep(.002)
            name = 'left' if 'left' in prompt else 'right'
            yield name+'|answer-'+name
        setattr(self.driver,'turn',route)
        async def conversation(name):
            h = {'X-Dot-Conversation':name, 'Idempotency-Key':'common'}
            first = await self.chat(name,h)
            obj = json.loads(first.body)
            self.assertEqual(obj['choices'][0]['message']['content'],'answer-'+name)
            h['Idempotency-Key']='more'
            r = await self.chat('more',{**h,'X-Dot-Resume':obj['id']})
            self.assertTrue(json.loads(r.body)['dot']['resumed'])
            self.assertEqual(json.loads(r.body)['choices'][0]['message']['content'],'answer-'+name)
            return obj
        left, right = await asyncio.gather(conversation('left'),conversation('right'))
        self.assertNotEqual(left['id'],right['id'])
        self.assertEqual(len(self.driver.sent),4)
        self.assertFalse(any('left' in q and 'right' in q for q in self.driver.sent))

    async def test_auto_is_stateless_even_with_replay_key(self):
        headers = {'Idempotency-Key':'claim'}
        first = json.loads((await self.chat(headers=headers)).body)
        self.assertEqual((await self.chat(headers=headers)).status,409)
        self.assertEqual((await self.chat(headers={'X-Dot-Resume':first['id']})).status,409)
        self.assertEqual((await self.chat(headers={**headers,'X-Dot-Client':OTHER})).status,200)
        self.assertEqual(len(self.driver.sent),2)
        with contextlib.closing(sqlite3.connect(self.root/'turns.db')) as db:
            self.assertEqual(db.execute('select * from context070').fetchall(),[])
            self.assertEqual(db.execute('select result from jobs').fetchall(),[(None,),(None,)])

    async def test_unresolved_conversation_templates_are_not_shared_chats(self):
        for value in ('${SESSION_ID}','{env:CHAT}','null','undefined','dot-auto',' '):
            self.assertEqual((await self.chat(headers={'X-Dot-Conversation':value})).status,400)
        self.assertFalse(self.driver.sent)

    async def test_legacy_replay_and_stateless_call(self):
        self.h = {}
        headers = {'Idempotency-Key':'legacy'}
        self.driver.answers = ['tool|{"calls":[{"name":"read","arguments":{}}]}']
        first = await self.chat(headers=headers,tools=TOOLS)
        self.assertEqual(first.body,(await self.chat(headers=headers,tools=TOOLS)).body)
        call = json.loads(first.body)['choices'][0]['message']
        self.driver.answers = ['fresh|{"content":"ok"}']
        msgs = [call,dict(role='tool',tool_call_id=call['tool_calls'][0]['id'],content='result')]
        self.assertEqual((await self.chat(messages=msgs,tools=TOOLS)).status,200)
        self.assertEqual(len(self.driver.sent),2)
        self.assertIn('fresh built-in helper',self.driver.sent[-1])

    async def test_tool_ownership_even_with_matching_conversation_ids(self):
        h = {'X-Dot-Conversation':'one'}
        self.driver.answers = ['agent|{"calls":[{"name":"read","arguments":{}}]}']
        first = await self.chat('start',h,tools=TOOLS)
        call = json.loads(first.body)['choices'][0]['message']
        msgs = [user('start'),call,dict(role='tool',tool_call_id=call['tool_calls'][0]['id'],content='PRIVATE')]
        self.driver.answers = ['agent|{"content":"ok"}']
        for wrong in ({'X-Dot-Conversation':'two'}, {**h,'X-Dot-Client':OTHER}, {}):
            self.assertEqual((await self.chat(headers=wrong,messages=msgs,tools=TOOLS)).status,409)
        self.assertEqual(len(self.driver.sent),1)
        self.assertEqual((await self.chat(headers=h,messages=msgs,tools=TOOLS)).status,200)
        self.assertIn('Continue only helper agent',self.driver.sent[-1])
        self.assertEqual((await self.chat(headers=h,messages=msgs,tools=TOOLS)).status,409)
        self.assertNotIn('PRIVATE',self.log.getvalue())

    async def test_sse_single_vs_observed_and_cached(self):
        h = {'X-Dot-Conversation':'one', 'Idempotency-Key':'cached'}
        for values,headers,mode,count in [(['h|a','h|ab'],h,'observed-prefixes',2),
                                          ([],h,'cached-final',1),(['b|final'],{},'single-text-delta',1)]:
            self.driver.answers = values
            r = await self.chat(headers=headers,stream=True)
            self.assertEqual(r.frames[-1],b'data: [DONE]\n\n')
            meta = json.loads(r.frames[-2][6:])['dot']
            self.assertEqual(meta['text_deltas'],count)
            self.assertEqual(meta['streaming'],mode)
        self.assertEqual(len(self.driver.sent),2)

    async def test_stalled_local_cancel_and_rotation_fence(self):
        self.driver.wait.clear()
        h = {'X-Dot-Conversation':'chat','Idempotency-Key':'delayed'}
        task = asyncio.create_task(self.chat(headers=h))
        await asyncio.wait_for(self.driver.entered.wait(),1)
        try:
            p = self.stage()
            self.assertEqual((await self.rotate(p)).status,409)
            path = '/v1/requests/delayed'
            for extra in ({'X-Dot-Conversation':'two'},{'X-Dot-Client':OTHER}):
                self.assertEqual((await self.send(path,'DELETE',{**h,**extra})).status,404)
            self.assertEqual((await self.send(path,'DELETE',h)).status,200)
            self.assertEqual((await asyncio.wait_for(task,1)).status,409)
            self.assertEqual((await self.rotate(p)).status,409)
            self.assertEqual((await self.chat(headers=h)).status,409)
            self.assertEqual(len(self.driver.sent),1)
        finally:
            self.driver.wait.set()
            await task

    async def test_source_interrupt_no_done_or_retry(self):
        self.driver.answers = ['one|PRIVATE',TransportError('PRIVATE')]
        with self.assertLogs(level='WARNING') as logs:
            response = await self.chat(stream=True)
        self.assertNotIn(b'[DONE]',b''.join(response.frames))
        self.assertEqual((await self.chat()).status,409)
        self.assertEqual(len(self.driver.sent),1)
        for needle in ('PRIVATE','Bearer',self.key,'Authorization'):
            self.assertNotIn(needle,self.log.getvalue()+str(logs.output))

    async def test_client_disconnected_after_submission(self):
        self.driver.wait.clear()
        h = {'Idempotency-Key':'gone','X-Dot-Conversation':'gone'}
        req = self.request('POST',URL,h,dict(model='astra-6.2-ultra',messages=[user('go')]))
        task = asyncio.create_task(self.app._handle(req))
        await asyncio.wait_for(self.driver.entered.wait(),1)
        req.transport.is_closing.return_value = True
        await asyncio.sleep(.05)
        self.assertFalse(task.done())
        self.driver.wait.set()
        result = await asyncio.wait_for(task,1)
        self.assertEqual(result.status,200)
        self.assertEqual(json.loads(result.body)['dot']['delivery'],'detached')
        state = await self.send('/v1/requests/gone', headers=h)
        self.assertEqual(json.loads(state.body)['stage'],'complete')
        replay = await self.chat('go',h|{'X-Dot-Replay-Only':'1'})
        self.assertEqual(replay.status,200)
        self.assertEqual(json.loads(replay.body)['dot']['delivery'],'detached')
        self.assertEqual(len(self.driver.sent),1)

    async def _disconnect_before_second_submit(self, stream):
        first_headers = {'Idempotency-Key':'first','X-Dot-Conversation':'same'}
        self.assertEqual((await self.chat('first',first_headers)).status,200)
        previous = self.driver.submitted_at
        original = self.driver.turn
        entered = asyncio.Event()
        async def wait_before_submit(prompt, tag, cancel):
            entered.set()
            await cancel.wait()
            if False:
                yield ''
        self.driver.turn = wait_before_submit
        headers = {'Idempotency-Key':'second','X-Dot-Conversation':'same'}
        body = dict(model='astra-6.2-ultra',messages=[user('second')],stream=stream)
        req = self.request('POST',URL,headers,body)
        task = asyncio.create_task(self.app._handle(req))
        try:
            await asyncio.wait_for(entered.wait(),1)
            req.transport.is_closing.return_value = True
            result = await asyncio.wait_for(task,1)
        finally:
            self.driver.turn = original
        self.assertEqual(result.status,503)
        self.assertEqual(self.driver.submitted_at,previous)
        self.assertNotIn('delivery',json.loads(result.body))
        self.assertNotIn('detached',result.body.decode())
        self.assertEqual(len(self.driver.sent),1)
        state = await self.send('/v1/requests/second',headers=headers)
        self.assertEqual(json.loads(state.body)['stage'],'cancelled')
        later = await self.chat('later',{'Idempotency-Key':'later','X-Dot-Conversation':'same'})
        self.assertEqual(later.status,200)
        self.assertEqual(len(self.driver.sent),2)

    async def test_stream_disconnect_before_second_send_is_not_detached(self):
        await self._disconnect_before_second_submit(True)

    async def test_nonstream_disconnect_before_second_send_is_not_detached(self):
        await self._disconnect_before_second_submit(False)

    def test_server_imports_without_repo_root_when_memory_is_off(self):
        code = ('import os,sys; sys.path.insert(0,os.getcwd()); import server; '
                "assert 'sandbox' not in sys.modules")
        done = subprocess.run([sys.executable,'-I','-c',code],cwd=Path(server.__file__).parent,
                              capture_output=True,text=True,timeout=20)
        self.assertEqual(done.returncode,0,done.stderr)

    async def test_limit_no_dispatch_and_management_available(self):
        with patch.object(provider_api,'LIMIT',2):
            self.assertEqual((await self.chat(headers={'Authorization':'invalid'})).status,401)
            for i in range(2):
                self.assertEqual((await self.chat(str(i))).status,200)
            r = await self.chat(headers={'X-Dot-Client':OTHER})
            self.assertEqual(r.status,429)
            self.assertTrue(1 <= int(r.headers['Retry-After']) <= 60)
            self.assertEqual(r.headers['x-should-retry'],'false')
            self.assertEqual((await self.send('/v1/models')).status,200)
            self.assertEqual(len(self.driver.sent),2)
        with patch.object(provider_api,'LIMIT',1),patch('provider_api.time.monotonic',side_effect=[2,2.1,62]):
            w = provider_api.Window()
            self.assertEqual([w.admit() for _ in range(3)],[0,60,0])

    def stage(self):
        p = self.root/provider_api.PENDING
        p.write_text('b'*64)
        p.chmod(0o600)
        return provider_api.proof('b'*64)

    async def rotate(self, proof):
        return await self.send('/v1/credentials/rotate','POST',{'X-Dot-Rotation':proof})

    async def test_key_activation_requires_local_file_and_revokes_old(self):
        self.assertEqual((await self.rotate('none')).status,409)
        p = self.stage()
        self.assertEqual((await self.rotate('mismatch')).status,409)
        self.assertEqual((await self.rotate(p)).status,204)
        self.assertEqual((await self.send('/v1/models')).status,401)
        self.key = provider_api.private_key(self.root/'key')
        self.assertEqual(self.key,'b'*64)
        self.assertEqual((await self.send('/v1/models')).status,200)
        self.assertNotIn(self.key,self.log.getvalue())
        self.assertFalse(self.driver.sent)

    async def test_receipt_requires_reply_not_just_prompt(self):
        setattr(self.driver,'observed_at','PRIVATE')
        setattr(self.driver,'submitted_at','PRIVATE')
        code = 'DOT071-'+'c'*24
        path = '/v1/client-check'
        h = {'X-Dot-Check':code}
        await self.chat(code)
        self.assertEqual((await self.send(path,'HEAD',h)).status,404)
        self.driver.answers = ['a|'+code]
        await self.chat('Reply exactly '+code,stream=True)
        self.assertEqual((await self.send(path,'HEAD',{**h,'X-Dot-Client':OTHER})).status,404)
        self.assertEqual((await self.send(path,'HEAD',h)).status,204)
        self.assertEqual((await self.send(path,'HEAD',h)).status,404)
        self.assertNotIn(code,self.log.getvalue())
        self.assertNotIn('PRIVATE',self.log.getvalue())

    async def test_redacted_health_bad_headers_and_reasoning(self):
        with patch.object(server.inputs,'plugin',return_value=lambda d:dict(ready=True,extra='PRIVATE',last_error='PRIVATE')):
            r = await self.send('/health')
            self.assertEqual(r.status,200)
            self.assertNotIn(b'PRIVATE',r.body)
        for h in ({'Origin':'null'},{'Host':'example.org'},{'X-Dot-Binding':'${DOT_CHAT_BINDING}'}):
            self.assertIn((await self.chat(headers=h)).status,(400,401))
        self.assertEqual((await self.chat(reasoning_effort='high')).status,400)
        self.assertFalse(self.driver.sent)
        obj = json.loads((await self.chat(reasoning_effort='ultra')).body)
        self.assertEqual(obj['dot']['requested_effort'],'ultra')
        self.assertIsNone(obj['dot']['confirmed_effort'])

    async def test_document_metadata_and_no_cache_between_clients(self):
        from test_core import file,txt
        content = [txt('summarize'),file('note.txt',b'PRIVATE')]
        def extract(name,data):
            return dict(text=data.decode(),warnings=[],images=[])
        with patch('documents.extract',extract):
            for client,hit in [(CLIENT,False),(CLIENT,True),(OTHER,False)]:
                h = {'X-Dot-Conversation':'same','X-Dot-Client':client}
                r = await self.chat(content,h)
                self.assertEqual(r.status,200)
                self.assertEqual(json.loads(r.body)['dot']['attachments'][0]['cached'],hit)
        self.assertNotIn('PRIVATE',self.log.getvalue())

    async def test_example_request_contracts_not_installed_clients(self):
        folder = Path(__file__).resolve().parents[1]/'examples/clients'
        workflow = json.loads((folder/'n8n.json').read_text())
        self.assertFalse(workflow['active'])
        node = workflow['nodes'][1]
        self.assertNotIn('credentials',node)
        self.assertFalse(node['retryOnFail'])
        params = node['parameters']
        base = 'http://127.0.0.1:18861/v1'
        self.assertEqual(params['url'],base+'/chat/completions')
        curl = (folder/'chat.sh').read_text()
        payload = json.loads(next(line.strip().split("'")[1] for line in curl.splitlines() if '"messages"' in line))
        self.assertEqual(payload,json.loads(params['jsonBody']))
        self.h = {}
        for name in ('aider.yml','open-webui.sh'):
            config = (folder/name).read_text()
            self.assertIn(base,config)
            if name=='aider.yml':
                self.assertIn('openai/'+payload['model'],config)
            self.assertEqual((await self.chat(**payload)).status,200)
