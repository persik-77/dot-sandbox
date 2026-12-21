"""Synthetic IDE profile; real aiohttp handler and schema validation, no sockets."""
import json
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import patch

import api071
import clients071 as cli
import test_clients071 as profiles
import test_api071 as api
from provider061 import setup071


class Guide(TestCase):
    request = profiles.Profiles.request
    file = profiles.Profiles.file
    operator = profiles.Profiles.operator
    launch = profiles.Profiles.launch

    def setUp(self):
        profiles.Profiles.setUp(self)
        self.manifest = self.file('.vscode/extensions/saoudrizwan.claude-dev-3/package.json',b'{}')
        self.note = self.state/'cline.json'

    def connect(self, choice, sent):
        self.log.seek(0)
        self.log.truncate()
        def operator(prompt):
            if 'Cline' in prompt:
                return choice
            text = self.log.getvalue()
            code = api071.CHALLENGE.findall(text)[-1]
            client = next(api071.CLIENT.finditer(text))[0]
            self.driver.answers = [f'check{len(self.driver.sent)}|'+code]
            self.request(19901,self.key,'POST',api.URL,{'X-Dot-Client':client,'X-Dot-Binding':'dot-auto'},
                         dict(model=sent,messages=[api.user([dict(type='text',text='Reply exactly '+code)])]))
            return ''
        with patch('builtins.input',operator):
            result = self.launch('connect','--cline')
        self.assertNotIn(self.key,self.log.getvalue())
        return result

    def test_selected_model_repeat_failure_and_removal(self):
        model = 'astra-6.2-max'
        self.assertEqual(self.connect(model,model),0)
        raw = self.note.read_bytes()
        record = json.loads(raw)
        self.assertEqual(record,dict(client=record['client'],model=model,port=19901))
        self.assertRegex(record['client'],r'^cline-[0-9a-f]{24}$')
        self.assertEqual(self.note.stat().st_mode & 0o777,0o600)
        for value in [*api071.MODELS,'http://127.0.0.1:19901/v1','OpenAI Compatible','X-Dot-Binding: dot-auto']:
            self.assertIn(value,self.log.getvalue())
        self.assertEqual(self.connect('yes',model),0)
        self.assertIn(record['client'],self.log.getvalue())
        self.assertEqual(self.connect('astra-6.2-high',model),1)
        self.assertEqual(self.note.read_bytes(),raw)
        self.assertEqual(self.connect('astra-6.2-high','astra-6.2-high'),0)
        raw = self.note.read_bytes()
        self.assertEqual(json.loads(raw),dict(record,model='astra-6.2-high'))
        self.assertFalse((self.state/'profiles.json').exists())
        self.manifest.unlink()
        with patch.object(cli,'status',side_effect=AssertionError), patch('builtins.input',return_value='no'):
            self.assertEqual(self.launch('disconnect','--cline'),1)
            self.assertEqual(self.note.read_bytes(),raw)
        with patch('builtins.input',return_value='yes'):
            for _ in range(2):self.assertEqual(self.launch('disconnect','--cline'),0)
        self.assertFalse(self.note.exists())

    def test_no_consent_bad_model_unhealthy_and_foreign_state(self):
        with patch.object(cli,'status') as http:
            for choice in ('','no','sol-6.2-xhigh'):
                self.assertEqual(self.connect(choice,cli.MODEL),1)
            http.assert_not_called()
            http.return_value = 401
            self.assertEqual(self.connect('yes',cli.MODEL),1)
            http.assert_called_once_with(19901,self.key)
        self.assertFalse(self.note.exists())
        self.note.symlink_to(self.manifest)
        with patch('builtins.input',return_value='yes'):
            self.assertEqual(self.launch('disconnect','--cline'),1)
        self.assertTrue(self.note.is_symlink())
        self.assertEqual(self.manifest.read_bytes(),b'{}')
        self.assertFalse(self.driver.sent)

    def test_lifecycle_routes_explicit_disconnect(self):
        with patch.object(setup071,'interactive',return_value=True), patch.object(setup071,'clients',return_value=0) as run, \
             patch('os.getuid',return_value=1000),patch('os.geteuid',return_value=1000),patch.object(setup071,'key'):
            args = ['disconnect','--cline']
            self.assertEqual(setup071.run(args),0)
            run.assert_called_once_with(args)


class Stream(IsolatedAsyncioTestCase):
    asyncSetUp = api.Local.asyncSetUp
    request = api.Local.request
    send = api.Local.send
    chat = api.Local.chat

    def frames(self, response, finish):
        self.assertEqual(response.status,200)
        self.assertEqual(response.frames[-1],b'data: [DONE]\n\n')
        self.assertTrue(response._eof_sent)
        choices = [json.loads(frame[6:])['choices'][0] for frame in response.frames[:-1]]
        self.assertEqual(choices[0]['delta'],dict(role='assistant'))
        self.assertEqual(choices[-1],dict(index=0,delta={},finish_reason=finish))
        self.assertTrue(all(c['finish_reason'] is None for c in choices[:-1]))
        return [c['delta'] for c in choices[1:-1]]

    async def test_preset_receipt_not_interchangeable(self):
        self.h['X-Dot-Client'] = 'cline-'+'e'*24
        code = 'DOT071-'+'b'*24
        self.driver.answers = [f'check{len(self.driver.sent)}|'+code]
        model = 'astra-6.2-high'
        response = await self.chat('Reply exactly '+code,stream=True,model=model)
        self.assertEqual(self.frames(response,'stop'),[{'content':code}])
        for selected,expected in [(None,404),('astra-6.2-max',404),(model,204),(model,404)]:
            headers = {'X-Dot-Check':code}
            if selected:headers['X-Dot-Check-Model'] = selected
            self.assertEqual((await self.send('/v1/client-check','HEAD',headers)).status,expected)

    async def test_bound_native_function_loop_and_unbound_rejection(self):
        schema = {'type':'object','properties':{'path':{'type':'string'}},'required':['path'],'additionalProperties':False}
        options = dict(stream=True,stream_options={'include_usage':True},model='astra-6.2-xhigh',
                       tools=[dict(type='function',function=dict(name='read_file',parameters=schema))],
                       tool_choice='auto',parallel_tool_calls=False)
        for name in ('cline','opencode'):
            self.h['X-Dot-Client'] = name+'-'+'e'*24
            self.h['X-Dot-Conversation'] = 'one-task'
            self.driver.answers = [name+'|{"calls":[',name+'|{"calls":[{"name":"read_file","arguments":{"path":"demo.txt"}}]}']
            history = [api.user('read demo')]
            response = await self.chat(messages=history,**options)
            delta, = self.frames(response,'tool_calls')
            call, = delta['tool_calls']
            self.assertEqual(call.pop('index'),0)
            self.assertEqual(call['type'],'function')
            self.assertTrue(call['id'].startswith('call_d7_'))
            self.assertEqual(call['function'],dict(name='read_file',arguments='{"path":"demo.txt"}'))
            history.extend([dict(role='assistant',tool_calls=[call]),dict(role='tool',tool_call_id=call['id'],content='DONE 🌊')])
            del self.h['X-Dot-Conversation']
            self.assertEqual((await self.chat(messages=history,**options)).status,409)
            self.h['X-Dot-Conversation'] = 'one-task'
            self.driver.answers = [name+'|{"content":"DONE',name+'|{"content":"DONE 🌊"}']
            result = await self.chat(messages=history,**options)
            self.assertEqual(''.join(d['content'] for d in self.frames(result,'stop')),'DONE 🌊')
        self.assertEqual(len(self.driver.sent),4)
