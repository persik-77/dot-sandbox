"""Exercise the Windows launch/stop rendezvous without an OS listener, keys or Chrome."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT/'windows/cli.py'


class Lock:
    def __init__(self, lock):
        self.lock = lock

    def acquire(self):
        if not self.lock.acquire(False):
            raise BlockingIOError
        return self

    def release(self):
        self.lock.release()


class PendingStop(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.lock = threading.Lock()
        self.entered, self.cancelled, self.closed, self.abort = (threading.Event() for _ in range(4))
        self.errors = []
        args = [sys.executable, '-I', '-B', str(CLI), 'provider', 'serve', '--home', str(self.home)]
        self.api = SimpleNamespace(ExclusiveLock=lambda path: Lock(self.lock), atomic_write=self.write,
                                   process_image=lambda pid: sys.executable, process_start_token=lambda pid: 123,
                                   process_command_line=lambda pid: subprocess.list2cmdline(args),
                                   same_process_exited=lambda pid, start: not self.launcher.is_alive(),
                                   private_ok=lambda path: True, reject_reparse=Path, ensure_private_dir=Path,
                                   require_unique_loopback=Mock(side_effect=AssertionError('no listener')))
        self.enterContext(patch.dict(sys.modules, {'windows.win_os': self.api, 'aiohttp': SimpleNamespace(web=None)}))
        spec = importlib.util.spec_from_file_location('windows.pending_test', ROOT/'windows/provider.py')
        self.provider = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.provider)
        self.enterContext(patch.object(sys, 'argv', [str(CLI)]))
        self.enterContext(patch.dict(os.environ, {'DOT_WIN_LAUNCH_NONCE': 'a'*32}, clear=True))
        self.provider.prepare_home = Path
        self.provider.checked_key = lambda home: None
        self.provider._prepare_imports = lambda: None
        browser = SimpleNamespace(start=self.wait_login, close=self.close, _submit=None, turn=None)
        transport = SimpleNamespace(Browser=lambda: browser, __file__='transport')
        transport.Browser._submit = transport.Browser.turn = None
        module = SimpleNamespace(__file__='unused', app=None)
        self.provider.shared_modules = lambda: (module, transport, module, module)

    @staticmethod
    def write(path, data):
        tmp = path.with_suffix('.tmp')
        if isinstance(data, str):
            json.loads(data)
            data = data.encode()
        tmp.write_bytes(data)
        tmp.replace(path)

    async def wait_login(self, home):
        self.entered.set()
        try:
            while not self.abort.is_set():
                await asyncio.sleep(.01)
            raise RuntimeError('fixture ended')
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def close(self):
        self.closed.set()

    def serve(self):
        try:
            self.provider.start(self.home, 18861)
        except RuntimeError as error:
            self.errors.append(error)

    def test_stop_before_listener_cancels_only_own_login(self):
        self.launcher = threading.Thread(target=self.serve, daemon=True)
        self.launcher.start()
        try:
            self.assertTrue(self.entered.wait(3))
            self.assertIsNone(self.provider.load_instance(self.home))
            self.assertTrue(self.provider.stop_background(self.home)['stopped'])
        finally:
            self.abort.set()
            self.launcher.join(3)
        self.assertFalse(self.launcher.is_alive())
        self.assertTrue(self.cancelled.is_set() and self.closed.is_set())
        self.assertFalse(self.lock.locked())
        self.assertEqual(len(self.errors), 1)
        self.assertFalse(list(self.home.iterdir()))
        self.api.require_unique_loopback.assert_not_called()

    def test_unowned_or_changed_start_is_not_a_stop_target(self):
        original = dict(pid=os.getpid(), start=123, launcher=str(CLI), home=str(self.home), nonce='a'*32)
        for record in (original, dict(original, start=124), dict(original, home='other'),
                       dict(original, launcher='other'), dict(original, nonce='../escape')):
            self.write(self.home/'starting.json', json.dumps(record))
            if record != original:
                self.lock.acquire()
            try:
                with self.assertRaises((ValueError, RuntimeError)):
                    self.provider.stop_background(self.home)
            finally:
                if self.lock.locked():
                    self.lock.release()
            self.assertEqual([p.name for p in self.home.iterdir()], ['starting.json'])

    def test_no_launch(self):
        self.assertFalse(self.provider.stop_background(self.home)['stopped'])
