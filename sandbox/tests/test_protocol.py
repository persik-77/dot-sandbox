import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from sandbox import context, retrieval, fixbench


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
        from sandbox import panel_control as pc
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

    def test_owner_editor_and_grant_reduction(self):
        from sandbox import panel_control as pc
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve(); key='k'*32
            task=pc.release.command('start',state_root=root,project='alpha',goal='Fix rounding.')['task_id']
            with pc.closing(pc.memory.Store(root/'notes',create=True)) as db:
                project=db.project(root)
                lease=pc.Lease(root,'alpha',key,notes=(root/'notes',project))
                def ask(**values):return lease.request(key,dict(task=task,**values))
                def apply(**values):return ask(**values,confirm=ask(**values)['ticket'])
                add=dict(action='create',kind='constraint',body='Round up')
                ticket=ask(**add)['ticket']
                self.assertEqual(db.list(project),[])
                with self.assertRaises(ValueError):ask(**dict(add,body='Round down'),confirm=ticket)
                with self.assertRaises(ValueError):ask(**add,confirm=ticket)
                ident=apply(**add)['entry']
                self.assertEqual(db.get(project,ident)['source'],'owner')
                edit=dict(action='edit',entry=ident,version=1,body='Nearest even')
                apply(**edit)
                self.assertEqual(db.search(project,'nearest')[0]['version'],2)
                self.assertFalse(db.search(project,'Round'))
                with self.assertRaises(ValueError):ask(**edit)
                private=db.add(project,'fact','not visible',scope='task:hidden')
                checked=db.add(project,'checkpoint','verified record',source='check',confidence='verified')
                for target in (private,checked):
                    with self.assertRaises((ValueError,PermissionError)):ask(**dict(edit,entry=target))
                for num in range(32):db.add(project,'fact','Marker '+str(num),source='owner')
                self.assertEqual(ask(action='inspect',query='Marker 31')['total'],1)
                self.assertEqual(len(ask(action='inspect',offset=30)['entries']),4)
                with self.assertRaises((PermissionError,ValueError)):ask(action='restrict',allow=['run'],limit=1)
                with self.assertRaises((PermissionError,ValueError)):ask(action='restrict',allow=['pause'],limit=22)
                apply(action='restrict',allow=['pause','forget'],limit=2)
                self.assertEqual(ask(action='inspect')['remaining'],2)
                for denied in [add,dict(edit,version=2),dict(action='restrict',allow=['edit'],limit=1)]:
                    with self.assertRaises(PermissionError):ask(**denied)
                apply(action='forget',entry=ident,version=2)
                self.assertIsNone(db.get(project,ident))
                self.assertEqual([x[0] for x in db.db.execute('SELECT action FROM panel_history')],['create','edit','forget'])
                apply(action='revoke')
                with self.assertRaises(PermissionError):ask(action='inspect')

    def test_real_queue_fences(self):
        from sandbox import panel_control as pc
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
