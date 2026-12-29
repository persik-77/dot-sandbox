import io
import json
import types
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from provider061 import setup071 as service


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)/'home'
        import ntboot
        ntboot.private_dir(self.home)
        self.sample = 'a' * 64
        for name, value in [('owner', 'dot061'), ('key', self.sample)]:
            file = self.home/name
            file.write_text(value)
            file.chmod(0o600)
        self.out = io.StringIO()
        for p in (patch.dict(os.environ, HOME=str(self.home), DOT_HOME=str(self.home), DOT_PORT='19999', clear=True),
                  patch('sys.stdout', self.out), patch('sys.stderr', self.out)):
            p.start()
            self.addCleanup(p.stop)

    @unittest.skipIf(os.name=='nt', 'POSIX lifecycle')
    def test_stop_during_startup(self):
        item = dict(pid=1234, generation='a'*32, start=1, port=19999)
        with service.core.locked(self.home/'lifecycle.lock', wait=False), \
             service.core.locked(self.home/'launch071.lock', wait=False), \
             patch.object(service.runtime, 'record', side_effect=[item, item, None]), \
             patch.object(service.runtime, 'idle'), patch.object(service.boot071, 'stop') as boot, \
             patch('os.kill') as kill:
            self.assertEqual(service.run(['stop']), 0)
            self.assertEqual(json.loads((self.home/'stop071.json').read_text()), item)
            boot.assert_not_called()
            kill.assert_not_called()

    @unittest.skipIf(os.name=='nt', 'POSIX lifecycle')
    def test_stop_other_lifecycle_is_busy(self):
        with service.core.locked(self.home/'lifecycle.lock', wait=False), \
             patch.object(service.runtime, 'record', return_value=None):
            with self.assertRaises(service.Problem):
                service.run(['stop'])
            self.assertFalse((self.home/'stop071.json').exists())

    def test_stop_does_not_cancel_next_generation(self):
        item = dict(pid=1234, generation='a'*32, start=1, port=19999)
        with patch.object(service.runtime, 'record', return_value=dict(item, generation='b'*32)):
            with self.assertRaises(service.Problem):
                service.runtime.stop(self.home, 19999, expected=item)
            self.assertFalse((self.home/'stop071.json').exists())

    def test_no_key_redirect(self):
        self.assertNotEqual(service.main(['key']), 0)
        self.assertNotIn(self.sample, self.out.getvalue())

    def test_local_diagnostics_offline(self):
        with patch.object(service.runtime, 'owner', return_value=None), patch.object(service, 'request', side_effect=AssertionError):
            self.assertNotEqual(service.main(['doctor']), 0)
            report=json.loads(self.out.getvalue())
            self.assertEqual(report['context']['browser_utf16'],45000)
            self.assertIn('provider up',report['next_step'])
            self.assertIn('hermes',report['client_binaries'])
            service.main(['status'])
        self.assertIn('127.0.0.1:19999', self.out.getvalue())
        self.assertNotIn(self.sample, self.out.getvalue())

    def test_no_retry(self):
        with patch.object(service, 'request', side_effect=TimeoutError) as send:
            with self.assertRaises((TimeoutError, service.Problem)):
                service.live(self.home, 19999, 'astra-6.2-ultra')
            send.assert_called_once()
        self.assertNotIn('ready', self.out.getvalue())

    def test_owner_terminal_and_bad_permissions(self):
        with patch.object(service, 'interactive', return_value=True):
            self.assertEqual(service.main(['key']), 0)
            self.assertEqual(self.out.getvalue().count(self.sample), 1)
            if os.name == 'nt':
                # chmod does not set Windows ACLs. Simulate rejection of this file only.
                from windows.win_os import private_ok
                with patch('windows.win_os.private_ok',side_effect=lambda p:p != self.home/'key' and private_ok(p)):
                    self.assertNotEqual(service.main(['key']), 0)
            else:
                (self.home/'key').chmod(0o644)
                self.assertNotEqual(service.main(['key']), 0)
            self.assertEqual(self.out.getvalue().count(self.sample), 1)

    def test_foreign_listener_withholds_authorization(self):
        with patch.object(service.runtime, 'owner', side_effect=[123] + [None]*10), patch('time.sleep'), \
             patch('http.client.HTTPConnection') as conn:
            with self.assertRaises(service.Problem):
                service.request(self.home, 19999)
            conn.return_value.request.assert_not_called()
            conn.return_value.close.assert_called_once()

    def test_busy_or_unconfirmed_never_authorizes(self):
        for field in ('ready', 'browser', 'authorized', 'server', 'busy', 'pending_verification'):
            data: dict = self.good()
            data[field] = 'not_checked'
            with patch.object(service, 'request', return_value=data):
                with self.assertRaises(service.Problem):
                    service.health(self.home, 19999)

    @staticmethod
    def good():
        return dict(server=True, ready=True, browser=True, busy=False, authorized=True,
                    pending_verification=False, core=dict(reconciliation_required=False))

    def test_first_repeat_failure(self):
        sends = []
        def fake(home, port, payload=None):
            if not payload:
                return self.good()
            sends.append(payload)
            token = payload['messages'][0]['content'].split()[-1]
            self.assertFalse(payload['store'])
            return dict(object='chat.completion', model=service.DEFAULT,
                        choices=[dict(finish_reason='stop', message=dict(role='assistant',
                                     content=token if len(sends) != 3 else 'wrong'))])
        with patch.object(service, 'request', side_effect=fake), patch.object(service, 'interactive', return_value=True), \
             patch.object(service, 'prepare', side_effect=[('py', True), ('py', False), ('py', False)]), \
             patch.object(service.runtime, 'owner', return_value=123), patch.object(service.runtime, 'launch') as launch, \
             patch.object(service, 'registry', return_value=({service.DEFAULT: ('base', 'ultra')}, {'base':['ultra']})), \
             patch('os.getuid', return_value=1000), patch('os.geteuid', return_value=1000), \
             patch('builtins.input', return_value='yes'), patch('time.sleep'), \
             patch.object(service, 'key', return_value=self.sample), patch.object(service, 'core', wraps=service.core) as files, \
             patch.object(service.runtime, 'note'), patch.object(service, 'last', return_value='unknown'), \
             patch.object(service, 'clients', return_value=0) as clients:
            from contextlib import nullcontext
            files.locked.side_effect = lambda *a, **k: nullcontext()
            for index in range(3):
                self.out.seek(0)
                self.out.truncate()
                flags = ['--hermes','--opencode'] if index else []
                self.assertEqual(service.main(['up', *flags]), int(index == 2))
                if index < 2:
                    clients.assert_called_with(['connect', *flags])
                self.assertEqual(clients.call_count, min(index+1, 2))
                self.assertEqual('Provider is ready' in self.out.getvalue(), index < 2)
                self.assertEqual(self.sample in self.out.getvalue(), index == 0)
            launch.assert_not_called()
            self.assertEqual(len(sends), 3)
            self.assertEqual(json.loads((self.home/'test071.json').read_text())['outcome'], 'failed')

    def test_registry_and_invalid_port(self):
        self.assertEqual(service.main(['models']), 0)
        self.assertIn('gpt-6.2-astra', self.out.getvalue())
        with patch.dict(os.environ, DOT_PORT='65536'):
            self.assertNotEqual(service.main(['up']), 0)

    def test_b_after_check_and_environment(self):
        calls = []
        def client(args):
            calls.append((args, os.environ['DOT_PORT'], os.environ['DOT_HOME']))
            return 3
        module = types.SimpleNamespace(main=client)
        with patch('os.getuid', return_value=1000), patch('os.geteuid', return_value=1000), \
             patch.object(service, 'key', return_value=self.sample), \
             patch.object(service, 'health', side_effect=[service.Problem('offline'), {}]), \
             patch.object(service, 'interactive', return_value=True), patch.object(service, 'focus'), \
             patch('provider061.clients071', module, create=True):
            self.assertEqual(service.main(['connect']), 1)
            self.assertFalse(calls)
            self.assertEqual(service.main(['connect']), 3)
            self.assertEqual(calls, [(['connect'], '19999', str(self.home))])

    def test_stop_refuses_stale_pid_and_foreign_port(self):
        runtime = service.runtime
        with patch.object(runtime, 'record', return_value={'pid': 12, 'port': 20000}), patch('os.kill') as kill:
            with self.assertRaises(service.Problem):
                runtime.stop(self.home, 19999)
            kill.assert_not_called()
            self.assertFalse((self.home/'stop071.json').exists())

    def test_legacy_recoverable_archive_only_when_idle(self):
        import fcntl
        root = self.home/'installation'
        import ntboot
        ntboot.private_dir(root)
        for name in ('key','owner'):
            (self.home/name).rename(root/name)
        fd = service.runtime._guard(root)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                service.runtime.archive(root)
        finally:
            os.close(fd)
        with service.core.locked(root/'lifecycle.lock', wait=False):
            archived = service.runtime.archive(root)
        self.assertFalse(root.exists())
        self.assertEqual(service.key(archived),self.sample)
        self.assertEqual(archived.parent,self.home)
        self.assertTrue(archived.name.startswith('installation.disabled-'))

    def test_lock_reopen_busy_and_idle(self):
        path = self.home/'events.lock'
        with service.core.locked(path, wait=False):
            with self.assertRaises(BlockingIOError):
                with service.core.locked(path, wait=False):
                    self.fail('double acquisition')
        with service.core.locked(path, wait=False):
            self.assertTrue(path.is_file())
        fd = service.runtime._guard(self.home)
        try:
            import fcntl
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(service.Problem):service.runtime.idle(self.home)
        finally:
            os.close(fd)
        service.runtime.idle(self.home)

    def test_logs_are_filtered(self):
        service.core.atomic_json(self.home/'events.json', [[1, self.sample], [2, 'exited']])
        self.assertEqual(service.main(['logs']), 0)
        self.assertNotIn(self.sample, self.out.getvalue())
        self.assertIn('exited', self.out.getvalue())

    def test_bounded_recovery_uses_only_stock_serve(self):
        runtime = service.runtime
        with patch.object(runtime, 'available'), patch('signal.signal'), patch('time.sleep'), \
             patch.object(runtime.sp, 'Popen') as launch, patch.object(service, 'request') as request:
            launch.return_value.__enter__.return_value.poll.return_value = 1
            self.assertEqual(runtime.watch(self.home, 19999, request), 1)
            self.assertEqual(launch.call_count, 3)
            for call in launch.call_args_list:
                self.assertEqual(call.args[0], [sys.executable, '-IB', runtime.SERVE, 'serve'])
            request.assert_not_called()
            self.assertFalse((self.home/'instance.json').exists())
            self.assertEqual([x[1] for x in runtime.history(self.home)].count('retry'), 2)

    def test_private_autostart_round_trip(self):
        runtime = service.runtime
        with patch('builtins.input', return_value='yes'):
            self.assertTrue(runtime.desktop(self.home, 19999, True))
            entry, = (self.home/'.config/autostart').iterdir()
            self.assertIn('DOT_PORT=19999', entry.read_text())
            self.assertNotIn(self.sample, entry.read_text())
            self.assertFalse(runtime.desktop(self.home, 19999, False))
            self.assertFalse(entry.exists())

    def test_doctor_only_gets_health(self):
        with patch.object(service.runtime, 'owner', return_value=42), patch.object(service, 'request', return_value=self.good()) as call:
            self.assertEqual(service.main(['doctor']), 0)
            call.assert_called_once_with(self.home, 19999)

    def test_reuse_previous_setup_and_refuse_foreign_port(self):
        (self.home/'browser').mkdir(mode=0o700)
        (self.home/'browser'/'synthetic-session').write_text('preserve')
        (self.home/'opencode.json').write_text('{}')
        before = {p: p.stat().st_mtime_ns for p in self.home.rglob('*')}
        real = Path.is_file
        with patch.object(service, 'host'), patch.object(service, 'display', return_value='X11'), \
             patch.object(service, 'interactive', return_value=True), patch.object(service, 'dependencies', return_value=True), \
             patch.object(service.runtime, 'owner', side_effect=[42, None]), patch.object(service, 'packages') as packages, \
             patch.object(service.runtime, 'available', side_effect=service.Problem('port unavailable')), \
             patch.object(Path, 'is_file', lambda p: str(p) == '/opt/google/chrome/chrome' or real(p)), \
             patch('subprocess.run') as run:
            self.assertEqual(service.prepare(self.home, 19999), (sys.executable, False))
            with self.assertRaises(service.Problem):
                service.prepare(self.home, 19999)
            packages.assert_not_called()
            run.assert_not_called()
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.home.rglob('*')})
