"""Hold the launch record open across publication; emulate only the Win32 sharing error."""
import asyncio
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests import test_windows_pending_rc2 as pending


class SharingViolation(unittest.TestCase):
    def setUp(self):
        f = self.fixture = pending.PendingStop()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.provider = f.provider
        self.pending = f.home/'starting.json'
        self.instance = f.home/'instance.json'
        self.reading = threading.Event()
        self.busy = threading.Event()
        self.reader_closed = threading.Event()
        self.running = threading.Event()
        self.failed = []
        self.conflicts = []
        self.api = SimpleNamespace(on_cleanup=[])
        self.cleanup = AsyncMock()
        self.state = None
        self.server = SimpleNamespace(setup=AsyncMock(), cleanup=self.cleanup)
        sock = SimpleNamespace(getsockname=lambda: ('127.0.0.1', 18861))
        site = SimpleNamespace(start=AsyncMock(), _server=SimpleNamespace(sockets=[sock]))
        sys.modules['aiohttp'].web = SimpleNamespace(AppRunner=lambda api: self.server, TCPSite=lambda *args: site)
        sys.modules['performance070'] = SimpleNamespace(bind_state=Mock())
        f.api.require_unique_loopback.side_effect = None
        manage, transport, binding, server = self.provider.shared_modules()
        manage.instrument = Mock()
        server.app = lambda *args: self.api
        transport.Browser._submit = self.login
        transport.Browser().start = self.login
        f.launcher = threading.Thread(target=self.serve, daemon=True)

    async def login(self, home):
        self.fixture.entered.set()
        while not self.reading.is_set() and not self.fixture.abort.is_set():
            await asyncio.sleep(.005)

    def serve(self):
        try:
            self.state = self.provider.start(self.fixture.home, 18861)
            self.running.set()
            self.state.thread.join(4)
        except Exception as exc:
            self.failed.append(exc)

    def test_stop_read_while_starting_file_is_being_removed(self):
        f = self.fixture
        read_text, unlink = Path.read_text, Path.unlink

        def held(path, *args, **kwargs):
            if path != self.pending or threading.current_thread() is not threading.main_thread() or self.reading.is_set():
                return read_text(path, *args, **kwargs)
            with path.open(encoding='utf-8') as stream:
                self.reading.set()
                self.assertTrue(self.busy.wait(3))
                data = stream.read()
            self.reader_closed.set()
            return data

        def sharing(path, *args, **kwargs):
            if path == self.pending and not self.reader_closed.is_set():
                self.conflicts.append(path)
                self.busy.set()
                error = PermissionError('open reader')
                error.winerror = 32
                raise error
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'read_text', held), patch.object(Path, 'unlink', sharing):
            f.launcher.start()
            try:
                self.assertTrue(f.entered.wait(3))
                reply = self.provider.stop_background(f.home)
            finally:
                f.abort.set()
                if self.state is not None:
                    self.state.finish.set()
                f.launcher.join(5)
        self.assertEqual(reply, dict(stopped=True, pid=os.getpid()))
        self.assertTrue(self.conflicts and self.reader_closed.is_set())
        self.assertFalse(self.failed, self.failed)
        self.assertTrue(self.running.is_set())
        self.assertFalse(f.launcher.is_alive() or self.state.thread.is_alive() or f.lock.locked())
        self.cleanup.assert_awaited_once()
        self.assertTrue(f.closed.is_set())
        self.assertEqual(list(f.home.iterdir()), [])
