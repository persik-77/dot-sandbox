"""Synthetic OpenCode JSON stdout and public export, not a local client database."""
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import oc_tail


class OpenCode(unittest.TestCase):
    def setUp(self):
        common = dict(sessionID='ses_072',messageID='msg_one')
        self.start = dict(common,type='step-start',id='a')
        self.text: dict = dict(common,type='text',id='b',text='READY 🌊')
        self.stop = dict(common,type='step-finish',id='c',reason='stop')
        info = dict(id='msg_one',sessionID='ses_072',finish='stop',time={'completed':100},
                    providerID='dot-local',modelID='astra-6.2-high',role='assistant')
        self.message: dict = dict(info=info,parts=[self.start,self.text,self.stop])
        self.doc = dict(info={'id':'ses_072'},messages=[self.message])

    def invoke(self,parts,*,recover=True,rc=0):
        lines = [dict(type=p['type'].replace('-','_'),sessionID='ses_072',part=p) for p in parts]
        args = ['run','--format','json','-m','dot-local/astra-6.2-high','hello']
        with patch.object(oc_tail.subprocess,'Popen') as launch,patch.object(oc_tail.subprocess,'run') as export, \
             patch('sys.stdout',io.TextIOWrapper(io.BytesIO(),encoding='utf8')),patch('sys.stderr',io.StringIO()):
            proc = launch.return_value.__enter__.return_value
            proc.stdout = io.BytesIO(b''.join((json.dumps(x)+'\n').encode() for x in lines))
            proc.wait.return_value = rc
            export.return_value = SimpleNamespace(stdout=json.dumps(self.doc).encode())
            result = oc_tail.run(args,recover=True) if recover else oc_tail.run(args)
            launch.assert_called_once_with(['opencode',*args],stdout=oc_tail.subprocess.PIPE)
            if export.called:
                export.assert_called_once()
                self.assertNotIn('DOT_LOCAL_API_KEY',export.call_args.kwargs['env'])
                self.assertEqual(export.call_args.args[0],['opencode','export','--pure','ses_072'])
            out = [json.loads(x) for x in oc_tail.sys.stdout.buffer.getvalue().splitlines()]
            self.assertEqual(out[:len(lines)],lines)
            return result,export.called,out[len(lines):]

    def test_start_only_requires_explicit_permission(self):
        self.assertEqual(self.invoke([self.start],recover=False),(1,False,[]))
        self.assertEqual(self.invoke([self.start],rc=11),(11,False,[]))
        self.assertEqual(self.invoke([self.start,self.text,self.stop]),(0,False,[]))
        self.text['metadata'] = {'private':'ignored'}
        rc,called,events = self.invoke([self.start])
        self.assertNotIn('metadata',events[0]['part'])
        self.assertEqual((rc,called),(0,True))
        self.assertEqual([x['type'] for x in events],['text','step_finish'])
        self.assertEqual(events[0]['part']['text'],'READY 🌊')
        self.assertTrue(all(x['recovered'] for x in events))
        self.assertEqual([x['type'] for x in self.invoke([self.start,self.text])[2]],['step_finish'])

    def test_no_false_success_or_exported_unrelated_text(self):
        for tail in [[self.stop],[dict(self.text,text=''),self.stop],[self.text,self.text,self.stop],
                     [self.text,dict(self.stop,reason='length')],[dict(self.text,messageID='other'),self.stop],
                     [self.text,dict(self.stop,id='z'),self.stop],[dict(self.text,type='tool'),self.stop]]:
            self.message['parts'] = [self.start,*tail]
            self.assertEqual(self.invoke([self.start]),(1,True,[]))
        self.message['parts'] = [self.start,self.text,self.stop]
        self.assertEqual(self.invoke([self.start,dict(self.text,text='other')]),(1,True,[]))
        self.message['info']['providerID'] = 'other'
        self.assertEqual(self.invoke([self.start]),(1,True,[]))

    def test_wrong_finish_or_missing_text_is_not_success(self):
        self.assertEqual(self.invoke([self.start,self.stop]),(1,False,[]))
        self.assertEqual(self.invoke([self.start,self.text,dict(self.stop,sessionID='ses_else')]),(1,False,[]))
        self.assertEqual(self.invoke([]),(1,False,[]))

    def test_completed_tool_step_before_final_text(self):
        first = dict(self.start,id='tool-start',messageID='msg_tool')
        end = dict(self.stop,id='tool-end',messageID='msg_tool',reason='tool-calls')
        self.assertEqual(self.invoke([first,end,self.start,self.text,self.stop]),(0,False,[]))
        self.assertEqual(self.invoke([first,end]),(1,False,[]))
