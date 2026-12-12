import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import checkpoints
import policy
import updater
import verify


class Boundary(unittest.TestCase):
    def test_checkpoint_output_link(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder)
            (root/'output').symlink_to(root/'absent')
            with self.assertRaises(ValueError):
                checkpoints.collect(root/'output',notes=True)

    def test_restore_parent_alias(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path=Path(folder)
            task=path/'original'
            task.mkdir()
            (path/'alias').symlink_to(task)
            with patch('checkpoints.resume',return_value=(task/'workspace',{},task,{})):
                with self.assertRaisesRegex(ValueError,'separate'):
                    checkpoints.restore(task,'safe',path/'alias'/'overlap')

    def test_missing_or_damaged_task(self):
        import storage, results, dot, time
        from core import private, locked
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder)
            task=private(private(root/'tasks')/'practice-123456abcdef')
            work=private(task/'workspace')
            (work/'file').write_bytes(b'a'*8192)
            cp=private(task/'checkpoints')
            with locked(cp/'.lock'):
                pass
            def cleanup():
                return storage.task_action(root,task,time.time(),True,'tasks')
            with patch.object(dot,'protected_workspace',return_value=work),patch.object(storage,'idle'), \
                 patch.object(storage,'pack',return_value=b'from workspace'),patch.object(storage,'compress') as compress:
                with self.assertRaises(ValueError):
                    cleanup()
                private(task/'result-1')
                receipt=dict(schema=2,scopes={},test_exit=0,workspace_sha256='different',verifier_sha256=dot.verifier_digest())
                with patch.object(results,'receipt',return_value=(receipt,b'',b'')):
                    with self.assertRaisesRegex(ValueError,'Unexported'):
                        cleanup()
                    receipt['workspace_sha256']=storage.digest(b'from workspace')
                    with locked(cp/'.lock'),self.assertRaises(BlockingIOError):
                        cleanup()
                    compress.assert_not_called()
                    self.assertGreater(cleanup(),0)
                    compress.assert_called_once()

    def test_diff_marker(self):
        with self.assertRaises(ValueError):
            policy.patch_scan(b'@@ -1 +1 @@\n+PASSWORD = "' + b"x"*14 + b'"')

    def test_checkpoint_link(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            root = Path(d)
            (root/"x").symlink_to(root)
            with self.assertRaises(ValueError):
                checkpoints.collect(root)

    def test_archive_link(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            info=zipfile.ZipInfo("member")
            info.external_attr=0o120777 << 16
            z.writestr(info,"outside")
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            with self.assertRaises(ValueError):
                updater.extract(buf.getvalue(),Path(folder))

    def test_timeout(self):
        import subprocess
        def fail(cmd):
            raise subprocess.TimeoutExpired(cmd, 3)
        self.assertIsNone(verify.run("check",fail)["exit"])

    def test_scoped_plan(self):
        checks = verify.plan(["a.py"],["test_benchmark.py","integration/test_it.py"],"python -m unittest")
        self.assertTrue({"dependencies","types","performance","integration","unit","lint","syntax"} <= set(checks))

    def test_missing_signature_fails(self):
        self.assertRaises(ValueError,updater.member,"/absolute")
