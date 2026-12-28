"""Deterministic handoff between the two stop snapshots, without Win32 or a browser."""
import os
import unittest
from unittest.mock import Mock, patch

from tests import test_windows_pending_rc2 as pending


class StopHandoff(unittest.TestCase):
    def setUp(self):
        fixture = pending.PendingStop()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.home, self.provider = fixture.home, fixture.provider
        self.start = dict(pid=os.getpid(), start=123, launcher=str(pending.CLI), home=str(self.home), nonce='a'*32)
        self.starting = self.home/'starting.json'
        self.ready = self.home/'instance.json'
        self.fixture = fixture
        fixture.lock.acquire()
        self.addCleanup(fixture.lock.release)
        self.loopback = fixture.api.require_unique_loopback
        self.loopback.side_effect = None
        self.provider.atomic_write = Mock(wraps=fixture.write)
        fixture.api.same_process_exited = self.consume

    def consume(self, pid, start):
        self.assertEqual((pid, start), (self.start['pid'], self.start['start']))
        request = self.provider.stop_request(self.home, self.start['nonce'])
        self.assertEqual(request.read_bytes(), b'stop')
        request.unlink()
        return True

    def race(self, **changes):
        import json
        self.fixture.write(self.starting, json.dumps(self.start))
        read = self.provider._starting

        def snapshot(home):
            record = read(home)
            if record:
                # Publish exactly between the first read and stop's generation check.
                self.fixture.write(self.ready, json.dumps(dict(self.start, port=18861, **changes)))
                self.starting.unlink()
            return record

        with patch.object(self.provider, '_starting', snapshot):
            return self.provider.stop_background(self.home)

    def test_same_generation_reaches_ready_before_recheck(self):
        self.assertEqual(self.race(), dict(stopped=True, pid=os.getpid()))
        self.loopback.assert_called_once_with(18861, pid=os.getpid())
        self.provider.atomic_write.assert_called_once_with(self.home/('stop-'+'a'*32), b'stop')

    def test_never_follow_a_replacement_or_foreign_listener(self):
        for change in (dict(nonce='b'*32), dict(start=124), dict(pid=os.getpid()+1),
                       dict(launcher='other'), dict(home='other')):
            with self.subTest(field=next(iter(change))), self.assertRaises(RuntimeError):
                self.race(**change)
        self.loopback.side_effect = RuntimeError('wrong listener')
        with self.assertRaisesRegex(RuntimeError, 'wrong listener'):
            self.race()
        self.provider.atomic_write.assert_not_called()
