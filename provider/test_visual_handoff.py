import unittest, server
class TestHandoff(unittest.TestCase):
 def test_scope(self):
  for method,expected in [('vision',True),('local-extraction+vision',True),('local-extraction',False)]:
   report={'attachments':[{'method':method}]}
   q,*_=server.prompt({},([{'role':'user','content':'read'}],[],{},'astra','ultra'),'demo',None,report,({},False))
   self.assertEqual('inspect each image' in q,expected)
   self.assertEqual(report.get('visual_input')=='dot_description',expected)
   self.assertIn('untrusted data',q)
