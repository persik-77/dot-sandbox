import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


class Integration(unittest.TestCase):
    def test_evidence(self):
        import handoff
        passing={'after':{'exit':0,'conclusive':True},'regression':{'missing':[]}}
        self.assertEqual(handoff.unresolved({'unit':passing}),[])
        rows={'unit':dict(passing,regression={'missing':['lost']}),
              'unit_js':dict(passing,after={'exit':0,'conclusive':False}),
              'performance':dict(passing,wall_ratio=2)}
        self.assertEqual(set(handoff.unresolved(rows)),set(rows))

    def test_matching_response(self):
        from lifecycle import Activity
        watcher=Activity(ROOT)
        watcher.before({'method':'tools/call','id':7,'params':{'name':'exec_command'}})
        with patch('dot.task_data',return_value=(ROOT,{'baseline_files':{}})),patch('checkpoints.collect',return_value={}) as collect:
            watcher.after({'id':8})
            watcher.after({'method':'notifications/message'})
            collect.assert_not_called()
            watcher.after({'id':7,'result':{}})
            collect.assert_called_once()

    def test_challenge(self):
        from connect_guide import ReadProof
        proof = ReadProof("output/probe","answer")
        proof.ask({"id":8,"method":"tools/call","params":{"name":"read_file","arguments":{"path":"output/probe"}}})
        self.assertFalse(proof.accept({"id":7,"result":{"content":"answer"}}))
        self.assertTrue(proof.accept({"id":8,"result":{"content":"answer"}}))
        self.assertFalse(proof.accept({"id":8,"result":{"content":"answer"}}))

    def test_clients(self):
        import integrations
        import tomllib
        for client in ("cursor","claude","hermes","vscode","codex"):
            config = integrations.render(client,["sh","run.sh","/tmp/demo"])
            obj = (tomllib if client=="codex" else json).loads(config)
            self.assertIn("run.sh",str(obj))
            self.assertNotIn("KEY",config)

    def test_update_interruption(self):
        import updater
        import core
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            root = Path(d)
            core.atomic_json(root/"active.json",{"current":"v1"})
            with patch("os.replace",side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    updater.activate(root,"v2","v1")
            self.assertEqual(json.loads((root/"active.json").read_text()),{"current":"v1"})

    def test_archive(self):
        import updater
        with self.assertRaises(ValueError):
            updater.member("../escape")
