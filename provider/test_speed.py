import json
import os
from unittest.mock import patch
import test_core as base
import speed


@patch.dict(os.environ, DOT_HERMES_SPEED='1')
class Fast(base.Local):
    async def test_title(self):
        b=dict(model='dot-auto',messages=[base.user('Hello there')],task='title_generation')
        r=await self.client.post('/hermes/v1/chat/completions',json=b,headers=self.h)
        self.assertEqual(r.status,200)
        self.assertFalse(self.driver.sent)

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

    def test_exact(self):
        self.assertEqual(speed.greeting('ку!'),'ку!')
        self.assertFalse(speed.greeting('ку! do something'))
        self.assertFalse(speed.greeting('ку\n<memory-context>other'))

    def test_index(self):
        tools={'read_file':dict(description='sentinel'),'write_file':{}}
        self.assertNotIn('sentinel',json.dumps(speed.index(tools)))
        self.assertEqual(speed.resolve('{"need":["read_file"]}',tools),{'read_file':tools['read_file']})
        with self.assertRaises(ValueError):speed.resolve('{"need":["other"]}',tools)
