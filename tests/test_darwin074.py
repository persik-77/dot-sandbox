"""Darwin host regression. Synthetic local fixtures only."""
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin only')
class Darwin074Tests(unittest.TestCase):
    def test_tmp_alias_and_spaces(self):
        from darwin074.paths import canonical
        base = Path(tempfile.mkdtemp(prefix='mac074 ', dir='/tmp'))
        os.chmod(base, 0o700)
        target = base / 'state dir'
        target.mkdir(mode=0o700)
        alias = Path('/tmp') / base.name / 'state dir'
        self.assertNotEqual(alias, alias.resolve())
        self.assertEqual(canonical(alias), alias.resolve())
        link = base / 'link'
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            canonical(link)

    def test_chrome_app_path(self):
        from darwin074.chrome import executable
        path = executable()
        self.assertTrue(str(path).endswith('Google Chrome.app/Contents/MacOS/Google Chrome'))

    def test_launchd_plutil(self):
        from darwin074.launchd import plist_bytes, validate
        home = Path(tempfile.mkdtemp(prefix='mac074-launchd-', dir='/tmp'))
        data = plist_bytes(home, 18874, sys.executable, ROOT / 'provider061/setup071.py')
        path = validate(data, home)
        self.assertIn(b'RunAtLoad', path.read_bytes())
        self.assertNotIn(b'<true/>', path.read_bytes().split(b'RunAtLoad', 1)[1][:40])

    def test_docker_absent_or_local(self):
        from darwin074.docker_local import inspect, selected
        rows = inspect(Path('/tmp/mac074-no-docker-home'))
        self.assertEqual([row['name'] for row in rows], ['default', 'desktop-linux-user', 'desktop-legacy'])
        os.environ['DOCKER_HOST'] = 'tcp://127.0.0.1:2375'
        try:
            with self.assertRaises(ValueError):
                selected()
        finally:
            os.environ.pop('DOCKER_HOST', None)

    def test_self_identity_and_loopback(self):
        from darwin074 import proc
        start = proc.identity(os.getpid())
        self.assertTrue(start)
        self.assertEqual(proc.argv(os.getpid())[0] is not None, True)
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        try:
            item = proc.unique_loopback(port)
            self.assertIsNotNone(item)
            self.assertEqual(item['pid'], os.getpid())
            self.assertEqual(item['addr'], b'\x7f\x00\x00\x01')
        finally:
            sock.close()

    def test_provider_entry_doctor_and_models(self):
        home = Path(tempfile.mkdtemp(prefix='mac074-home-', dir='/tmp')).resolve()
        env = os.environ.copy()
        env['HOME'] = str(home)
        env['DOT_HOME'] = str(home / 'dot home')
        env['DOT_PORT'] = '18874'
        models = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'models'], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(models.returncode, 0, models.stderr)
        self.assertIn('astra-6.2-ultra', models.stdout)
        doctor = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'doctor'], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertIn('"system": "Darwin"', doctor.stdout)
        self.assertIn('"chrome": true', doctor.stdout)
        self.assertIn('native macOS desktop', doctor.stdout)

    def test_demo_without_root(self):
        home = Path(tempfile.mkdtemp(prefix='mac074-demo-', dir='/tmp')).resolve()
        target = home / 'task'
        result = subprocess.run([str(ROOT / 'dot-sandbox'), 'demo', str(target)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((target / 'task.json').is_file())
        shown = subprocess.run([str(ROOT / 'dot-sandbox'), 'workspace', str(target)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(shown.returncode, 0, shown.stderr)

    def test_watcher_refuses_x11(self):
        from darwin074.watcher import available, reason
        self.assertFalse(available())
        self.assertIn('X11', reason())


if __name__ == '__main__':
    unittest.main()
