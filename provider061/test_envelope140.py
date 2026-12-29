import json,unittest
import server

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
