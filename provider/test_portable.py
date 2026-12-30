"""Offline clients at the authenticated handler boundary; no sockets or accounts."""
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import provider_api
import clients_profiles as profiles
import test_wire as wire


BASE = {'gpt-6.2-astra': ['high','xhigh','max','ultra']}
HERMES = '/hermes/v1/chat/completions'
CHAT = '/v1/chat/completions'


class Profiles(unittest.TestCase):
    def test_isolated_setup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,DOT_HOME=tmp,DOT_PORT='24093'), \
             patch.dict(sys.modules,server=wire.server,aiohttp=SimpleNamespace(web=None)), \
             patch.object(sys,'path',sys.path.copy()),patch('builtins.print'):
            sys.modules.pop('manage',None)
            import manage
            with patch.object(manage,'private_key'),patch.object(Path,'exists',return_value=True):
                manage.setup()
            doc = json.loads((Path(tmp)/'hermes/config.yaml').read_bytes())
            self.assertEqual(doc['model'],{'provider':'custom:dot-local','default':'astra-6.2-ultra'})
            h = {'X-Dot-Binding':'${DOT_CHAT_BINDING}'}
            self.assertEqual(doc['providers']['dot-thinking'],profiles.thinking(24093,h))
            self.assertEqual(doc['providers']['dot-local']['base_url'],'http://127.0.0.1:24093/v1')

    def test_two_catalogs_and_exact_rollback(self):
        path = Path('config.yaml')
        raw = b'{"model":"unchanged","providers":{"other":{}}}'
        for port in (20931, 31812):
            record = dict(client='hermes-'+'d'*24, port=port)
            result = profiles.edit(raw,path,record,provider_api.MODELS)
            doc = json.loads(result)
            self.assertEqual(doc['model'],'unchanged')
            legacy = doc['providers']['dot-local']
            self.assertEqual(list(legacy['models']),list(provider_api.MODELS))
            self.assertEqual(legacy['base_url'],f'http://127.0.0.1:{port}/v1')
            config = doc['providers']['dot-thinking']
            self.assertEqual(config['base_url'],f'http://127.0.0.1:{port}/hermes/v1')
            self.assertEqual(config['key_env'],'DOT_LOCAL_API_KEY')
            self.assertEqual(config['extra_headers'],legacy['extra_headers'])
            self.assertEqual(config['transport'],'chat_completions')
            self.assertEqual(list(config['models']),list(BASE))
            for model, levels in BASE.items():
                self.assertEqual(config['models'][model]['reasoning_efforts'], levels[:-1])
                self.assertIn(model.removeprefix('gpt-6.2-')+'-6.2-ultra',legacy['models'])
            self.assertNotIn('"reasoning_effort"',result.decode())
            self.assertNotIn('extra_body',result.decode())
            self.assertEqual(json.loads(profiles.edit(result,path,record,provider_api.MODELS,True)),json.loads(raw))
            config['name'] = 'edited'
            with self.assertRaises(ValueError):
                profiles.edit(json.dumps(doc).encode(),path,record,provider_api.MODELS,True)
            with self.assertRaises(ValueError):
                profiles.edit(b'{"providers":{"dot-thinking":{}}}',path,record,provider_api.MODELS)

    def test_old_record_does_not_own_user_thinking_entry(self):
        record = dict(client='hermes-'+'d'*24,port=25131,created=[],enabled=False)
        old = profiles.entries('hermes',record['client'],record['port'],provider_api.MODELS)
        raw = json.dumps({'providers':{'dot-local':old,'dot-thinking':{'name':'mine'}}}).encode()
        result = profiles.edit(raw,Path('config.yaml'),record,provider_api.MODELS,True)
        self.assertEqual(json.loads(result),{'providers':{'dot-thinking':{'name':'mine'}}})


class Headers(dict):
    def getall(self, field, default=()):
        return [self[field]] if field in self else default


class Client(unittest.IsolatedAsyncioTestCase):
    web: Mock
    sent: list[str]
    routes: dict
    asyncSetUp = wire.Wire.asyncSetUp

    async def test_authenticated_discovery(self):
        auth, = self.web.Application.call_args.kwargs['middlewares']
        routes = dict(c.args for c in self.web.get.call_args_list)
        for path,expected in [('/hermes/v1/models',BASE),('/v1/models',provider_api.MODELS)]:
            req = SimpleNamespace(headers=Headers(Host='localhost'),path=path,method='GET')
            self.assertEqual((await auth(req,routes[path])).status,401)
            req.headers['Authorization'] = 'Bearer '+'f'*48
            r = await auth(req,routes[path])
            self.assertEqual([x['id'] for x in r.data['data']],[*expected,'dot-auto'])
        self.assertFalse(self.sent)

    async def send(self, body, path=HERMES, **headers):
        h = Headers({'Authorization':'Bearer '+'f'*48,'Host':'127.0.0.1:24911',**headers})
        async def read(loads):
            return loads(body if isinstance(body,str) else json.dumps(body))
        request = SimpleNamespace(headers=h,method='POST',path=path,json=read,transport=Mock())
        request.transport.is_closing.return_value = False
        self.events = []
        writer = Mock(prepare=AsyncMock(),write=AsyncMock(side_effect=self.events.append),
                      write_eof=AsyncMock(side_effect=lambda:self.events.append(b'')))
        self.web.StreamResponse.return_value = writer
        auth, = self.web.Application.call_args.kwargs['middlewares']
        return await auth(request,self.routes[path])

    async def test_exact_matrix_no_inference_from_max(self):
        for model, levels in BASE.items():
            for level in levels:
                self.answers = [model+'-'+level+'|ok']
                body = dict(model=model,reasoning_effort=level,messages=[dict(role='user',content='q')])
                r = await self.send(body)
                self.assertEqual(r.data['dot']['requested_model'], model)
                self.assertEqual(r.data['dot']['requested_effort'],level)
                self.assertIsNone(r.data['dot']['confirmed_effort'])
                self.assertIn(f'model={model} reasoning_effort={level}.', self.sent[-1])
        for profile,(model,level) in provider_api.MODELS.items():
            self.answers = [profile+'|ok']
            body = dict(model=profile,messages=[dict(role='user',content='q')])
            r = await self.send(body,CHAT)
            self.assertEqual(r.data['dot']['requested_effort'],level)
            if level=='ultra':
                self.assertEqual((await self.send(dict(body,reasoning_effort='max'),CHAT)).status,400)
        self.assertEqual(len(self.sent),2*sum(map(len,BASE.values())))

    async def test_bad_effort_auth_and_shared_limit(self):
        self.answers = ['worker|ok']
        body = dict(model='gpt-6.2-astra',messages=[dict(role='user',content='q')])
        for h in [{'Authorization':'wrong'},{'Origin':'null'},{'Host':'elsewhere'}]:
            self.assertEqual((await self.send(body,**h)).status,401)
        for bad in [body,dict(body,reasoning_effort='auto'),dict(body,model='gpt-6.2-sol',reasoning_effort='xhigh'),
                    dict(body,reasoning_effort='low'),dict(body,reasoning_effort='medium'),
                    '{"reasoning_effort":"max","reasoning_effort":"ultra"}']:
            self.assertEqual(getattr(await self.send(bad),'status',200),400)
        self.assertFalse(self.sent)
        with patch.object(provider_api,'LIMIT',7):
            self.assertEqual((await self.send(dict(body,reasoning_effort='low'),CHAT)).data['dot']['requested_effort'],'low')
            r = await self.send(dict(body,reasoning_effort='high'))
            self.assertEqual(r.status,429)
            self.assertTrue(int(r.headers['Retry-After'])>0)
        self.assertEqual(len(self.sent),1)

    async def test_dispatch_error_private_never_resent(self):
        body = dict(model='gpt-6.2-astra',reasoning_effort='ultra',stream=True,messages=[dict(role='user',content='q')])
        for i,error in enumerate(['invalid escapes PRIVATE; no helper was launched','PRIVATE unavailable']):
            self.answers = ['ERROR|'+error]
            for status in (422,409):
                r = await self.send(body,**{'Idempotency-Key':str(i)})
                self.assertEqual(r.status,status)
                self.assertEqual(r.headers['x-should-retry'],'false')
                self.assertNotIn('PRIVATE',str(r.data))
                self.assertFalse(self.events)
        self.assertEqual(len(self.sent),2)

    async def test_owner_stream_check_with_real_writer_bytes(self):
        script = Path(__file__).resolve().parents[1]/'examples/clients/check_stream.py'
        check = runpy.run_path(str(script))['verify']
        self.answers = ['worker|REA','worker|READY']
        body = dict(model='gpt-6.2-astra',reasoning_effort='ultra',stream=True,
                    messages=[dict(role='user',content='Reply exactly READY')])
        await self.send(body)
        raw = b''.join(self.events)
        self.assertEqual(check(raw,body['model'],'ultra','READY'),2)
        for bad in [raw[:-1],raw.replace(b'ultra',b'max'),raw.replace(b'REA',b'XXX'),
                    raw.replace(b'"stop"',b'null'),raw+raw]:
            with self.assertRaises(ValueError):check(bad,body['model'],'ultra','READY')

    async def test_probe_uses_one_owned_connection_and_drains_chunked_body(self):
        script = Path(__file__).resolve().parents[1]/'examples/clients/check_stream.py'
        probe = runpy.run_path(str(script))['main']
        self.answers = ['worker|DOT072-sample']
        body = dict(model='astra-6.2-ultra',stream=True,messages=[dict(role='user',content='probe')])
        await self.send(body,CHAT)
        payload = b''.join(b'%x\r\n'%len(frame)+frame+b'\r\n' for frame in self.events)
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n'
                                                b'Transfer-Encoding: chunked\r\n\r\n'+payload)
        response = http.client.HTTPResponse(sock)
        response.begin()
        root = script.parents[2]
        with patch.object(sys,'path',[str(root),*sys.path]),patch('http.client.HTTPConnection') as conn, \
             patch('provider.setup.settings',return_value=(root,27331)), \
             patch('provider.setup.runtime.connect_owned') as owner, \
             patch('provider.setup.key',return_value='synthetic') as key, \
             patch('secrets.token_hex',return_value='sample'):
            conn.return_value.getresponse.return_value = response
            probe(['astra-6.2-ultra'])
            owner.assert_called_once_with(conn.return_value,root,27331)
            conn.return_value.request.assert_called_once()
            self.assertEqual(conn.return_value.request.call_args.args[:2],('POST',CHAT))
            self.assertTrue(response.isclosed())
            owner.side_effect = ConnectionError
            with self.assertRaises(ConnectionError):probe(['gpt-6.2-astra','ultra'])
            key.assert_called_once()
            conn.return_value.request.assert_called_once()

    async def test_structured_across_clients_and_fragmented_sse(self):
        answer = 'READY 🌊\n"stop"'
        lit = r'\<row\> "C:\notes\x" \\ \u0020 https://test.com/a?b=c  ' + '\r\n\tΩ'
        messages = [dict(role='system',content='Use only rows below.'),dict(role='developer',content='Keep order.'),
                    dict(role='user',content=lit*180),dict(role='assistant',content='{"units":"kg"}'),
                    dict(role='user',content='No rounding. '+lit)]
        for name in ('hermes','opencode','openclaw','continue','cline'):
            self.answers = [name+'|'+answer]
            body = dict(stream=True,model='astra-6.2-ultra',messages=messages)
            if name=='hermes':body.update(model='gpt-6.2-astra',reasoning_effort='ultra')
            await self.send(body,HERMES if name=='hermes' else CHAT,**{'X-Dot-Client':name+'-'+'e'*24})
            prompt = self.sent[-1]
            self.assertEqual(json.loads(prompt.split('literal |. ',1)[1])['messages'],messages)
            self.assertNotIn(r'\<',prompt)
            self.assertIn('all applicable constraints',prompt)
            self.assertNotIn('irrelevant boilerplate',prompt)
            self.assertLessEqual(len(prompt),45000)
            self.assertEqual(self.events[-1],b'')
            # Synthetic downstream consumer: arbitrary byte boundaries, even inside Unicode.
            pending = bytearray(); events = []
            for byte in b''.join(self.events):
                pending.append(byte)
                if pending.endswith(b'\n\n'):
                    self.assertTrue(pending.startswith(b'data: '))
                    events.append(pending[6:-2].decode())
                    pending.clear()
            self.assertFalse(pending)
            self.assertEqual(events.pop(),'[DONE]')
            choices = [json.loads(e)['choices'][0] for e in events]
            self.assertEqual([x['delta'] for x in choices],[{'role':'assistant'},{'content':answer},{}])
            self.assertEqual([x['finish_reason'] for x in choices],[None,None,'stop'])
        self.assertEqual(len(self.sent),5)

    async def test_oversize_never_drops_middle_or_edits_structured_user_text(self):
        self.answers = ['worker|ok']
        for role,content in [('assistant',''.join(f'{i}: {i} kg\n' for i in range(6000))),
                             ('user','{"literal":"'+'a'*50000+'"}')]:
            body = dict(model='astra-6.2-high',messages=[dict(role='user',content='retain rows'),
                        dict(role=role,content=content),dict(role='user',content='verify')])
            self.assertEqual(getattr(await self.send(body,CHAT),'status',200),413)
        self.assertFalse(self.sent)

    async def test_repeated_history_is_counted_not_excerpted(self):
        self.answers = ['worker|ok']
        rows = 'padding\n'*9000+'Budget ≤ 42\n'+ 'padding\n'*3000
        body: dict = dict(model='astra-6.2-high',messages=[dict(role='user',content='x'*170000),
                    dict(role='assistant',content=rows),dict(role='user',content='verify')])
        result = await self.send(body,CHAT)
        self.assertTrue(result.data['dot']['compressed'])
        prompt, = self.sent
        for token in ('170000','9000','3000','Budget ≤ 42'):
            self.assertIn(token,prompt)
        data = json.loads(prompt.split('literal |. ',1)[1])
        for msg,original in zip(data['messages'][:2],body['messages']):
            runs = json.loads(msg['content'].split('\n',1)[1])
            self.assertEqual(''.join(s*n for n,s in runs),original['content'])
