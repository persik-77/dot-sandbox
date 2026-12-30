import unittest
from client_profile import summary

class Evidence(unittest.TestCase):
    def rows(self):
        return [dict(phase='before',route='hermes',scenario='greeting',warm=True,index=i,ok=True,
                monotonic_ms=dict(received=0,visible=2700,client=3000,finish=3100)) for i in range(1,11)]
    def test_missing_end(self):
        from client_profile import provider_traces
        self.assertEqual(provider_traces(['{"started":1,"launch":2,"submitted":3}'])['incomplete'],1)

    def test_exact(self):
        result=summary(self.rows())[0]['stats']
        self.assertTrue(result['first_text']['met'])
        self.assertTrue(result['visible_to_client']['met'])
        self.assertNotIn('parent_delay',result)
    def test_partial(self):
        rows=self.rows(); rows[0]['ok']=False
        self.assertIsNone(summary(rows)[0]['stats']['first_text']['met'])
    def test_invalid(self):
        rows=self.rows()
        with self.assertRaises(ValueError): summary(rows+rows)
        rows[0]['monotonic_ms']['finish']=1
        with self.assertRaises(ValueError): summary(rows)
    def test_split(self):
        rows=self.rows(); rows[0]['warm']=False
        self.assertEqual(len(summary(rows)),2)
