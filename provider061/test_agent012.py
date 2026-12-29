"""Offline transport invariants only. No claims about model understanding."""
import test_context073 as harness

class Turns(harness.unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.Boundary.asyncSetUp
    request = harness.Boundary.request
    async def turn_checked(self, messages, conversation='demo', client='a'):
        h={'X-Dot-Client':'hermes-'+client*24,'X-Dot-Binding':'dot-auto','X-Dot-Conversation':conversation}
        status, result=await self.request(dict(model=harness.BASE,reasoning_effort='high',messages=messages),headers=h)
        self.assertEqual(status,200)
        return result['choices'][0]['message'],result['dot']['resumed']

    async def test_native_hermes_effort(self):
        base=dict(model='dot-auto',messages=[harness.user('Describe a queue')],reasoning_effort='none')
        status,_=await self.request(base)
        self.assertEqual(status,200)
        status,_=await self.request(dict(base,model='astra-6.2-ultra'))
        self.assertEqual(status,200)
        self.assertIn('reasoning_effort=ultra',self.sent[-1][0])
        status,_=await self.request(dict(base,reasoning_effort='high'))
        self.assertEqual(status,400)

    def test_pinned_greeting(self):
        import hashlib
        from auto073 import approved_greeting
        prompt='My private client setup'
        pin=hashlib.sha256(prompt.encode()).hexdigest()
        req=dict(model='dot-auto',stream=True,stream_options={'include_usage':True},
                 messages=[dict(role='system',content=prompt),harness.user('Hello!')])
        self.assertEqual(approved_greeting(req,pin)['messages'],req['messages'][1:])
        for extra in [dict(stream_options={'include_usage':1}),dict(tools=[{}]),dict(model='astra-6.2-ultra'),dict(messages=req['messages']+[harness.user('stop')]),
                      dict(messages=[req['messages'][0],harness.user('Hello! stop')])]:
            changed=req|extra
            self.assertIs(approved_greeting(changed,pin),changed)
        req['messages'][0]['content']+=' never answer'
        self.assertIs(approved_greeting(req,pin),req)

    def test_long_hermes_envelope(self):
        import json
        text='Keep the user restrictions intact. '*680
        tools={f'tool_{i}':dict(name=f'tool_{i}',description='Use for approved local requests only. '*35,parameters={'type':'object'}) for i in range(20)}
        messages=[dict(role='system',content=text),harness.user('Do not publish')]
        report={}
        raw=harness.server.browser_prompt('',dict(messages=messages,tools=tools),report)
        wire=json.loads(raw)
        self.assertEqual(messages,wire['messages'])
        self.assertLessEqual(report['browser_units'],45000)
        for item in wire.pop('shared_tool_descriptions'):
            for name in item['names']:
                wire['tools'][name]['description']=item['description']
        self.assertEqual(wire['tools'],tools)
        self.assertTrue(all('description' in spec for spec in tools.values()))

    async def test_revision(self):
        messages=[harness.user('Keep database unchanged. '+('context '*3000))]
        for instruction in ['Implement A and B','Cancel B; add C','Restore B only on Linux']:
            reply,_=await self.turn_checked(messages)
            messages.extend([reply,harness.user(instruction)])
            updated,resume=await self.turn_checked(messages)
            self.assertTrue(resume)
            self.assertIn(instruction,self.sent[-1][0])
            self.assertNotIn('context '*100,self.sent[-1][0])
            messages.append(updated)
            messages.append(harness.user('Report active scope'))

    async def test_rewrite(self):
        reply,_=await self.turn_checked([harness.user('discarded-marker')])
        _,resume=await self.turn_checked([harness.user('compressed-marker'),reply,harness.user('continue')])
        self.assertFalse(resume)
        self.assertNotIn('discarded-marker',self.sent[-1][0])
        self.assertIn('compressed-marker',self.sent[-1][0])

    async def test_cross_session(self):
        history=[harness.user('shared input')]
        reply,_=await self.turn_checked(history)
        for conversation,client in [('other','a'),('demo','b')]:
            _,resume=await self.turn_checked(history+[reply,harness.user('continue')],conversation,client)
            self.assertFalse(resume)
