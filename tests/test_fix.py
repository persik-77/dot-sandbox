import os, sys, tempfile, subprocess, unittest, ctypes
from unittest.mock import patch, Mock
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'provider'))

class Repairs(unittest.TestCase):
    def test_job_denied(self):
        import document_worker as d
        kernel=Mock()
        kernel.AssignProcessToJobObject.return_value=0
        with patch.object(ctypes,'WinDLL',return_value=kernel,create=True), patch.object(ctypes,'get_last_error',return_value=5,create=True), patch.object(os,'name','nt'), patch.object(sys,'platform','win32'):
            with self.assertRaisesRegex(OSError,'assignment refused'):d._limits('txt')

    def test_taskkill(self):
        import ntboot
        def system(buf,size):
            buf.value='C:/Windows/System32'
            return len(buf.value)
        with patch.object(ctypes,'windll',SimpleNamespace(kernel32=SimpleNamespace(GetSystemDirectoryW=system)),create=True), patch.object(subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
            ntboot.stop_tree(241)
            self.assertEqual(run.call_args.args[0],['C:/Windows/System32/taskkill.exe','/F','/T','/PID','241'])

    def test_windows_lease(self):
        import browser_attach
        import windows  # noqa: F401 - parent of the patched module
        fake=Mock()
        with patch.dict(sys.modules,{'windows.attach':fake}),patch.object(sys,'platform','win32'):
            self.assertIs(browser_attach.Lease('/stub'),fake.Lease.return_value)

    def test_unlock_existing(self):
        from macos.keychain import ensure_login, login_path
        with tempfile.TemporaryDirectory() as d:
            p=login_path(d);p.parent.mkdir(parents=True);p.touch()
            lib=Mock(); flags=iter((0,1))
            def opened(path,ptr):ptr._obj.value=42;return 0
            def status(ref,ptr):ptr._obj.value=next(flags);return 0
            lib.SecKeychainOpen.side_effect=opened
            lib.SecKeychainGetStatus.side_effect=status
            lib.SecKeychainUnlock.return_value=0
            with patch.object(ctypes,'CDLL',return_value=lib):
                self.assertEqual(ensure_login(d),p)
            lib.SecKeychainCreate.assert_not_called()
            lib.SecKeychainUnlock.assert_called_once()
            lib.CFRelease.assert_called_once()

    @unittest.skipUnless(sys.platform=='win32','native Windows reparse points')
    def test_no_follow(self):
        import ntboot
        ntboot.boot()
        import provider_api
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); private=root/'private';ntboot.private_dir(private)
            target=root/'external';target.write_bytes(b'q'*48)
            link=private/'link';link.symlink_to(target)
            with self.assertRaises((ValueError,OSError)):provider_api.private_key(link)
            alias=root/'parent';alias.symlink_to(root,target_is_directory=True)
            with self.assertRaises(OSError):os.open(alias/'external',os.O_RDONLY|os.O_NOFOLLOW)

    def test_keychain_link(self):
        from macos.keychain import ensure_login, login_path
        with tempfile.TemporaryDirectory() as d:
            p=login_path(d);p.parent.mkdir(parents=True);p.symlink_to(__file__)
            with self.assertRaises(RuntimeError):ensure_login(d)

    def test_darwin_unenforced_limit(self):
        import media_input_mp4 as m, resource, mmap
        with patch.object(sys,'platform','darwin'),patch.object(subprocess,'run') as run:
            def check(cmd,**kw):
                with patch.object(sys,'argv',['-c','256','/test/tool']), patch.object(resource,'setrlimit'), patch.object(mmap,'mmap') as alloc, patch.object(os,'execv') as start:
                    with self.assertRaises(SystemExit):exec(cmd[cmd.index('-c')+1],{})
                    alloc.assert_called_once()
                    start.assert_not_called()
                raise subprocess.CalledProcessError(1,cmd)
            run.side_effect=check
            with patch.object(os.path,'isfile',return_value=True),patch.object(os,'access',return_value=True):
                with self.assertRaises(m.VisionError):m._run(b'clip','ffmpeg',[],256)

    def test_windows_profile_switches(self):
        import ast
        def load(file, name, env):
            tree=ast.parse((ROOT/'windows'/file).read_text())
            tree.body=[node for node in tree.body if getattr(node,'name',None)==name]
            exec(compile(tree,file,'exec'),env)
            return env[name]
        verify=load('attach.py','matches_profile',{'re':__import__('re')})
        good=['--user-data-dir=C:/one']
        self.assertTrue(verify(good,'C:/one'))
        for extra in ('-user-data-dir=X','/USER-DATA-DIR=X','--user-data-dir=X','--'):
            self.assertFalse(verify(good+[extra],'C:/one'))
        runner=Mock();runner.run.return_value.returncode=1
        get=load('win_os.py','process_command_line',{'subprocess':runner,'_powershell':lambda:'C:/System/powershell.exe'})
        get(18)
        self.assertEqual(runner.run.call_args.args[0][0],'C:/System/powershell.exe')

    def test_darwin_fd(self):
        import media_input_mp4 as m
        with patch.object(sys,'platform','darwin'),patch.object(subprocess,'run') as run:
            def check(cmd,**kw):
                self.assertIn('/dev/fd/0',cmd);self.assertIn('/dev/fd/1',cmd)
                self.assertNotIn('/usr/bin/prlimit',cmd)
                self.assertEqual(kw['stdin'].read(),b'clip');kw['stdout'].write(b'OK');kw['stdout'].flush()
            run.side_effect=check
            with patch.object(os.path,'isfile',return_value=True),patch.object(os,'access',return_value=True):
                self.assertEqual(m._run(b'clip','ffmpeg',['/proc/self/fd/1'],256),b'OK')
