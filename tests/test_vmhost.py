"""VM adapter: transfers, routing and a full task through a same-host guest."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vmhost import VMError, cli, features, guest, tasks, transfer


class Local:
    """Same-host stand-in for a VM. Linux only."""
    help = 'local'

    def argv(self, command, *, root=False, tty=False):
        path = os.path.dirname(sys.executable) + os.pathsep + os.environ['PATH']
        command = ['env', 'PATH=' + path, *command]
        return ['sudo', '-n', *command] if root else command


class Transfer(unittest.TestCase):
    def test_roundtrip_keeps_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'out'
            transfer.unpack(transfer.pack([('a/б c.txt', b'x\r\n\0', False)]), out)
            self.assertEqual((out / 'a/б c.txt').read_bytes(), b'x\r\n\0')

    def test_unsafe_names(self):
        for name in ('', '/a', '../a', 'a/../b', 'a//b', './a', 'C:x', 'a\\b', 'NUL.txt', 'a.', 'a ', 'a:b', 'a\n'):
            with self.subTest(name=name), self.assertRaises(VMError):
                transfer.relative(name)

    def test_case_collisions(self):
        with self.assertRaises(VMError):
            transfer.pack([('a', b'', False), ('A', b'', False)])

    def test_guest_links_refused(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as archive:
                info = tarfile.TarInfo('x')
                info.type, info.linkname = kind, '/etc/passwd'
                archive.addfile(info)
            with tempfile.TemporaryDirectory() as folder, self.assertRaises(VMError):
                transfer.unpack(stream.getvalue(), Path(folder) / 'out')


class Routing(unittest.TestCase):
    def test_unknown_is_refused(self):
        with self.assertRaises(VMError):
            features.route('sandbox', 'plan9')
        with self.assertRaises(VMError):
            features.require_guest('watcher', 'macos')

    def test_missing_vm_is_clear(self):
        class Missing:
            help = 'Install the VM first'
            def argv(self, command, **options):
                return ['/nonexistent-vm-tool']
        with self.assertRaisesRegex(VMError, 'Install the VM first'):
            guest.Guest(Missing()).run(['true'])

    def test_checkout_excludes_local_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('dot.py', '.env', '.env.local'):
                (root / name).write_text('x')
            self.assertEqual([n for n, _, _ in guest.checkout(root)], ['dot.py'])


@unittest.skipUnless(sys.platform == 'linux', 'Linux stand-in guest')
class Command(unittest.TestCase):
    def test_arguments_bytes_and_exit_code(self):
        values = ['a b', '"q"', "it's", '$HOME', 'д', '', '\\', '*', 'a\nb']
        code = 'import json,sys;sys.stdout.buffer.write(json.dumps(sys.argv[1:]).encode()+sys.stdin.buffer.read());sys.exit(7)'
        result = guest.Guest(Local()).run(['python3', '-c', code, *values], data=b'\0\r\n\xff', check=False)
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, json.dumps(values).encode() + b'\0\r\n\xff')


class Selected(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name) / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')

    def git(self, *args):
        sp.run(['git', '-C', str(self.repo), '-c', 'user.name=x', '-c', 'user.email=fixture@example.invalid',
                *args], check=True, capture_output=True)

    def test_secrets_stop_before_the_vm(self):
        (self.repo / 'app.py').write_text('key = "' + 'ghp_' + 'a1B2' * 9 + '"\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        vm = mock.Mock()
        with self.assertRaises(VMError) as caught:
            tasks.prepare(vm, self.repo, self.repo / 'task', include=['app.py'], task='x', check='true')
        self.assertEqual(caught.exception.code, 'secret')
        self.assertEqual(vm.mock_calls, [])

    def test_partial_clone_does_not_fetch(self):
        (self.repo / 'app.py').write_text('x = 1\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.git('config', 'uploadpack.allowFilter', 'true')
        clone = self.repo.with_name('clone')
        sp.run(['git', 'clone', '-q', '--no-checkout', '--filter=blob:none', self.repo.as_uri(), str(clone)],
               check=True, capture_output=True)
        with self.assertRaises(VMError):
            tasks.selected(clone, 'HEAD', ['app.py'])
        sp.run(['git', '-C', str(clone), 'show', 'HEAD:app.py'], check=True, capture_output=True)
        self.assertEqual(tasks.selected(clone, 'HEAD', ['app.py'])[1], [('app.py', b'x = 1\n', False)])


@unittest.skipUnless(os.name == 'nt', 'needs cmd.exe')
class Launcher(unittest.TestCase):
    def test_exit_code(self):
        env = {k: v for k, v in os.environ.items() if k.upper() != 'ERRORLEVEL'}
        code = sp.run(['cmd', '/d', '/c', str(ROOT / 'dot-sandbox.cmd'), 'vm', 'no-such-command'],
                      capture_output=True, env=env).returncode
        self.assertEqual(code, 2)


def can_run_tasks():
    try:
        return (sys.platform == 'linux' and shutil.which('docker') is not None
                and sp.run(['sudo', '-n', 'docker', 'image', 'inspect', 'dot-sandbox:local'],
                           capture_output=True).returncode == 0)
    except OSError:
        return False


@unittest.skipUnless(can_run_tasks(), 'needs passwordless sudo and dot-sandbox:local')
class Task(unittest.TestCase):
    def test_prepare_edit_export_remove(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, target = Path(folder) / 'repo', Path(folder) / 'task'
            shutil.copytree(ROOT / 'examples/demo', repo)
            (repo / '-notes.md').write_text('notes')
            (repo / 'private.txt').write_text('not selected')
            git = ['git', '-C', str(repo), '-c', 'user.name=x', '-c', 'user.email=fixture@example.invalid']
            for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'base']):
                sp.run(git + args, check=True)
            vm = guest.Guest(Local())
            self.assertEqual(cli.main(['prepare', str(repo), str(target), '--include', 'sums.py', '--include=-notes.md',
                                       '--check-include', 'test_sums.py', '--task', 'Fix "sums" $now',
                                       '--check', 'PYTHONPATH=. python -B -m unittest discover -s /checks -v'],
                                      name='macos', guest=vm), 0)
            work = tasks.load(target)[0] + '/workspace'
            names = vm.run(['find', os.path.dirname(os.path.dirname(work)), '-name', 'private.txt'], root=True)
            self.assertEqual(names.stdout, b'')
            _, code, _ = tasks.export(vm, target)
            self.assertNotEqual(code, 0)
            vm.run(['tee', work + '/sums.py'], data=b'def total(a, b):\n    return a + b\n', root=True)
            out, code, text = tasks.export(vm, target)
            self.assertEqual(code, 0, text)
            sp.run(git + ['apply', '--check', str(out / 'changes.patch')], check=True)
            receipt = json.loads((out / 'result.json').read_text())
            head = sp.run(git + ['rev-parse', 'HEAD'], capture_output=True, check=True).stdout.decode().strip()
            self.assertEqual((receipt['test_exit'], receipt['source_commit']), (0, head))
            tasks.remove(vm, target)
            self.assertTrue((out / 'changes.patch').is_file())


if __name__ == '__main__':
    unittest.main()
