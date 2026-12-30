import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


class Lifecycle(unittest.TestCase):
    def test_operator_channel(self):
        import lifecycle, socket, os, threading
        from unittest.mock import patch
        task=Path('/not-opened')
        client,server=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        with client,server,patch('lifecycle.save') as save,patch.object(lifecycle.Activity,'changed') as changed:
            self.assertEqual(lifecycle.peer_uid(client),os.getuid())
            listener=threading.Thread(target=lifecycle.observe_stream,args=(task,server,os.getuid()))
            listener.start()
            activity=lifecycle.Activity(task,client)
            activity.before({'method':'tools/call','id':42,'params':{'name':'exec_command','arguments':{'text':'x'*3000}}})
            save.assert_called_once_with(task,'before')
            activity.after({'id':41,'result':{}})
            changed.assert_not_called()
            activity.after({'id':42,'result':{}})
            changed.assert_called_once()
            client.close()
            listener.join(3)
            self.assertFalse(listener.is_alive())
            save.assert_called_with(task,'disconnect')
        client,server=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        with client,server,patch('lifecycle.save') as save:
            with self.assertRaises(PermissionError):
                lifecycle.observe_stream(task,server,os.getuid()+1)
            save.assert_not_called()
            client.send(b'Bextra')
            with self.assertRaises(ValueError):
                lifecycle.observe_stream(task,server,os.getuid())
            self.assertNotIn('before',[c.args[1] for c in save.call_args_list])

    def test_cleanup_lock_and_admin_boundary(self):
        import storage, tempfile, os
        from core import private
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            task=private(private(Path(folder)/'tasks')/'practice-123456abcdef')
            work=private(task/'workspace')
            with storage.workspace_lease(work),self.assertRaises(BlockingIOError):
                with storage.exclusive(work):
                    self.fail('Writer was not excluded')
            with storage.exclusive(work),self.assertRaises(BlockingIOError):
                with storage.workspace_lease(work):
                    self.fail('Cleanup was not excluded')
            with self.assertRaises((ValueError,PermissionError)):
                with storage.pinned(task,os.getuid()):
                    self.fail('Unprotected task accepted')

    def test_archive_fixture(self):
        import storage, tempfile, os, gzip
        from unittest.mock import patch
        uid=os.getuid()
        pack,unpack,read,record=storage.pack,storage.unpack,storage.bounded_read,storage.read_record
        def fixture_file(path,limit,**kwargs):
            return read(path,limit,owner=uid,private_file=True)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as d, \
             patch.object(storage,'pack',side_effect=lambda p,owner=uid:pack(p,uid)), \
             patch.object(storage,'unpack',side_effect=lambda raw,p:unpack(raw,p,uid)), \
             patch.object(storage,'read_record',side_effect=lambda p:record(p,uid)), \
             patch.object(storage,'bounded_read',side_effect=fixture_file),patch.object(storage,'idle') as idle:
            for interrupted in [True,False]:
                task=Path(d)/str(interrupted)
                work=task/'workspace'
                work.mkdir(parents=True)
                (work/'file').write_bytes(b'a'*8192)
                raw=pack(work,uid)
                if interrupted:
                    idle.side_effect=ValueError('session')
                    with self.assertRaisesRegex(ValueError,'session'):
                        storage.compress(task,raw,gzip.compress(raw))
                    self.assertEqual(raw,pack(work,uid))
                else:
                    idle.side_effect=None
                    storage.compress(task,raw,gzip.compress(raw))
                    self.assertFalse(work.exists())
                    unpack(storage.archived(task),work,uid)
                    self.assertEqual(raw,pack(work,uid))
                    (task/'workspace.tar.gz').write_bytes(b'changed')
                    with self.assertRaises(ValueError):
                        storage.archived(task)

    def test_pinned_archive_fsync(self):
        import dot, storage, tempfile, os, gzip
        from unittest.mock import patch
        uid=os.getuid()
        pack,unpack,read=storage.pack,storage.unpack,storage.bounded_read
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            fd=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                task=Path('/proc/self/fd')/str(fd)
                work=task/'workspace'
                work.mkdir()
                (work/'file').write_bytes(b'a'*8192)
                raw=pack(work,uid)
                with patch.object(dot,'_pinned_task',task),patch.object(storage,'idle'), \
                     patch.object(storage,'pack',side_effect=lambda p,owner=uid:pack(p,uid)), \
                     patch.object(storage,'unpack',side_effect=lambda data,p:unpack(data,p,uid)), \
                     patch.object(storage,'bounded_read',side_effect=lambda p,n,**kw:read(p,n,owner=uid,private_file=True)), \
                     patch('os.fsync',wraps=os.fsync) as sync:
                    storage.compress(task,raw,gzip.compress(raw))
                    sync.assert_any_call(fd)
                    self.assertFalse(work.exists())
                    # Stand in for root ownership only on the pinned fixture directory.
                    from types import SimpleNamespace
                    original_stat=Path.stat
                    def fixture_stat(p,*args,**kwargs):
                        st=original_stat(p,*args,**kwargs)
                        return SimpleNamespace(st_uid=0,st_mode=st.st_mode) if p is task else st
                    sync.reset_mock()
                    with patch.object(Path,'stat',fixture_stat):
                        storage.recover(task)
                    sync.assert_any_call(fd)
                    self.assertEqual(pack(work,uid),raw)
                    self.assertTrue(os.path.samestat(os.fstat(fd),Path(folder).stat()))
                    with self.assertRaises(OSError):
                        storage.sync_task(Path(str(task)))
            finally:
                os.close(fd)

    def test_lossless(self):
        import storage, tempfile, os
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as d:
            path=Path(d)/'workspace'
            path.mkdir(mode=0o700)
            (path/'nested').mkdir()
            file=path/'nested'/'tool'
            file.write_bytes(b'hello'*4096)
            file.chmod(0o711)
            uid=os.getuid()
            raw=storage.pack(path,uid)
            dest=path.parent/'restored'
            storage.unpack(raw,dest,uid)
            self.assertEqual(raw,storage.pack(dest,uid))
            file.write_bytes(b'new')
            self.assertNotEqual(raw,storage.pack(path,uid))
            with self.assertRaises(ValueError):
                storage.pack(path,uid+1)
            os.link(file,path/'alias')
            with self.assertRaises(ValueError):
                storage.pack(path,uid)

    def test_image_selection(self):
        import storage, tempfile, os, json
        from core import private, atomic_json, locked
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as d:
            root=Path(d)
            key='a'*64
            image='sha256:'+'1'*64
            tag='dot-sandbox:env-'+key
            receipt=private(root/'images')/(key+'.json')
            atomic_json(receipt,dict(key=key,id=image))
            os.utime(receipt,(1,1))
            info=dict(Id=image,RepoTags=[tag],RepoDigests=[],Size=8000,Config=dict(Labels={'io.dot-sandbox.key':key}))
            removed=[]
            def daemon(*args):
                if args[:2]==('image','inspect'):
                    return json.dumps([info])
                if args[:2]==('image','rm'):
                    removed.append(args)
                    return ''
                self.assertEqual(args[0],'ps')
                return ''
            with patch.dict(os.environ,XDG_CONFIG_HOME=d),patch.object(storage,'docker',daemon):
                def status(apply=False):
                    return storage.candidates(root,30,'images/'+key if apply else None)[0]['status']
                self.assertEqual(status(),'eligible')
                state=private(root/'dot-sandbox')
                with locked(state/'connect.lock'):
                    self.assertEqual(status(),'skip')
                active=state/'active.json'
                atomic_json(active,{})
                self.assertEqual(status(True),'skip')
                active.unlink()
                with patch.object(storage,'docker',side_effect=lambda *args: 'f'*64 if args[0]=='ps' else '[]' if args[0]=='inspect' else daemon(*args)):
                    self.assertEqual(status(),'skip')
                ref=private(root/'projects')/'example.json'
                atomic_json(ref,dict(image=image))
                self.assertEqual(status(True),'skip')
                ref.unlink()
                info['RepoTags'].append('other')
                self.assertEqual(status(True),'skip')
                info['RepoTags'].pop()
                self.assertFalse(removed)
                self.assertEqual(status(True),'applied')
                self.assertEqual(removed,[('image','rm','--no-prune',image)])
                self.assertFalse(receipt.exists())

    def test_activity(self):
        from lifecycle import reason
        self.assertIsNone(reason(0,400))
        self.assertEqual(reason(1,400),"interval")
        self.assertEqual(reason(6,1),"files")

    def test_comparison(self):
        import results
        self.assertEqual(len(results.comparison([{}, {}, {}])["variants"]),3)
        with self.assertRaises(ValueError):
            results.comparison([{}, {}, {"check":"changed"}])

    def test_terminal(self):
        import dashboard
        self.assertNotIn(chr(27), dashboard.safe("a"+chr(27)+"b"))

    def test_storage_symlink(self):
        import storage
        import tempfile
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as d:
            p = Path(d)
            (p/"file").write_bytes(b"1234")
            (p/"link").symlink_to(p)
            self.assertEqual(storage.size(p),4)


def disposable_operator_fixture(uid):
    """Explicit host-only UID transition drill. Never run as part of discovery."""
    import os, pwd, subprocess as sp, tempfile, time
    from unittest.mock import patch
    import dot, lifecycle, storage
    if not __debug__ or os.getuid()!=0 or uid<=0 or uid==dot.UID:
        raise SystemExit('Run explicitly as a disposable administrator with a separate non-root operator UID')
    gid=pwd.getpwuid(uid).pw_gid
    if not gid:
        raise SystemExit('A non-root private primary group is required')
    code=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='dot-operator-') as tmp:
        state=Path(tmp)/'state'
        tasks=state/'tasks'
        for folder in (state,tasks):
            folder.mkdir(mode=0o700)
            os.chown(folder,uid,gid)
        os.chown(tmp,uid,gid)
        task=tasks/'practice-123456abcdef'
        body=b'#'+b'x'*8192+b'\n'
        dot.stage(task,[(Path('app.py'),body,False)],'a'*40,'Fixture','python -m pytest /checks',
                  operator_gid=gid,checks=[(Path('test_app.py'),b'def test_ok(): pass\n',False)],
                  scopes={'editable':['app.py'],'new':[]})
        work=task/'workspace'
        cli=[sys.executable,'-IB',str(code/'dot.py')]
        args=['--admin-task',str(task),'--operator-uid',str(uid),'--config-home',tmp,'--days','1']
        with sp.Popen([*cli,'observe',str(task),'--operator-uid',str(uid)],cwd=tmp,
                      env=dict(os.environ,DOT_CHECKPOINT_FILES='1'),stdout=sp.PIPE,text=True) as observer:
            try:
                assert 'ready' in observer.stdout.readline()
                try:
                    with storage.pinned(task,uid):
                        raise AssertionError('Observer did not exclude cleanup')
                except BlockingIOError:
                    pass
                (work/'app.py').write_bytes(body+b'# edit\n')
                echo="import sys,json; req=json.loads(sys.stdin.readline()); print(json.dumps(dict(id=req['id'],result={})))"
                event={'id':1,'method':'tools/call','params':{'name':'apply_patch','arguments':{'changes':[{}]*5}}}
                import json
                relay=sp.run([sys.executable,'-IB',str(code/'wire_meter.py'),str(state/'metrics.json'),
                              sys.executable,'-IB','-c',echo,str(work)],cwd=tmp,input=json.dumps(event)+'\n',
                             user=uid,group=gid,extra_groups=[],capture_output=True,text=True,timeout=20,check=True)
                assert json.loads(relay.stdout)['id']==1
                assert observer.wait(timeout=15)==0
            finally:
                if observer.poll() is None:
                    observer.terminate()
        labels=[row['name'] for row in lifecycle.history(task)]
        for suffix in ('before','files','disconnect'):
            assert any(n.endswith('-'+suffix) for n in labels),labels
        (work/'app.py').write_bytes(body)
        def runner(path,cmd,**kwargs):
            return sp.CompletedProcess([],0,b'' if path==work else b'test_app.py::test_ok PASSED\n1 passed\n',b'')
        with patch.object(dot,'image_id',return_value='fixture'),patch.object(dot,'docker',side_effect=runner):
            assert dot.export(task)==0
        result=next(task.glob('result-*'))
        old=time.time()-172800
        os.utime(result,(old,old))
        def daemon(*argv):
            assert argv==('ps','-aq','--no-trunc')
            return ''
        with patch.object(storage,'docker',side_effect=daemon):
            assert storage.main('clean',args+['--dry-run'])==0
            assert storage.main('clean',args+['--apply','--resource','tasks/'+task.name])==0
            assert not work.exists() and (result/'result.json').is_file()
            storage.main('clean',args+['--recover',task.name])
            assert (work/'app.py').read_bytes()==body and work.stat().st_uid==dot.UID
        print('Disposable UID transition, observer, archive and recovery OK')


if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--disposable-operator':
        disposable_operator_fixture(int(sys.argv[2]))
    else:
        unittest.main()
