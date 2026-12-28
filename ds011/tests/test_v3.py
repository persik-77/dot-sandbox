import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from ds011 import context, retrieval, fixbench


class Retrieval(unittest.TestCase):
    def test_digest_and_atomic_budget(self):
        with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as stack:
            base=Path(d)
            repo=base/'src'; repo.mkdir()
            f=repo/'lookup.py';f.write_text('def pineapple(): return 123')
            index=context.RepoIndex(repo,base/'db');stack.callback(index.close)
            index.sync(); original=f.stat()
            cp=context.Checkpoints(base/'record')
            m=[dict(role='user',content='find pineapple symbol')]
            out, info=retrieval.prepare(index,m,fixbench.measure,enabled=True,checkpoint=cp)
            self.assertIn('return 123',out[-1]['content'])
            self.assertEqual(cp.latest()['messages'],m)
            self.assertLessEqual(info['final'],45000)
            f.write_text('def pineapple(): return 456')
            os.utime(f,ns=(original.st_atime_ns,original.st_mtime_ns))
            self.assertEqual(retrieval.rank(index,'pineapple')[0],[])
            index.sync()
            self.assertIn('456',retrieval.rank(index,'pineapple')[0][0]['text'])
            f.unlink()
            self.assertEqual(retrieval.rank(index,'pineapple')[0],[])


@unittest.skipUnless(os.name=='posix','Linux local queue')
class Owner(unittest.TestCase):
    def test_lease_only_reduces_and_refuses_stale_memory(self):
        from ds011 import panel_control as pc
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            task=pc.release.command('start',state_root=root,project='alpha',goal='Fix addition in sums.py.')['task_id']
            with pc.closing(pc.memory.Store(root/'notes',create=True)) as db:
                project=db.project(root)
                entry=db.add(project,'requirement','Retain the public API',source='owner')
                key='k'*32
                lease=pc.Lease(root,'alpha',key,notes=(root/'notes',project))
                doc=dict(task=task,action='forget',entry=entry,version=1)
                self.assertEqual(lease.request(key,dict(doc,action='inspect'))['entries'][0]['id'],entry)
                token=lease.request(key,doc)['ticket']
                db.update(project,entry,'Keep compatibility',expected_version=1)
                with self.assertRaises(ValueError):lease.request(key,dict(doc,confirm=token))
                with self.assertRaises(ValueError):lease.request(key,doc)
                doc['version']=lease.request(key,dict(doc,action='inspect'))['entries'][0]['version']
                lease.request(key,dict(doc,confirm=lease.request(key,doc)['ticket']))
                self.assertIsNone(db.get(project,entry))
                doc=dict(task=task,action='restrict')
                lease.request(key,dict(doc,confirm=lease.request(key,doc)['ticket']))
                with self.assertRaises(PermissionError):lease.request(key,dict(task=task,action='cancel'))
                self.assertEqual(lease.remaining,1)

    def test_real_queue_fences(self):
        from ds011 import panel_control as pc
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            task=pc.release.command('start',state_root=root,project='alpha',goal='Fix addition in sums.py.')['task_id']
            key='k'*32
            lease=pc.Lease(root,'alpha',key)
            doc=dict(task=task,action='pause')
            with self.assertRaises(PermissionError):lease.request('bad',doc)
            with self.assertRaises(ValueError):pc.Lease(root,'beta',key).request(key,doc)
            with self.assertRaises(PermissionError):lease.request(key,dict(doc,action='run'))
            token=lease.request(key,doc)['ticket']
            confirm=dict(doc,confirm=token)
            self.assertEqual(lease.request(key,confirm)['state'],'PAUSED')
            with self.assertRaises(ValueError):lease.request(key,confirm)
            doc['action']='resume'
            token=lease.request(key,doc)['ticket']
            pc.release.command('cancel',state_root=root,task_id=task)
            with self.assertRaises((ValueError,PermissionError)):lease.request(key,dict(doc,confirm=token))
            doc['action']='revoke'
            lease.request(key,dict(doc,confirm=lease.request(key,doc)['ticket']))
            with self.assertRaises(PermissionError):lease.request(key,doc)
