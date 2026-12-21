import json
from pathlib import Path
import tempfile
import unittest
from native_mcp074.local_client import SERVER, execute
from native_mcp074.private_relay import RelayPeerError, RelayInterrupted
from native_mcp074.workspace import digest, receipt
from smoke import SOURCE, TEST

class RealPipe(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[1]/'native_mcp074'/'.tmp'
        root.mkdir(exist_ok=True)
        folder=tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        work=Path(folder.name)/'project';work.mkdir()
        state=Path(folder.name)/'state';state.mkdir(mode=0o700)
        files={'sums.py':SOURCE,'test_sums.py':TEST}
        for path,text in files.items():(work/path).write_text(text)
        grant=dict(task='trial',recipient='dot1',prompt='Repair sum.',checks=['unittest'],editable=['sums.py'],files={p:digest(t.encode()) for p,t in files.items()})
        tmp=state/'trial.tmp';tmp.write_text(json.dumps(grant));self.assertEqual(json.loads(tmp.read_bytes()),grant);tmp.replace(state/'trial.json')
        self.args=[work,state,'trial','dot1',digest(SERVER.read_bytes())]

    def test_return_and_replay(self):
        def fix(prompt,call):
            doc=call('read_file',path='sums.py')
            self.assertEqual(call('run_check',check='unittest',operation_id='red')['exit_code'],1)
            call('edit_file',operation_id='edit',path='sums.py',sha256=doc['sha256'],before='a - b',after='a + b')
            self.assertEqual(call('run_check',check='unittest',operation_id='green')['exit_code'],0)
            return 'Ready for review.'
        result=execute(*self.args,fix)
        self.assertIn('a + b',result['diff'])
        self.assertEqual(result,receipt(self.args[1],'trial','dot1'))
        self.assertEqual((self.args[0]/'sums.py').read_text(),SOURCE)
        with self.assertRaises(RelayInterrupted):execute(*self.args,fix)

    def test_peer_and_recipient(self):
        with self.assertRaises(RelayPeerError):execute(*self.args[:4],'wrong',lambda *_:'fail')
        self.args[3]='dot4'
        with self.assertRaises(ValueError):execute(*self.args,lambda *_:'fail')
        self.assertFalse((self.args[1]/'trial.claim').exists())

    def test_interruption(self):
        with self.assertRaises(RelayInterrupted):execute(*self.args,lambda p,c:c('read_file',path='outside.py'))
        self.assertTrue((self.args[1]/'trial.claim').is_file())
        self.assertFalse((self.args[1]/'trial.done').exists())
