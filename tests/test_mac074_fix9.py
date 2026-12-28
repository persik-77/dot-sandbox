"""Darwin regressions for the memory ceiling refusal and owned foreground stop."""
import sys
if sys.platform == "darwin":
    pass
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'provider061'))


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin only')
class MemoryCeiling(unittest.TestCase):
    def test_worker_refuses_when_address_space_limit_cannot_be_set(self):
        import media073_mp4 as media
        with self.assertRaises(media.VisionError) as caught:
            media._run(b'not-decoded', 'ffprobe', ['-show_entries', 'format=duration'], 4096)
        self.assertEqual(str(caught.exception), 'Darwin 512 MiB memory ceiling unavailable')

    def test_silent_and_invalid_mp4_stay_closed(self):
        import media073_mp4 as media
        clip = Path(tempfile.mkdtemp(prefix='fix9-mp4-', dir='/tmp')) / 'silent.mp4'
        made = subprocess.run(
            ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=160x120:d=0.5:r=10',
             '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-an', '-movflags', '-faststart', str(clip)],
            capture_output=True, timeout=20)
        self.assertEqual(made.returncode, 0, made.stderr.decode()[:200])
        raw = clip.read_bytes()
        clip.unlink()
        clip.parent.rmdir()
        self.assertIn(b'moov', raw)
        self.assertGreater(raw.rfind(b'moov'), raw.rfind(b'mdat'))
        with self.assertRaises(media.VisionError) as silent:
            media.prepare(raw, False)
        self.assertEqual(str(silent.exception), 'Darwin 512 MiB memory ceiling unavailable')
        with self.assertRaises(media.VisionError):
            media.prepare(b'not-an-mp4-file-bytes!!!!', False)


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin only')
class ForegroundStop(unittest.TestCase):
    def test_stop_ends_owned_serve_and_leaves_other_chrome(self):
        home = Path(tempfile.mkdtemp(prefix='fix9-stop-', dir='/tmp')).resolve()
        os.chmod(home, 0o700)
        env = os.environ.copy()
        env['DOT_HOME'] = str(home)
        env['DOT_PORT'] = str(19000 + os.getpid() % 1000)
        python = ROOT / '.venv074/bin/python'
        setup = subprocess.run([str(python), '-IB', str(ROOT / 'provider061/manage.py'), 'setup'],
                               cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        before = subprocess.check_output(['ps', '-ax', '-o', 'pid=,command='], text=True)
        user = [line.split()[0] for line in before.splitlines()
                if line.strip().endswith('/MacOS/Google Chrome') and 'user-data-dir=' not in line]
        serve = subprocess.Popen([str(python), '-IB', str(ROOT / 'provider061/manage.py'), 'serve'],
                                 cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.time() + 20
            from darwin074.runtime import holder
            while time.time() < deadline and serve.poll() is None:
                if holder(home) == serve.pid:
                    break
                time.sleep(0.2)
            self.assertEqual(holder(home), serve.pid)
            self.assertIsNone(serve.poll())
            stop = subprocess.run([str(python), '-IB', str(ROOT / 'provider061/setup071.py'), 'stop'],
                                  cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(stop.returncode, 0, stop.stderr)
            serve.wait(timeout=15)
            self.assertIsNotNone(serve.poll())
            time.sleep(0.5)
            leftover = subprocess.run(['pgrep', '-f', 'user-data-dir=' + str(home)], capture_output=True)
            self.assertNotEqual(leftover.returncode, 0)
            for pid in user:
                os.kill(int(pid), 0)
        finally:
            if serve.poll() is None:
                serve.send_signal(signal.SIGTERM)
                serve.wait(timeout=10)

    def test_sigterm_before_sign_in_closes_chrome(self):
        home = Path(tempfile.mkdtemp(prefix='fix9-term-', dir='/tmp')).resolve()
        os.chmod(home, 0o700)
        env = dict(os.environ, DOT_HOME=str(home), DOT_PORT=str(18000 + os.getpid() % 1000))
        command = [str(ROOT / '.venv074/bin/python'), '-IB', str(ROOT / 'provider061/manage.py')]
        subprocess.run([*command, 'setup'], env=env, check=True, capture_output=True, timeout=30)

        def chrome():
            return subprocess.run(['pgrep', '-f', 'user-data-dir=' + str(home)], capture_output=True).returncode == 0
        serve = subprocess.Popen([*command, 'serve'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.time() + 30
            while not chrome():
                self.assertLess(time.time(), deadline)
                time.sleep(.2)
            time.sleep(3)
            self.assertIsNone(serve.poll())
            serve.send_signal(signal.SIGTERM)
            serve.wait(timeout=20)
            deadline = time.time() + 8
            while chrome() and time.time() < deadline:
                time.sleep(.2)
            self.assertFalse(chrome())
        finally:
            if serve.poll() is None:
                serve.kill()
            subprocess.run(['pkill', '-f', 'user-data-dir=' + str(home)])

    def test_foreign_lock_holder_is_not_signalled(self):
        from darwin074.runtime import stop_foreground
        home = Path(tempfile.mkdtemp(prefix='fix9-foreign-', dir='/tmp')).resolve()
        os.chmod(home, 0o700)
        child = subprocess.Popen([sys.executable, '-c',
                                  'import time,sys; sys.path.insert(0, sys.argv[1]); '
                                  'from darwin074.runtime import ownership; '
                                  'ctx=ownership(sys.argv[2]); ctx.__enter__(); time.sleep(30)',
                                  str(ROOT), str(home)])
        try:
            deadline = time.time() + 5
            held = False
            while time.time() < deadline:
                from darwin074.runtime import holder
                if holder(home) == child.pid:
                    held = True
                    break
                time.sleep(0.1)
            self.assertTrue(held)
            with self.assertRaises(Exception):
                stop_foreground(home, 18861)
            self.assertIsNone(child.poll())
        finally:
            child.send_signal(signal.SIGTERM)
            child.wait(timeout=5)
