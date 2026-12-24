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
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_vmhost import Local, can_run_tasks
from vmhost import VMError, cli, guest, setup, workers, wsl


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
        source = self.folder / 'source'
        source.mkdir()
        (source / 'app.py').write_text('print("old")\n')
        plan = dict(source=str(source), source_kind='folder', files=['app.py'], editable=['app.py'],
                    executor=['python', '-c', 'from pathlib import Path; p=Path("app.py"); '
                                              'p.write_text(p.read_text().replace("old","new"))'],
                    regression=True, checks=[dict(id='greeting', argv=['python', 'app.py'], stdout='new\n')])
        config = self.folder / 'plan.json'
        config.write_text(json.dumps(plan))
        code, text = self.output('autopilot', 'start', 'demo', '--config', str(config), '--goal', 'Change greeting')
        self.assertEqual(code, 0, text)
        code, text = self.output('autopilot', 'run', '--all', '--json')
        self.assertEqual(code, 0, text)
        self.assertIn('COMPLETED', text)
        exports = Path(workers._home(self.vm, 'autopilot/autopilot/exports'))
        key, = os.listdir(exports)
        workers.autopilot_export(self.vm, key, self.folder / 'out')
        self.assertIn('+print("new")', (self.folder / 'out/changes.patch').read_text())
        self.assertEqual((source / 'app.py').read_text(), 'print("old")\n')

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


if __name__ == '__main__':
    unittest.main()
