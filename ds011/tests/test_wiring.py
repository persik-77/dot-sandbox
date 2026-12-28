"""Checks for the separate 0.11.0 wiring patch. Skipped when the patch is not applied."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
APPLIED = '_pack011' in (ROOT / 'provider061/server.py').read_text()


def history(turns, size):
    out = [dict(role='system', content='Keep the exact rules.'), dict(role='user', content='Task: fix the parser.')]
    for i in range(turns):
        out.append(dict(role='assistant', content=None, tool_calls=[dict(id='c%d' % i, type='function',
                         function=dict(name='read', arguments='{}'))]))
        out.append(dict(role='tool', tool_call_id='c%d' % i, content='x%d ' % i + 'log line\n' * size))
    out.append(dict(role='user', content='Owner correction: keep the public API.'))
    return out


@unittest.skipUnless(APPLIED, 'wiring patch not applied')
class Provider(unittest.TestCase):
    def setUp(self):
        for path in (str(ROOT / 'provider061'), str(ROOT)):
            if path not in sys.path:
                sys.path.insert(0, path)
        import server
        self.server = server

    def prompt(self, env):
        data = dict(messages=history(12, 600), tools={'read': dict(parameters={'type': 'object'})})
        report = {}
        with mock.patch.dict(os.environ, env, clear=False):
            wire = self.server.browser_prompt('PREFIX\n', data, report)
        return wire, report

    def test_default_behavior_is_unchanged(self):
        os.environ.pop('DOT_SANDBOX_CONTEXT_PACK', None)
        with self.assertRaises(self.server.inputs.InputError) as caught:
            self.prompt({})
        self.assertIn('exceeded', str(caught.exception))

    def test_opt_in_packs_and_keeps_owner_text(self):
        wire, report = self.prompt({'DOT_SANDBOX_CONTEXT_PACK': '1'})
        self.assertLessEqual(self.server.browser_units(wire), 45000)
        self.assertTrue(report['context_pack']['packed'])
        for text in ('Keep the exact rules.', 'Task: fix the parser.', 'Owner correction: keep the public API.'):
            self.assertIn(text, wire)

    def test_opt_in_still_refuses_when_owner_text_cannot_fit(self):
        data = dict(messages=[dict(role='user', content='я' * 46000)])
        with mock.patch.dict(os.environ, {'DOT_SANDBOX_CONTEXT_PACK': '1'}):
            with self.assertRaises(self.server.inputs.InputError):
                self.server.browser_prompt('', data, {})


@unittest.skipUnless(APPLIED and os.name != 'nt', 'wiring patch not applied or not POSIX')
@unittest.skipIf(getattr(os, 'geteuid', lambda: 1)() == 0, 'quickstart refuses root/Administrator by design')
class Launcher(unittest.TestCase):
    def test_quickstart_runs_with_python_older_than_311(self):
        old = shutil.which('python3', path='/usr/bin')
        if not old:
            self.skipTest('no /usr/bin/python3')
        with tempfile.TemporaryDirectory() as d:
            bin_dir = Path(d) / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'python3').symlink_to(old)
            env = dict(PATH=str(bin_dir) + ':/bin', HOME=d)
            done = subprocess.run([str(ROOT / 'dot-sandbox'), 'quickstart', '--check', '--state', d + '/s'],
                                  env=env, capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(b'Ready. Nothing has been written', done.stdout)
            version = subprocess.run([old, '-c', 'import sys;print(sys.version_info>=(3,11))'], capture_output=True)
            if version.stdout.strip() == b'False':
                done = subprocess.run([str(ROOT / 'dot-sandbox'), '--version'], env=env, capture_output=True, timeout=60)
                self.assertEqual(done.returncode, 127)
                self.assertIn(b'quickstart --check', done.stderr)

    def test_windows_launchers_route_quickstart(self):
        ps1 = (ROOT / 'dot-sandbox.ps1').read_bytes()
        cmd = (ROOT / 'dot-sandbox.cmd').read_bytes()
        self.assertIn(b"ds011\\quickstart.py", ps1)
        self.assertIn(b'ds011\\quickstart.py', cmd)
        self.assertEqual(ps1.count(b'\r\n') > 0, ps1.count(b'\n') == ps1.count(b'\r\n'))


if __name__ == '__main__':
    unittest.main()
