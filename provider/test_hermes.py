import json
import os
from unittest.mock import patch
import test_core as base
import server


class TestHermes141(base.Local):
    @patch.dict(os.environ, DOT_HERMES_INLINE_LIMIT='12000')
    async def test_soft_limit(self):
        for n in (100,12000,40000):
            b=dict(model='dot-auto',messages=[dict(role='system',content='a'*n),base.user('Explain rain')])
            parts=server.prepare(b,hermes=True)
            docs=[]
            wire,_,_=server.prompt(b,parts,'123456789abc',None,{},documents=docs)
            if n==100:
                self.assertFalse(docs)
            else:
                self.assertEqual(len(docs),1)
                self.assertEqual(json.loads(docs[0].raw)['messages'],b['messages'])
                self.assertLess(server.browser_units(wire),2000)
                self.assertIn('a'*n,server.prompt(b,parts,'123456789abc',None,{})[0])

    async def test_real_size(self):
        for model, effort in [('dot-auto','medium'),('gpt-6.2-astra','ultra'),('astra-6.2-ultra','max')]:
            b = dict(model=model, reasoning_effort=effort,
                     messages=[dict(role='system',content='Keep all roles. '*2800),base.user('Hello')],
                     tools=[dict(type='function',function=dict(name='lookup',description='Test '*9900,
                            parameters={'type':'object'}))])
            with patch.dict(os.environ, DOT_HERMES_DOCUMENT='1'):
                resp = await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
                self.assertEqual(resp.status,422,await resp.text())
                self.assertEqual((await resp.json())['error']['code'],'first_turn_capacity')
            if model!='gpt-6.2-astra':
                b.pop('reasoning_effort')
            docs=[]
            wire,_,_=server.prompt(b,server.prepare(b,hermes=True),'123456789abc',None,{},documents=docs)
            self.assertLess(server.browser_units(wire),45000)
            self.assertIn('lookup',wire)
            body=json.loads(docs[0].raw)
            self.assertEqual(body['messages'],b['messages'])
            self.assertEqual(body['tools']['lookup'],b['tools'][0]['function'])
            if model!='dot-auto':self.assertIn('reasoning_effort=ultra',wire)

    @patch.dict(os.environ, DOT_HERMES_DOCUMENT='1')
    async def test_auto(self):
        b=dict(model='dot-auto',reasoning_effort='medium',messages=[base.user('Hello there, friend')])
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200,await r.text())
