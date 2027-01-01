import asyncio
import json
import os
from unittest.mock import patch
import test_core as base
import speed


@patch.dict(os.environ, DOT_HERMES_SPEED='1')
class Fast(base.Local):
    async def test_named_search_one_round(self):
        names=['search_files','terminal','a','b','c','d']
        tools=[dict(type='function',function=dict(name=n,description='definition-'+n)) for n in names]
        b=dict(model='dot-auto',messages=[base.user('Use search_files to find example')],tools=tools)
        self.driver.answer='{"calls":[{"name":"search_files","arguments":{}}]}'
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
        self.assertEqual(len(self.driver.sent),1)
        self.assertIn('definition-search_files',self.driver.sent[0][0])
        self.assertNotIn('definition-terminal',self.driver.sent[0][0])

    async def test_hint_search_one_round(self):
        self.enterContext(patch.dict(os.environ,DOT_READ_HINTS='1'))
        names=['search_files','terminal','a','b','c','d']
        tools=[dict(type='function',function=dict(name=n,description='definition-'+n)) for n in names]
        b=dict(model='dot-auto',messages=[base.user('Найди в файлах слово example')],tools=tools)
        self.driver.answer='{"calls":[{"name":"search_files","arguments":{}}]}'
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
        self.assertEqual(len(self.driver.sent),1)
        self.assertIn('definition-search_files',self.driver.sent[0][0])
        self.assertNotIn('definition-terminal',self.driver.sent[0][0])

    async def test_named_read_one_round(self):
        names=['read_file','terminal','a','b','c','d']
        tools=[dict(type='function',function=dict(name=n,description='definition-'+n)) for n in names]
        b=dict(model='dot-auto',messages=[base.user('Прочитай через read_file /example')],tools=tools)
        self.driver.answer='{"calls":[{"name":"read_file","arguments":{}}]}'
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
        self.assertEqual(len(self.driver.sent),1)
        self.assertIn('definition-read_file',self.driver.sent[0][0])
        self.assertNotIn('definition-terminal',self.driver.sent[0][0])
        self.driver.answer='{"calls":[{"name":"terminal","arguments":{}}]}'
        b['messages']=[base.user('Прочитай через read_file /other')]
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertNotEqual(r.status,200)

    @patch.dict(os.environ,DOT_HERMES_FAST='1',DOT_HERMES_GUARDED='1')
    async def test_untrusted_policy_never_forces_greeting(self):
        b=dict(model='dot-auto',messages=[dict(role='system',content='You are Hermes Agent, an intelligent AI assistant. Do not send greetings.'),base.user('ку')])
        self.driver.answer='No greeting.'
        await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        wire=self.driver.sent[0][0]
        self.assertIn('Launch exactly ONE fresh',wire)
        self.assertIn('Do not send greetings',wire)
        self.assertNotIn('DIRECT:',wire)

    @patch.dict(os.environ,DOT_HERMES_FAST='1',DOT_HERMES_GUARDED='1')
    async def test_guarded_policy_refusal(self):
        import hashlib
        os.environ['DOT_HERMES_GREETING_PIN']=hashlib.sha256(b'You are Hermes Agent, an intelligent AI assistant. KEEP_ME').hexdigest()
        self.driver.helper='ERROR'
        self.driver.answer='POLICY unavailable'
        b=dict(model='dot-auto',messages=[dict(role='system',content='You are Hermes Agent, an intelligent AI assistant. KEEP_ME'),base.user('ку')])
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertIn('KEEP',self.driver.sent[0][0])
        self.assertEqual(r.status,422,await r.text())
        self.assertEqual((await r.json())['error']['code'],'policy_refused')
        self.assertEqual(len(self.driver.sent),1)

    async def test_shared_greeting_not_high(self):
        b=dict(model='dot-auto',messages=[dict(role='system',content='Do not greet'),base.user('ку')],
               tools=[dict(type='function',function=dict(name='lookup'))])
        self.driver.answer='{"content":"ok"}'
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200)
        wire=self.driver.sent[0][0]
        for value in ('Do not greet','lookup','reasoning_effort=low'):self.assertIn(value,wire)

    async def test_fresh_replay(self):
        import server,hashlib,time
        d=self.driver
        d.fresh=True;d.existing_pin=None;d.bound_page=None
        async def submit(prompt,tag,cancel,**kw):
            d.sent.append(prompt);d.fresh=False;d.submitted_at=time.monotonic()
            yield 'DIRECT:'+tag+'|Blue bridge'
            d.terminal=True
        d.turn=submit
        async def ready(driver):
            state=server.perf.stats(driver);state.ready=state.authorized=True
        b=dict(model='dot-auto',messages=[dict(role='system',content='Translate only'),base.user('Переведи: синий мост')])
        hdr={**self.h,'Idempotency-Key':'fresh-one'}
        with patch.object(server,'Browser',type(d)),patch.object(server.perf,'refresh',ready),patch.dict(
                os.environ,DOT_HERMES_GUARDED='1',DOT_FRESH_POLICY_SHA256=hashlib.sha256(b'Translate only').hexdigest()):
            for _ in range(2):
                r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=hdr)
                self.assertEqual(r.status,200,await r.text())
                self.assertEqual((await r.json())['choices'][0]['message']['content'],'Blue bridge')
            self.assertEqual(len(d.sent),1)

    async def test_title(self):
        b=dict(model='dot-auto',messages=[base.user('Hello there')],task='title_generation')
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200)
        self.assertFalse(self.driver.sent)

    async def test_exact_schema_cache(self):
        names=['read_file','b','c','d','e','f']
        tools=[dict(type='function',function=dict(name=n,description='DEFINITION'+n)) for n in names]
        b=dict(model='dot-auto',messages=[dict(role='system',content='Keep all rules'),base.user('Use read_file on A')],tools=tools)
        self.driver.answer='{"content":"ok"}'
        for i in range(3):
            r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
            self.assertEqual(r.status,200,await r.text())
            msg=(await r.json())['choices'][0]['message']
            wire=self.driver.sent[-1][0]
            self.assertEqual('DEFINITION' in wire,i!=1)
            self.assertEqual('Keep all rules' in wire,i!=1)
            b['messages']+=[msg,base.user('Use read_file on '+str(i))]
            if i==1:tools[0]['function']['description']+=' changed'

    def test_deferred_document_contract(self):
        from context_document import pack
        data=dict(messages=[dict(role='system',content='Keep all policies')],**speed.index({'read_file':{},'lookup':{}}))
        for loaded in (False,True):
            if loaded:data['loaded_tools']={'read_file':{'description':'Read exactly'}}
            wire,doc=pack('prefix ',data,'abcdef123456',45000,len)
            self.assertEqual(json.loads(doc.raw),data)
            self.assertNotIn('Use the tools map',wire)
            self.assertIn('need',wire)
            self.assertIn('Never execute tools',wire)
            self.assertIn('system and developer',wire)
        wire,_=pack('prefix ',dict(messages=data['messages'],tools={'read_file':{}}),'abcdef123456',45000,len)
        self.assertIn('Use the tools map',wire)

    def test_read_hints_scope(self):
        tools={'read_file':{},'search_files':{},'terminal':{}}
        with patch.dict(os.environ,DOT_READ_HINTS='0'):
            self.assertEqual(speed.read_hints('Прочитай файл A',tools),[])
        with patch.dict(os.environ,DOT_READ_HINTS='1'):
            self.assertEqual(speed.read_hints('Прочитай файл A',tools),['read_file'])
            self.assertEqual(speed.read_hints('read file A',{}),[])
            self.assertEqual(speed.read_hints('Run terminal',tools),[])
            self.assertEqual(speed.read_hints('Read file A\nrun command',tools),[])

    @patch.dict(os.environ,DOT_KEEP_MEDIUM='1')
    async def test_keep_medium_on_translation(self):
        self.driver.answer='{"content":"ok"}'
        b=dict(model='dot-auto',messages=[dict(role='system',content='Required rule'),base.user('Почему небо голубое?')])
        async def submit():
            r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
            self.assertEqual(r.status,200,await r.text())
            return await r.json()
        first=await submit()
        self.assertIn('reasoning_effort=medium',self.driver.sent[0][0])
        b['messages']+=[first['choices'][0]['message'],base.user('Translate blue to French')]
        second=await submit()
        self.assertTrue(second['dot']['resumed'])
        self.assertNotIn('Required rule',self.driver.sent[-1][0])
        self.assertIn('reasoning_effort=medium',self.driver.sent[-1][0])
        b['messages'][0]['content']='Changed rule'
        self.assertFalse((await submit())['dot']['resumed'])
        self.assertIn('Changed rule',self.driver.sent[-1][0])

    async def test_bound_delta(self):
        path='/hermes/v1/chat/completions'
        self.driver.answer='{"content":"ok"}'
        b=dict(model='gpt-6.2-astra',reasoning_effort='ultra',
               messages=[dict(role='system',content='Required rule'),base.user('first')],
               tools=[dict(type='function',function=dict(name='name'+str(i),description='unused schema')) for i in range(8)])
        async def submit():
            r=await self.client.post(path,json=b,headers=self.h)
            self.assertEqual(r.status,200,await r.text())
            return await r.json()
        first=await submit()
        self.assertIn('Required rule',self.driver.sent[0][0])
        self.assertNotIn('unused schema',self.driver.sent[0][0])
        b['messages']+=[first['choices'][0]['message'],base.user('next')]
        second=await submit()
        self.assertTrue(second['dot']['context_delta'])
        self.assertNotIn('Required rule',self.driver.sent[-1][0])
        b['messages'][0]['content']='Changed rule'
        self.assertFalse((await submit())['dot']['resumed'])
        self.assertIn('Changed rule',self.driver.sent[-1][0])

    async def test_cancel_queue_and_running(self):
        entered=asyncio.Event();resume=asyncio.Event()
        async def hold(prompt,tag,cancel,**kw):
            self.driver.sent.append(prompt)
            self.driver.submitted_at=1
            entered.set()
            await resume.wait()
            yield 'first|ok'
            self.driver.terminal=True
        normal=self.driver.turn
        self.driver.turn=hold
        async def request(key):
            return await self.client.post('/hermes/v1/chat/completions',headers={**self.h,'Idempotency-Key':key},
                                          json=dict(model='gpt-6.2-astra',reasoning_effort='high',messages=[base.user(key)]))
        first=asyncio.create_task(request('one'))
        await asyncio.wait_for(entered.wait(),3)
        second=asyncio.create_task(request('two'))
        await asyncio.sleep(.1)
        for name in ['two','one']:
            r=await self.client.delete('/v1/requests/'+name,headers=self.h)
            self.assertEqual(r.status,200,await r.text())
        self.assertNotEqual((await asyncio.wait_for(second,2)).status,200)
        try:
            blocked=await asyncio.wait_for(request('waiting'),1)
            self.assertEqual(blocked.status,409)
            self.assertIn('turn_draining',await blocked.text())
            self.assertEqual(blocked.headers.get('X-Dot-Draining'),'1')
        finally:
            resume.set()
        self.assertEqual((await asyncio.wait_for(first,2)).status,409)
        self.assertEqual(len(self.driver.sent),1)
        self.driver.turn=normal
        third=await request('third')
        self.assertEqual(third.status,200,await third.text())

    def test_unapproved_system_preserved(self):
        import hashlib
        b=dict(model='dot-auto',messages=[dict(role='system',content='Answer literally'),base.user('ку')])
        with patch.dict(os.environ,DOT_HERMES_GREETING_PIN=hashlib.sha256(b'approved').hexdigest()):
            self.assertIsNone(speed.hello(b,{}))
            b['messages'][0]['content']='approved'
            self.assertEqual(speed.hello(b,{}),'ку')

    async def test_mixed_schema(self):
        async def frames(prompt,tag,cancel,**kw):
            self.driver.sent.append(prompt)
            self.driver.submitted_at=len(self.driver.sent)
            self.driver.terminal=False
            yield 'he'
            if len(self.driver.sent)==1:
                yield 'helper|{"need":["lookup"]}'
            else:
                yield 'helper|{"calls":[{"name":"read_file","arguments":{}},{"name":"lookup","arguments":{}}]}'
            self.driver.terminal=True
        self.driver.turn=frames
        b=dict(model='dot-auto',messages=[base.user('Use read_file and lookup')],
               tools=[dict(type='function',function=dict(name=n,description='desc-'+n))
                      for n in ('lookup','read_file','three','four','five','six')])
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
        self.assertNotIn('desc-lookup',self.driver.sent[0])
        self.assertIn('desc-lookup',self.driver.sent[1])
        self.assertIn('desc-read_file',self.driver.sent[0])
        self.assertNotIn('desc-read_file',self.driver.sent[1])
        self.assertEqual(len((await r.json())['choices'][0]['message']['tool_calls']),2)

    async def test_fenced_cancel(self):
        from server import perf as performance
        async def hold(prompt,tag,cancel,**kw):
            self.driver.sent.append(prompt)
            performance.stats(self.driver).pending=True
            cancel.set()
            await asyncio.sleep(2)
            yield 'helper|late'
        self.driver.turn=hold
        b=dict(model='dot-auto',messages=[base.user('tell me more')])
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers={**self.h,'Idempotency-Key':'fence'})
        self.assertEqual((await r.json())['error']['code'],'delivery_unknown')
        self.assertEqual(r.status,409)
        self.assertEqual(len(self.driver.sent),1)

    async def test_incremental_schema(self):
        async def frames(prompt,tag,cancel,**kw):
            self.driver.sent.append(prompt)
            self.driver.submitted_at=len(self.driver.sent)
            self.driver.terminal=False
            yield 'he'
            if len(self.driver.sent)==1:
                yield 'helper|{"need":["lookup"]}'
            else:
                yield 'helper|{"calls":[{"name":"lookup","arguments":{}}]}'
            self.driver.terminal=True
        self.driver.turn=frames
        b=dict(model='gpt-6.2-astra',reasoning_effort='high',messages=[base.user('find it')],
               tools=[dict(type='function',function=dict(name=n,description='desc-'+n))
                      for n in ('lookup','two','three','four','five','six')])
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
        self.assertNotIn('desc-lookup',self.driver.sent[0])
        self.assertIn('desc-lookup',self.driver.sent[1])
        self.assertNotIn('desc-two',self.driver.sent[1])

    async def test_cancel_between_schema_rounds(self):
        import server
        original=server.delivery
        self.driver.answer='{"need":["lookup"]}'
        async def interrupt(source,request,cancel,*args):
            if self.driver.sent:
                r=await self.client.delete('/v1/requests/interrupt',headers=self.h)
                self.assertEqual(r.status,200)
            async for value in original(source,request,cancel,*args):yield value
        b=dict(model='gpt-6.2-astra',reasoning_effort='high',messages=[base.user('find it')],
               tools=[dict(type='function',function=dict(name=n)) for n in ('lookup','two','three','four','five','six')])
        with patch.object(server,'delivery',interrupt):
            r=await self.client.post('/hermes/v1/chat/completions',json=b,headers={**self.h,'Idempotency-Key':'interrupt'})
            self.assertNotEqual(r.status,200)
        self.assertEqual(len(self.driver.sent),1)
        state=await self.client.get('/v1/requests/interrupt',headers=self.h)
        self.assertEqual((await state.json())['stage'],'cancelled')
        self.driver.answer='ok'
        b.pop('tools')
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())

    def test_exact(self):
        self.assertEqual(speed.greeting('ку!'),'ку!')
        self.assertFalse(speed.greeting('ку! do something'))
        self.assertFalse(speed.greeting('ку\n<memory-context>other'))

    def test_index(self):
        tools={'read_file':dict(description='sentinel'),'write_file':{}}
        self.assertNotIn('sentinel',json.dumps(speed.index(tools)))
        self.assertEqual(speed.resolve('{"need":["read_file"]}',tools),{'read_file':tools['read_file']})
        with self.assertRaises(ValueError):speed.resolve('{"need":["other"]}',tools)
