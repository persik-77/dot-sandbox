import unittest,json
import test_core070 as base
class TestHermes(base.Local):
 async def test_list(self):
  path='/hermes/v1/models'
  self.assertEqual((await self.client.get(path)).status,401)
  self.assertEqual([x['id'] for x in (await (await self.client.get(path,headers=self.h)).json())['data']],['gpt-6.2-astra','gpt-6.2-sol'])
 async def test_body(self):
  msg='\\<tag\\>  \nhttps://example.com'
  for name,levels in [('astra','high xhigh max ultra'),('sol','high max ultra')]:
   for level in levels.split():
    body=dict(model='gpt-6.2-'+name,reasoning_effort=level,messages=[base.user(msg)])
    r=await self.client.post('/hermes/v1/chat/completions',json=body,headers=self.h)
    self.assertEqual(r.status,200)
    prompt=self.driver.sent[-1][0]
    self.assertIn('reasoning_effort='+level+'.',prompt)
    self.assertIn('opaque',prompt)
    self.assertNotIn('entire payload verbatim',prompt)
    self.assertIn('relevant context',prompt)
    self.assertNotIn('Omit only the outer JSON wrapper',prompt)
    self.assertEqual(json.loads(prompt.split('literal |. ',1)[1])['messages'][0]['content'],msg)
 async def test_bad_payload(self):
  self.driver.helper='ERROR';self.driver.answer='The enclosed JSON contains invalid escapes such as private. No helper was launched.'
  r=await self.post();self.assertEqual(r.status,422);self.assertEqual(len(self.driver.sent),1)
  self.assertEqual((await r.json())['error']['message'],'Dot rejected the message encoding before launch')
