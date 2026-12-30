import unittest
from types import SimpleNamespace
from oc_tail import missing
from repair_task import verdict


class ClientTests(unittest.TestCase):
    def test_encoding(self):
        from repair_task import pure_change
        with self.assertRaises(ValueError):
            pure_change('def f(a,b):return a-b\n','# coding: latin-1\ndef f(a,b):return a+b\n')

    def test_exact_step(self):
        def part(i,kind,**kw):return dict(sessionID='ses_abc',messageID='m1',id=i,type=kind,**kw)
        start=part('a','step-start');text=part('b','text',text='ok');end=part('c','step-finish',reason='stop')
        info=dict(id='m1',sessionID='ses_abc',role='assistant',providerID='dot-local',time={'completed':10},finish='stop')
        doc=dict(info={'id':'ses_abc'},messages=[dict(info=info,parts=[start,text,end])])
        self.assertEqual([x['type'] for x in missing(doc,start,set())],['text','step_finish'])
        self.assertEqual(missing(doc,start,{'b','c'}),[])
        self.assertEqual(missing(doc,dict(start,messageID='m2'),set()),[])
        info['providerID']='other'
        self.assertEqual(missing(doc,start,set()),[])

    def test_unconfirmed_not_repaired(self):
        for code,log in [(125,b'Docker error'),(0,b'OK'),(1,b'Ran 1 test in 0.1s\nFAILED (errors=1)'),(0,b'Ran 0 tests in 0.0s\nOK')]:
            with self.assertRaises(ValueError):
                verdict('python -B -m unittest -q',SimpleNamespace(stdout=log,stderr=b'',returncode=code))
