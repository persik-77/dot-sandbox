import unittest
import oc_tail


class JsonRun(unittest.TestCase):
    def test_title_and_guard(self):
        for prefix in ([],['--pure']):
            for fmt in (['--format=json'],['--format','json']):
                args=prefix+['run']+fmt
                self.assertEqual(oc_tail.json_run(tuple(args+['hello'])),prefix+['run','--title','Dot']+fmt+['hello'])
                for option in (['--title','My own'],['--title=x'],['--session=x'],['-s','s'],['--continue'],['--fork'],['--attach','local']):
                    self.assertEqual(oc_tail.json_run(args+option),args+option)
        for args in (['run','--','--format=json'],['run','--format','default'],['export','--format=json'],[]):
            self.assertIsNone(oc_tail.json_run(args))
