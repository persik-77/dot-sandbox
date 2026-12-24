"""WSL2 command building, and Autopilot, MCP and MP4 through a same-host guest."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_vmhost import Local, can_run_tasks
from vmhost import VMError, cli, guest, lima, setup, workers, wsl


class Wsl(unittest.TestCase):
    def listed(self, text, encoding='utf-16-le', code=0):
        result = sp.CompletedProcess([], code, text.encode(encoding), b'')
        return mock.patch('vmhost.wsl.sp.run', return_value=result)

    def test_versions(self):
        head = '  NAME            STATE           VERSION\r\n'
        for encoding in ('utf-16-le', 'utf-8'):
            with self.listed(head + '* DotSandbox      Stopped         2\r\n', encoding):
                self.assertEqual(wsl.Backend().version(), 2)
        with self.listed(head + '* Ubuntu          Running         2\r\n'):
            self.assertIsNone(wsl.Backend().version())
        with self.listed(head + '  DotSandbox      Running         1\r\n'), self.assertRaisesRegex(VMError, 'WSL1'):
            wsl.Backend().check()

    def test_setup_changes_nothing_without_consent(self):
        with mock.patch('vmhost.setup.sp.call') as call, mock.patch('vmhost.wsl.sp.run') as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(setup.run(guest.Guest(wsl.Backend()), yes=False, wsl=True), 2)
        call.assert_not_called()
        run.assert_not_called()


class Lima(unittest.TestCase):
    def test_failed_creation_explains_how_to_start_over(self):
        box = guest.Guest(lima.Backend())
        with mock.patch('vmhost.setup.sp.call', return_value=1), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(box.backend, 'version', side_effect=[None, 1]), \
                self.assertRaisesRegex(VMError, 'limactl delete -f dot-sandbox'):
            setup.run(box, yes=True, wsl=False)

    def check(self, *rows):
        out = '\n'.join(map(json.dumps, rows)).encode()
        with mock.patch('vmhost.lima.sp.run', return_value=sp.CompletedProcess([], 0, out, b'')):
            lima.Backend().check()

    def test_only_a_running_unshared_vm_is_accepted(self):
        good = dict(name='dot-sandbox', status='Running', config=dict(mounts=[]))
        self.check(dict(name='default', status='Running'), good)
        for bad, code in ((dict(good, status='Stopped'), 'stopped'), (dict(good, name='default'), 'missing_vm'),
                          (dict(good, config=dict(mounts=[dict(location='~')])), 'mounts'),
                          (dict(name='dot-sandbox', status='Running'), 'mounts')):
            with self.subTest(code=code), self.assertRaises(VMError) as caught:
                self.check(bad)
            self.assertEqual(caught.exception.code, code)


class Consent(unittest.TestCase):
    def test_links_are_not_copied(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'x').symlink_to('/etc/hostname')
            with self.assertRaises(VMError):
                workers._folder(folder, ['x'])

    def test_autopilot_secrets_stop_before_the_vm(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'app.py').write_text('key = "' + 'ghp_' + 'a1B2' * 9 + '"\n')
            (root / 'plan.json').write_text(json.dumps(dict(source=folder, source_kind='folder', files=['app.py'])))
            vm = mock.Mock()
            with self.assertRaises(VMError) as caught:
                workers.autopilot_start(vm, 'demo', root / 'plan.json', 'goal')
            self.assertEqual((caught.exception.code, vm.mock_calls), ('secret', []))

    def test_existing_create_path_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'source'
            root.mkdir()
            for name in ('app.py', 'taken.py'):
                (root / name).write_text('x = 1\n')
            git = ['git', '-C', str(root), '-c', 'user.name=x', '-c', 'user.email=fixture@example.invalid']
            for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'base']):
                sp.run(git + args, check=True)
            plan = Path(folder) / 'plan.json'
            vm = mock.Mock()
            for kind, present in (('folder', True), ('git', True), ('git', False)):
                if not present:
                    (root / 'taken.py').unlink()
                plan.write_text(json.dumps(dict(source=str(root), source_kind=kind, files=['app.py'],
                                                create=['taken.py'])))
                with self.subTest(kind=kind, present=present), self.assertRaises(VMError) as caught:
                    workers.autopilot_start(vm, 'demo', plan, 'goal')
                self.assertEqual((caught.exception.code, vm.mock_calls), ('exists', []))

    def test_selection_is_bounded_while_reading(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch('vmhost.transfer.LIMIT', 10):
            for name in ('a', 'b'):
                (Path(folder) / name).write_bytes(b'x' * 6)
            self.assertEqual(len(workers._folder(folder, ['a'])), 1)
            with self.assertRaises(VMError):
                workers._folder(folder, ['a', 'b'])

    def test_mcp_marker_cannot_choose_the_server(self):
        with tempfile.TemporaryDirectory() as folder:
            vm = mock.Mock()
            vm.run.return_value.stdout = b'/home/dot\n'
            for source in ('/tmp/evil/' + 'a' * 32, guest.STATE + '/src/../' + 'a' * 32):
                (Path(folder) / workers.MARKER).write_text(json.dumps(dict(schema=1, id='b' * 32, source=source)))
                with self.assertRaises(VMError):
                    workers.mcp_serve(vm, folder)
            vm.attach.assert_not_called()


@unittest.skipUnless(can_run_tasks(), 'needs passwordless sudo and dot-sandbox:local')
class Workers(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        home = mock.patch.dict(os.environ, HOME=str(self.folder / 'home'))
        (self.folder / 'home').mkdir(mode=0o700)
        home.start()
        self.addCleanup(home.stop)
        self.vm = guest.Guest(Local())
        # The test Python can be in a private home, which the locked user cannot read.
        for name, value in (('LOCKED', []), ('PARSER', {})):
            patch = mock.patch.object(workers, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.stdin = b''

    def output(self, *args):
        """attach() writes to the real stdout, so run the CLI's guest command captured."""
        with mock.patch.object(guest.sp, 'call', side_effect=lambda a: self.captured(a)):
            code = cli.main(list(args), name='windows', guest=self.vm)
        return code, self.text

    def captured(self, argv):
        result = sp.run(argv, input=self.stdin, capture_output=True)
        self.text = result.stdout.decode() + result.stderr.decode()
        return result.returncode

    def test_autopilot(self):
        for kind in ('folder', 'git'):
            with self.subTest(kind=kind):
                self.autopilot(kind)

    def autopilot(self, kind):
        source = self.folder / kind
        source.mkdir()
        (source / 'app.py').write_text('print("old")\n')
        git = ['git', '-C', str(source), '-c', 'user.name=x', '-c', 'user.email=fixture@example.invalid']
        if kind == 'git':
            for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'base']):
                sp.run(git + args, check=True)
        plan = dict(source=str(source), source_kind=kind, files=['app.py'], editable=['app.py'],
                    executor=['python', '-c', 'from pathlib import Path; p=Path("app.py"); '
                                              'p.write_text(p.read_text().replace("old","new"))'],
                    regression=True, checks=[dict(id='greeting', argv=['python', 'app.py'], stdout='new\n')])
        config = self.folder / 'plan.json'
        config.write_text(json.dumps(plan))
        exports = Path(workers._home(self.vm, 'autopilot/autopilot/exports'))
        before = set(os.listdir(exports)) if exports.exists() else set()
        code, text = self.output('autopilot', 'start', 'demo-' + kind, '--config', str(config), '--goal', 'Change it')
        self.assertEqual(code, 0, text)
        code, text = self.output('autopilot', 'run', '--all', '--json')
        self.assertEqual(code, 0, text)
        self.assertIn('COMPLETED', text)
        key, = set(os.listdir(exports)) - before
        out = self.folder / ('out-' + kind)
        workers.autopilot_export(self.vm, key, out)
        self.assertIn('+print("new")', (out / 'changes.patch').read_text())
        self.assertEqual((source / 'app.py').read_text(), 'print("old")\n')
        if kind == 'git':
            head = sp.run(git + ['rev-parse', 'HEAD'], capture_output=True, check=True).stdout.decode().strip()
            self.assertEqual(json.loads((out / 'source.json').read_text()), dict(source_commit=head))
        else:
            self.assertFalse((out / 'source.json').exists())

    def test_mcp(self):
        source, target = self.folder / 'source', self.folder / 'mcp'
        source.mkdir()
        (source / 'app.py').write_text('print("hello")\n')
        self.stdin = b'1\ny\n'
        code, text = self.output('mcp-prepare', str(source), str(target), '--file', 'app.py')
        self.assertEqual(code, 0, text)
        hello = dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='t', version='1'))
        self.stdin = b''.join(json.dumps(dict(jsonrpc='2.0', **m)).encode() + b'\n' for m in (
            dict(id=1, method='initialize', params=hello), dict(method='notifications/initialized'),
            dict(id=2, method='tools/call', params=dict(name='read_file', arguments=dict(path='app.py')))))
        code, text = self.output('mcp-serve', str(target))
        self.assertIn('hello', text)

    @unittest.skipUnless(os.path.isfile('/usr/bin/ffmpeg'), 'needs ffmpeg')
    def test_mp4(self):
        clip = self.folder / 'clip.mp4'
        sp.run(['/usr/bin/ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x120:rate=10:duration=1',
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], check=True)
        raw = clip.read_bytes()
        data, times = workers.mp4(self.vm, raw, False, False, python=sys.executable)
        self.assertEqual((data[4:8], times), (b'ftyp', ()))
        urls, times = workers.mp4(self.vm, raw, False, True, python=sys.executable)
        self.assertEqual((len(urls), len(times)), (6, 6))
        with self.assertRaises(VMError):
            workers.mp4(self.vm, raw[:-10], False, False, python=sys.executable)

    def test_document(self):
        result = workers.document(self.vm, 'json', b'{"a": "' + b'x' * 70000 + b'"}', 'auto', python=sys.executable)
        self.assertIn('x' * 1000, json.dumps(result['parts']))
        self.assertIn('error', workers.document(self.vm, 'docx', b'broken', 'auto', python=sys.executable))

    def test_cancelled_document_stops_in_the_vm(self):
        fake, began, stopped = self.folder / 'provider061', self.folder / 'began', self.folder / 'stopped'
        fake.mkdir()
        (fake / 'documents070.py').write_text(
            f'def _run(ext, data, cancel, language):\n    open({str(began)!r}, "w").close()\n'
            f'    if cancel.wait(20): open({str(stopped)!r}, "w").close()\n    raise InterruptedError\n')
        cancel = threading.Event()

        def stop():
            while not began.exists():
                time.sleep(.05)
            cancel.set()
        threading.Thread(target=stop, daemon=True).start()
        with mock.patch.object(self.vm, 'install', return_value=str(self.folder)), \
                self.assertRaises(InterruptedError):
            workers.document(self.vm, 'json', b'{}', 'auto', python=sys.executable, cancel=cancel)
        deadline = time.monotonic() + 5
        while not stopped.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(stopped.exists())


class Locked(unittest.TestCase):
    @unittest.skipUnless(can_run_tasks(), 'needs passwordless sudo and dot-sandbox:local')
    def test_parsers_have_no_groups_or_privileges(self):
        out = guest.Guest(Local()).run([*workers.LOCKED, '/usr/bin/python3', '-IBc', """
import socket
print(open('/proc/self/status').read())
try: socket.socket(socket.AF_UNIX).connect('/var/run/docker.sock')
except PermissionError: print('docker refused')
"""], **workers.PARSER).stdout.decode()
        status = dict(line.split(':', 1) for line in out.splitlines() if ':' in line)
        self.assertEqual((status['Uid'].split(), status['Groups'].split()), (['65534'] * 4, []))
        self.assertEqual({int(status[k], 16) for k in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb')}, {0})
        self.assertEqual(status['NoNewPrivs'].strip(), '1')
        self.assertIn('docker refused', out)


if __name__ == '__main__':
    unittest.main()
