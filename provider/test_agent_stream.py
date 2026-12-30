import json
import unittest
import server


def history(n,progress=False):
    messages=[dict(role='user',content='run')]
    for i in range(n):
        calls=[dict(type='function',id=f'{i}-{j}',function=dict(name='job',arguments=json.dumps({'job':j}))) for j in (1,2)]
        messages.append(dict(role='assistant',content=None,tool_calls=calls))
        messages.extend(dict(role='tool',tool_call_id=c['id'],content=str(i if progress else 0)) for c in reversed(calls))
    return messages


def turn(messages,ids=(1,2)):
    parts=server.prepare(dict(model='gpt-6.2-astra',reasoning_effort='high',messages=messages,tools=[dict(type='function',function=dict(name='job'))]))
    return server.decode(json.dumps(dict(calls=[dict(name='job',arguments=dict(job=i)) for i in ids])),parts,{})


class AgentSafety(unittest.TestCase):
    def test_duplicate_batch(self):
        with self.assertRaises(server.inputs.InputError):turn(history(0),(1,1))

    def test_hermes_reorders_signed_arguments(self):
        def signature(args):
            msg=history(1)[1]
            msg['tool_calls'][0]['id']='call_d7_example'
            msg['tool_calls'][0]['function']['arguments']=args
            return server.history_digest([msg])
        original=signature('{"z":1,"a":2}')
        self.assertEqual(original,signature('{"a": 2, "z": 1}'))
        self.assertNotEqual(original,signature('{"a": 3, "z": 1}'))

    def test_loop(self):
        with self.assertRaises(server.inputs.InputError):turn(history(3),(2,1))

    def test_progress(self):
        self.assertEqual(len(turn(history(50,True))['tool_calls']),2)

    def test_steer(self):
        self.assertEqual(len(turn(history(4)+[dict(role='user',content='repeat now')])['tool_calls']),2)
