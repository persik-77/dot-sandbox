import json,unittest
import server

from test_core070 import Local,user
from test_core070_tools import TOOLS

class Replay(Local):
    async def test_no_cross_endpoint_tool_replay(self):
        self.driver.answer='{"content":"ok"}'
        headers={**self.h,'Idempotency-Key':'cross-route'}
        payload=dict(model='gpt-6.2-astra',reasoning_effort='high',messages=[user('go')],tools=TOOLS)
        first=await self.client.post('/v1/chat/completions',json=payload,headers=headers)
        self.assertEqual(first.status,200)
        other=await self.client.post('/hermes/v1/chat/completions',json=payload,headers=headers)
        self.assertEqual(other.status,409)
        self.assertEqual(len(self.driver.sent),1)

class Envelopes(unittest.TestCase):
    def decode(self,hermes=True,parallel=True,values=(1,2)):
        calls=[dict(name='foo',arguments=dict(i=i)) for i in values]
        spec=dict(type='object',properties=dict(calls=dict(type='array',items=dict(type='object'))))
        wire=json.dumps(dict(calls=[dict(name='tool_call',arguments=dict(calls=calls))]))
        return server.decode(wire,([] ,{'tool_call':dict(parameters=spec)},dict(type='text'),None,None),dict(parallel_tool_calls=parallel),hermes=hermes)['tool_calls']
    def test_split(self):
        calls=self.decode();self.assertEqual(len(calls),2)
        self.assertEqual(len({c['id'] for c in calls}),2)
        self.assertEqual([json.loads(c['function']['arguments'])['calls'][0]['arguments']['i'] for c in calls],[1,2])
        self.assertEqual(len(self.decode(False)),1)
    def test_block(self):
        for options in [dict(parallel=False),dict(values=(1,1)),dict(values=range(17))]:
            with self.assertRaises((ValueError,server.inputs.InputError)):self.decode(**options)
