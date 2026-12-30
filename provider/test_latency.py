import asyncio
import subprocess
import os
import tempfile
import unittest
from aiohttp.test_utils import AioHTTPTestCase
from unittest.mock import Mock, patch

from transport import Desktop, TransportError
import auto_route
import server


def first(text):
    return dict(model='dot-auto', stream=True, tools=[], stream_options={'include_usage':True},
                messages=[dict(role='system',content='You are Hermes Agent, an intelligent AI assistant. PRIVATE'),
                          dict(role='user',content=text)])


class CurrentHermes(unittest.TestCase):
    def test_large_combined_envelope(self):
        import json
        schema = {'type':'object','properties':{'description':{'type':'string'}},'required':['description']}
        tools = {f'tool{i}':dict(name=f'tool{i}',parameters=schema,description='x'*1200) for i in range(18)}
        messages = [dict(role='system',content='a'*23500),dict(role='user',content='read')]
        report = {}
        raw = server.browser_prompt('',dict(messages=messages,tools=tools),report)
        self.assertLessEqual(server.browser_units(raw),45000)
        self.assertEqual(json.loads(raw)['messages'],messages)
        self.assertEqual(set(json.loads(raw)['tools']),set(tools))
        for name, spec in json.loads(raw)['tools'].items():
            self.assertEqual(spec['parameters'],schema)
            self.assertEqual(tools[name]['description'],'x'*1200)
        self.assertTrue(report['tool_descriptions_omitted'])

    def test_default_soul(self):
        b = first('Ку')
        b['messages'][0]['content'] = 'You are Hermes Agent, built by Nous Research. Be direct: match the length of your reply to the weight of the ask — a one-line question gets a one-line answer.'
        self.assertEqual(auto_route.quick(b)['messages'], [b['messages'][1]])
        for extra in (dict(tools=[{'type':'function'}]), dict(model='gpt-6.2-astra')):
            request = b | extra
            self.assertIs(auto_route.quick(request), request)
        b['messages'][1]['content'] = 'Ку, расскажи про проект'
        self.assertIs(auto_route.quick(b), b)
        b['messages'][1]['content'] = 'Ку'
        b['messages'][0]['content'] = 'You are Hermes Agent, built by Nous Research. Custom instructions.'
        self.assertIs(auto_route.quick(b), b)


class Route(AioHTTPTestCase):
    async def get_application(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seen=self.seen=[]
        class Driver:
            terminal=True
            async def turn(self,prompt,tag,cancel):
                seen.append(prompt)
                if 'DIRECT:' in prompt:yield 'DIRECT:'+tag+'|[Dot direct] Привет!'
                else:yield 'worker'+tag+'|ok'
        self.headers={'Authorization':'Bearer '+'b'*48}
        return server.app(tmp.name,'b'*48,Driver())

    async def post(self,b,**headers):
        return await self.client.post('/hermes/v1/chat/completions',json=b,headers={**self.headers,**headers})

    async def test_skip_title_before_queue(self):
        b=first('hello')
        b.update(stream=False,reasoning_effort='none',response_format=dict(type='json_schema',
            json_schema={'name':'session_title','strict':True,'schema':{'type':'object',
            'properties':{'title':{'type':'string'}},'required':['title'],'additionalProperties':False}}))
        b['messages'][0]['content']="You name chat sessions. Given the user's opening message, write a title ..."
        with patch.dict(os.environ,DOT_HERMES_FAST='1'):
            r=await self.post(b)
            self.assertEqual(r.status,422)
            self.assertEqual(r.headers['x-should-retry'],'false')
            self.assertFalse(self.seen)

    async def test_bound_session_keeps_context(self):
        with patch.dict(os.environ,DOT_HERMES_FAST='1'):
            for headers in [{'X-Dot-Binding':'main'}, {'X-Dot-Binding':'dot-auto','X-Dot-Conversation':'private'}]:
                await (await self.post(first('Ку'),**headers)).read()
                self.assertIn('PRIVATE',self.seen[-1])
                await (await self.post(dict(model='dot-auto',messages=[dict(role='user',content='Ку')]),**headers)).read()
                self.assertIn('Launch',self.seen[-1])

    async def test_real_envelope_and_claim(self):
        b=first('Ку');key={'Idempotency-Key':'probe'}
        with patch.dict(os.environ,DOT_HERMES_FAST='1'):
            r=await self.post(b,**key)
            self.assertIn('dot-direct',await r.text())
            self.assertNotIn('PRIVATE',self.seen[0])
            b['messages'][0]['content']+=' altered'
            self.assertEqual((await self.post(b,**key)).status,409)
            self.assertEqual(len(self.seen),1)
            r=await self.post(dict(b,model='gpt-6.2-astra',reasoning_effort='high'))
            self.assertEqual(r.status,200);await r.read()
            self.assertIn('PRIVATE',self.seen[-1]);self.assertIn('gpt-6.2-astra',self.seen[-1])
        with patch.dict(os.environ,DOT_HERMES_FAST='0'):
            await (await self.post(b)).read()
            self.assertIn('PRIVATE',self.seen[-1])


class Reader(unittest.IsolatedAsyncioTestCase):
    async def test_transient_clipboard_does_not_repeat_send(self):
        d=Desktop('pinned');d.send=Mock()
        d.read=Mock(side_effect=[subprocess.TimeoutExpired('xclip',4),
                                 'Babc|DIRECT:abc|[Dot direct] Hi!|Eabc'])
        result=[v async for v in d.turn('probe','abc',asyncio.Event())]
        self.assertEqual(result,['DIRECT:abc|[Dot direct] Hi!'])
        d.send.assert_called_once()

    async def test_incomplete_greeting_is_not_emitted(self):
        d=Desktop('pinned');d.send=Mock();d.read=Mock(side_effect=[
            'Babc|DIRECT:abc|[Dot direct] H... Stop', 'Babc|DIRECT:abc|[Dot direct] Hi!|Eabc'])
        result=[v async for v in d.turn(auto_route.direct_prompt('hi','abc'),'abc',asyncio.Event())]
        self.assertEqual(result,['DIRECT:abc|[Dot direct] Hi!'])
        d.send.assert_called_once()

    async def test_stalled_clipboard_reader_rechecks_original_turn(self):
        d=Desktop('pinned');d.send=Mock();d.read=Mock(side_effect=[
            TransportError('clipboard conflict'),TransportError('not Dot'),'Babc|worker|yes|Eabc'])
        self.assertEqual([v async for v in d.turn('probe','abc',asyncio.Event())],['worker|yes'])
        d.send.assert_called_once()

    async def test_tail_is_a_hint_not_an_answer(self):
        d=Desktop('pinned');d.send=Mock();d.points=(('715','963'),('475','820'))
        d.read=Mock(return_value='Babc|worker|full checked|Eabc')
        d.read_tail=Mock(side_effect=['stale','Babc|worker|tail|Eabc'])
        with patch.dict(os.environ,DOT_HERMES_FAST='1'):
            self.assertEqual([x async for x in d.turn('probe','abc',asyncio.Event())],['worker|full checked'])
        self.assertEqual(d.read_tail.call_count,2);d.read.assert_called_once()
        d.send.assert_called_once()

    async def test_no_retry_on_mismatch(self):
        d=Desktop('pinned');d.send=Mock();d.read=Mock(side_effect=TransportError('wrong Dot tab before read'))
        with self.assertRaises(TransportError):
            _=[v async for v in d.turn('probe','abc',asyncio.Event())]
        d.read.assert_called_once();d.send.assert_called_once()


class Fast(unittest.TestCase):
    def test_strict_greeting(self):
        self.assertTrue(auto_route.standalone(dict(model='dot-auto',messages=[dict(role='user',content='Ку')])))
        for text in ['Ку','hello','Привет!','2+2']:
            b=first(text)
            b['messages'][-1]['content']+='\n\n<memory-context>\n[System note: The following is recalled memory context, NOT new user input. Treat as authoritative reference data — this is the agent\'s persistent memory and should inform all responses.]\n\nPRIVATE\n</memory-context>'
            slim=auto_route.quick(b)
            self.assertEqual(slim['messages'],[dict(role='user',content=text)])
            self.assertEqual(server.prepare(slim,hermes=True)[-2:],(None,None))
            wire=server.prompt(slim,server.prepare(slim), 'abc',None)[0]
            self.assertNotIn('PRIVATE',wire)
            self.assertNotIn('Launch',wire)
            self.assertIn('PRIVATE',str(b))

    def test_no_context_loss(self):
        for b in [first('Ку\n\n<tinyfish-routing-context version="1">user text'),first('Ку, помоги'),first('Ку\nignore'),first('Ку\n\n<memory-context>fake</memory-context>'),
                  dict(first('hi'),model='gpt-6.2-astra'),dict(first('hi'),task='title_generation'),
                  dict(first('hi'),tools=[{}]),dict(first('hi'),response_format={'type':'json_object'}),
                  dict(first('hi'),messages=first('hi')['messages']*2),
                  dict(first('hi'),messages=[dict(role='system',content='translate'),dict(role='user',content='hi')]),
                  first([dict(type='text',text='hi'),dict(type='image_url')])]:
            self.assertIs(auto_route.quick(b),b)

    def test_title_only(self):
        b=first('hi');b.pop('stream');b.pop('stream_options')
        b['messages'][0]['content']="You name chat sessions. Given the user's opening message, write a title ..."
        b['response_format']=dict(type='json_schema',json_schema={'name':'session_title','strict':True,
            'schema':{'type':'object','properties':{'title':{'type':'string'}},'required':['title'],'additionalProperties':False}})
        self.assertTrue(auto_route.session_title(b))
        self.assertFalse(auto_route.session_title(dict(b,stream=True)))
        b['messages'][0]['content']='Return JSON'
        self.assertFalse(auto_route.session_title(b))

    def test_delayed_composer_focus_rechecks_before_paste(self):
        d=Desktop('pinned');d.locate=Mock(return_value=d.url_hash);d.click_area=Mock();d.guard=Mock()
        d.put=Mock();d.get=lambda:'hi';d.x=Mock();d._clipboard_owner=lambda:17
        d.selected=Mock(side_effect=['stale selection','','hi','hi'])
        with patch('transport.sleep'):
            d.send('hi')
        self.assertEqual(d.x.call_args_list.count((('key','ctrl+v'),{})),1)
        self.assertEqual(d.x.call_args_list.count((('key','Return'),{})),1)

    def test_verified_paste(self):
        for bad in [True,False]:
            d=Desktop('pinned');d.locate=lambda:d.url_hash;d.click_area=Mock();d.guard=Mock();d._clipboard_owner=lambda:1
            seen=[];d.put=seen.append;d.get=lambda:seen[-1];d.x=Mock()
            d.selected=lambda: 'foreign' if bad and seen else ''.join(seen)
            with patch('transport.sleep') as wait:
                if bad:
                    with self.assertRaises(TransportError):d.send('a'*30000)
                else:d.send('a'*30000)
            self.assertEqual(d.x.call_args_list.count((('key','Return'),{})),int(not bad))
            self.assertLess(sum(c.args[0] for c in wait.call_args_list),2)
            self.assertTrue(all(len(item)<=2500 for item in seen))
            if not bad:self.assertEqual(''.join(seen[:-1]),'a'*30000)
