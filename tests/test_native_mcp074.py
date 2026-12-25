"""Offline wire tests. All fixtures and private state stay in this checkout."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import unittest

from smoke import Protocol, SOURCE, TEST
from native_mcp074.workspace import receipt

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / 'native_mcp074' / '.tmp'
INIT = dict(protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='local', version='1'))


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Wire(unittest.TestCase):
    def setUp(self):
        TMP.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=TMP)
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / 'state'
        self.state.mkdir(mode=0o700)
        self.work = self.state.parent / 'project'
        self.work.mkdir()
        (self.work / 'sums.py').write_text(SOURCE)
        (self.work / 'test_sums.py').write_text(TEST)
        self.grant: dict = dict(task='case1', recipient='local', files={'sums.py': sha(SOURCE.encode())})
        self.cmd = [sys.executable, '-ISB', str(ROOT / 'native_mcp074' / 'serve.py'),
                    '--disposable', str(self.work), '--state', str(self.state), '--task', 'case1']

    def launch(self, **grants):
        self.grant.update(grants)
        (self.state / 'case1.json').write_text(json.dumps(self.grant))
        return self.start_transport()

    def start_transport(self):
        self.proc = sp.Popen(self.cmd, stdin=sp.PIPE, stdout=sp.PIPE, text=True, cwd=self.work)
        self.c = Protocol(self.proc)
        self.addCleanup(self.close)
        return self.c

    def close(self):
        self.c.ready.close()
        self.proc.stdin.close()
        try:
            self.assertEqual(self.proc.wait(5), 0)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()

    def ready(self, init=INIT, **grants):
        c = self.launch(**grants)
        self.info = c.send('initialize', init)
        assert self.info is not None
        c.send('notifications/initialized', {}, notify=True)
        return c

    def raw(self, frame):
        self.proc.stdin.write((frame if isinstance(frame, str) else json.dumps(frame)) + '\n')
        self.proc.stdin.flush()
        self.assertTrue(self.c.ready.select(5))
        return json.loads(self.proc.stdout.readline())

    def test_smoke_protocol(self):
        c = self.ready()
        self.assertEqual(self.info['protocolVersion'], INIT['protocolVersion'])
        self.assertIn('tools', self.info['capabilities'])
        self.assertEqual(c.send('ping', {}), {})
        names = {t['name'] for t in c.send('tools/list', {})['tools']}
        self.assertIn('read_file', names)
        self.assertNotIn('apply_patch', names)
        self.assertEqual(c.tool('read_file', {'path': 'sums.py'})['content'], SOURCE)

    def test_lifecycle(self):
        c = self.launch()
        def request(method, ident, params=None):
            return self.raw(dict(jsonrpc='2.0', method=method, id=ident, params=params or {}))
        self.assertIn('error', request('tools/list', 1))
        info = request('initialize', 'init', INIT | {'protocolVersion': 'unknown'})['result']
        self.assertEqual(info['protocolVersion'], INIT['protocolVersion'])
        self.assertIn('error', request('tools/list', 2))
        c.send('notifications/initialized', {}, notify=True)
        self.assertIn('error', request('initialize', 3, INIT))
        self.assertEqual(request('other', 4)['error']['code'], -32601)
        self.assertEqual(request('ping', 'hello')['result'], {})

    def test_self_contained_requests(self):
        """MCP 2026-07-28 has no initialize. The first request can already be a tool call."""
        key = 'io.modelcontextprotocol/'
        meta = {key + 'protocolVersion': '2026-07-28', key + 'clientCapabilities': {},
                key + 'clientInfo': dict(name='openai-mcp', version='1')}
        self.launch()
        def request(method, meta=meta, ident=1, **params):
            return self.raw(dict(jsonrpc='2.0', method=method, id=ident, params=dict(params, _meta=meta)))
        first = request('tools/call', name='read_file', arguments=dict(path='sums.py'))['result']
        self.assertEqual((first['structuredContent']['content'], first['resultType']), (SOURCE, 'complete'))
        self.assertEqual(request('server/discover')['result']['supportedVersions'], ['2026-07-28'])
        listed = request('tools/list')['result']
        self.assertEqual((listed['ttlMs'], listed['cacheScope']), (0, 'private'))
        refused = request('tools/list', meta | {key + 'protocolVersion': '2099-01-01'})['error']
        self.assertEqual((refused['code'], refused['data']['supported']), (-32022, ['2026-07-28']))
        for bad in ({key + 'protocolVersion': 1}, {key + 'clientCapabilities': None}, {key + 'clientInfo': 'x'}):
            self.assertEqual(request('tools/list', meta | bad)['error']['code'], -32602)
        self.assertEqual(request('tools/call', {key + 'protocolVersion': '2026-07-28'},
                                 name='read_file', arguments=dict(path='sums.py'))['error']['code'], -32602)
        for method in ('initialize', 'ping', 'resources/list'):
            self.assertEqual(request(method)['error']['code'], -32601)
        # It never opens the door for a client of the older protocol.
        for ident, method in enumerate(('tools/list', 'server/discover', 'tools/call')):
            self.assertEqual(request(method, {}, f'old-{ident}')['error']['message'], 'Invalid lifecycle')
        self.assertEqual(self.c.send('initialize', INIT)['protocolVersion'], '2025-11-25')

    def test_scoped_copy(self):
        c = self.ready(editable=['sums.py'])
        self.assertEqual(c.tool('list_files', {})['files'], ['sums.py'])
        self.assertEqual(c.tool('search_files', {'query': 'return'})['matches'],
                         [dict(path='sums.py', line=2)])
        for path in ('../case1.json', '/etc/hosts', 'test_sums.py', './sums.py'):
            c.tool('read_file', dict(path=path), denied=True)
        arg = dict(path='sums.py', sha256=sha(SOURCE.encode()), operation_id='change')
        edited = c.tool('edit_file', dict(arg, before='a - b', after='a + b'))
        c.tool('write_file', dict(arg, content='stale', operation_id='bad'), denied=True)
        arg.update(sha256=edited['sha256'], content='changed')
        c.tool('write_file', arg, denied=True)
        c.tool('write_file', dict(arg, operation_id='next'))
        self.assertEqual(c.tool('read_file', dict(path='sums.py'))['content'], 'changed')
        self.assertEqual((self.work / 'sums.py').read_text(), SOURCE)

    def test_exact_patch(self):
        c = self.ready(editable=['sums.py'])
        patch = ('*** Begin Patch\n*** Update File: sums.py\n@@\n def total(a, b):\n'
                 '-    return a - b\n+    return a + b\n*** End Patch\n')
        for bad in (patch.replace('sums.py', '../sums.py'), patch.replace('    return', 'return'),
                    patch.replace('+    return a + b', '+    password = "synthetic"')):
            c.tool('apply_patch', dict(input=bad), denied=True)
        c.tool('apply_patch', dict(input=patch))
        c.tool('apply_patch', dict(input=patch), denied=True)
        self.assertIn('a + b', c.tool('read_file', dict(path='sums.py'))['content'])

    def project(self, test=TEST, **options):
        (self.work / 'test_sums.py').write_text(test)
        files = self.grant['files'] | {'test_sums.py': sha(test.encode())}
        return self.ready(files=files, editable=['sums.py'], checks=['compile', 'unittest'], **options)

    def test_isolated_change_check_diff(self):
        metrics = self.state / 'metrics.json'
        probe = self.state / 'probe.json'
        probe.write_text(json.dumps(dict(path='sums.py', answer='return a - b')))
        probe.chmod(0o600)
        self.cmd = [sys.executable, '-ISB', str(ROOT / 'wire_meter.py'), str(metrics),
                    *self.cmd[:3], *self.cmd[5:], *self.cmd[3:5]]
        c = self.project(prompt='Repair total.')
        catalog = c.send('tools/list', {})
        assert catalog is not None
        available = {t['name'] for t in catalog['tools']}
        self.assertIn('return_result', available)
        task = c.tool('read_task', {})
        self.assertEqual(c.tool('read_file', dict(path='sums.py'))['content'], SOURCE)
        self.assertEqual(c.tool('git_diff', {})['diff'], '')
        fail = c.tool('run_check', dict(check='unittest', operation_id='red'))
        self.assertEqual(fail['exit_code'], 1)
        self.assertIn('AssertionError', fail['output'])
        c.tool('edit_file', dict(path='sums.py', operation_id='edit', sha256=sha(SOURCE.encode()),
                                 before='a - b', after='a + b'))
        passed = c.tool('run_check', dict(check='unittest', operation_id='green'))
        self.assertEqual(passed['exit_code'], 0, passed)
        self.assertIn('Ran 1 test', passed['output'])
        self.assertEqual(c.tool('git_status', {})['changed'], ['sums.py'])
        patch = c.tool('git_diff', {})['diff']
        self.assertIn('+    return a + b', patch)
        sp.run(['/usr/bin/git', 'apply', '--check', '-'], cwd=self.work, input=patch.encode(),
               env=dict(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                        GIT_CEILING_DIRECTORIES=str(self.work.parent)), check=True)
        self.assertEqual((self.work / 'sums.py').read_text(), SOURCE)
        arg = dict(task=task['task'], challenge=task['challenge'], operation_id='return', answer='fixed')
        c.tool('return_result', dict(arg, challenge='wrong'), denied=True)
        msg = c.tool('return_result', arg)
        self.assertEqual(msg['state'], 'UNVERIFIED')
        c.tool('return_result', arg, denied=True)
        record = receipt(self.state, 'case1', 'local')
        self.assertEqual((record['answer'], record['diff'], record['checks']),
                         ('fixed', patch, {'unittest': 0}))
        self.assertEqual(msg['sha256'], sha((self.state / 'case1.result').read_bytes()))
        self.stop_session()
        self.assertEqual(json.loads((self.state / 'access.json').read_bytes()), {'path': 'sums.py'})
        self.assertGreater(json.loads(metrics.read_bytes())['mcp_context_bytes'], 0)

    def test_negotiated_notifications(self):
        caps = {'experimental': {'dot-sandbox/events-v1': {}}}
        self.ready(INIT | dict(capabilities=caps, protocolVersion='2025-06-18'), prompt='Review.')
        assert self.info is not None
        self.assertEqual(self.info['protocolVersion'], '2025-06-18')
        self.assertEqual(self.info['capabilities']['experimental'], caps['experimental'])
        def read():
            assert self.proc.stdout is not None
            return json.loads(self.proc.stdout.readline())
        self.assertEqual(read()['params']['kind'], 'task.available')
        first = self.raw(dict(jsonrpc='2.0', id='op', method='tools/call', params=dict(
            name='read_task', _meta={'progressToken': 0})))
        for n, event in enumerate((first, read())):
            self.assertEqual(event['method'], 'notifications/progress')
            self.assertEqual(event['params'], dict(progressToken=0, progress=n, total=1))
        task = read()['result']['structuredContent']
        self.assertEqual(task['prompt'], 'Review.')
        event = self.raw(dict(jsonrpc='2.0', id='done', method='tools/call', params=dict(
            name='return_result', arguments=dict(operation_id='reply', task='case1',
                challenge=task['challenge'], answer='Reviewed.'))))
        self.assertEqual(event['method'], 'notifications/dot-sandbox/event')
        self.assertEqual(event['params']['kind'], 'result.recorded')
        self.assertEqual(event['params']['sha256'], read()['result']['structuredContent']['sha256'])

    def test_worker_boundary(self):
        c = self.project('''import unittest, os
class Boundary(unittest.TestCase):
    def test_policy(self):
        with self.assertRaises(PermissionError):
            open('blocked', 'w')
        with self.assertRaises(PermissionError):
            os.listdir('.')
        with self.assertRaises(PermissionError):
            os.stat('blocked')
''')
        for check in ('compile', 'unittest'):
            result = c.tool('run_check', dict(check=check, operation_id=check))
            self.assertEqual(result['exit_code'], 0, result)
        for value in ('echo', 'unittest; pwd', '../compile'):
            c.tool('run_check', dict(check=value, operation_id='x'), denied=True)

    def test_media_integrity(self):
        c = self.ready(receive=['in.txt', 'in.pdf'])
        data = b'approved text'
        arg = dict(path='in.txt', data=base64.b64encode(data).decode(), mimeType='text/plain',
                   sha256=sha(data))
        big = b'x' * (128 * 1024 + 1)
        for i, bad in enumerate([dict(data='https://invalid.invalid'), dict(sha256=sha(b'other')),
                                 dict(path='file:///tmp/x.txt'), dict(mimeType='image/png'),
                                 dict(uri='https://invalid.invalid'), dict(data='%%%%'),
                                 dict(path='in.pdf', mimeType='application/pdf'),
                                 dict(data=base64.b64encode(big).decode(), sha256=sha(big))]):
            c.tool('put_media', dict(arg, **bad, operation_id=str(i)), denied=True)
        c.tool('put_media', dict(arg, operation_id='valid'))
        c.tool('put_media', dict(arg, operation_id='replace'), denied=True)
        self.assertEqual(c.tool('get_media', dict(path='in.txt'))['data'], arg['data'])

    @unittest.skipUnless(Path('/usr/bin/ffmpeg').is_file(), 'fixture generator not present')
    def test_generated_video_image(self):
        grant = {}
        for ext, codec in [('png', 'png'), ('mp4', 'mpeg4')]:
            path = self.work / ('sample.' + ext)
            sp.run(['/usr/bin/ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'color=blue:s=16x16', '-frames:v', '1', '-threads', '1', '-c:v', codec,
                    str(path)], cwd=self.work, check=True, timeout=5, env={})
            grant[path.name] = sha(path.read_bytes())
        c = self.ready(media=grant, receive=['ret.mp4', 'ret.png'])
        for path, digest in grant.items():
            body = c.tool('get_media', dict(path=path))
            self.assertEqual(sha(base64.b64decode(body['data'])), digest)
            self.assertEqual(body['size'], (self.work / path).stat().st_size)
            dest = path.replace('sample', 'ret')
            arg = {k: body[k] for k in ('data', 'mimeType', 'sha256')}
            c.tool('put_media', dict(arg, path=dest, operation_id=dest))
            self.assertEqual(c.tool('get_media', dict(path=dest))['sha256'], digest)

    def denied_start(self):
        (self.state / 'case1.json').write_text(json.dumps(self.grant))
        p = sp.run(self.cmd, cwd=self.work, capture_output=True, timeout=5, input=b'')
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(p.stdout)
        self.assertNotIn(b'Traceback', p.stderr)

    def test_denied_snapshot(self):
        real = self.work / 'sums.py'
        self.grant.update(editable=['test_sums.py'])
        self.denied_start()
        del self.grant['editable']
        for path in ('../sums.py', 'output/x', '.env', 'secrets.json', 'missing', 'bad//leaf'):
            self.grant['files'] = {path: sha(SOURCE.encode())}
            self.denied_start()
        self.grant['files'] = {'sums.py': sha(SOURCE.encode())}
        outside = self.state.parent / 'other'
        real.rename(outside)
        real.symlink_to(outside)
        self.denied_start()
        real.unlink()
        real.hardlink_to(outside)
        self.denied_start()
        real.unlink()
        os.mkfifo(real)
        self.denied_start()
        real.unlink()
        (self.work / 'sub').symlink_to(self.state.parent, target_is_directory=True)
        self.grant['files'] = {'sub/other': sha(SOURCE.encode())}
        self.denied_start()
        for body in (b'x' * 32769, b'password = "synthetic"', b'\x00'):
            real.write_bytes(body)
            self.grant['files'] = {'sums.py': sha(body)}
            self.denied_start()
        self.assertFalse((self.state / 'case1.claim').exists())

    def test_no_replay_after_restart(self):
        c = self.ready(prompt='Read only.')
        task = c.tool('read_task', {})
        c.tool('return_result', dict(task='case1', answer='result', operation_id='first',
                                     challenge=task['challenge']))
        self.stop_session()
        self.denied_start()
        self.assertEqual(receipt(self.state, 'case1', 'local')['answer'], 'result')
        with self.assertRaises(ValueError):
            receipt(self.state, 'case1', 'other')
        (self.state / 'case1.result').write_bytes(b'{}')
        with self.assertRaises(ValueError):
            receipt(self.state, 'case1', 'local')

    def stop_session(self):
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        self.assertEqual(self.proc.wait(3), 0)

    def test_unknown_stays_claimed(self):
        c = self.ready()
        (self.work / 'sums.py').write_text('swapped')
        self.assertEqual(c.tool('read_file', dict(path='sums.py'))['content'], SOURCE)
        (self.work / 'sums.py').write_text(SOURCE)
        self.stop_session()
        self.denied_start()
        with self.assertRaises(FileNotFoundError):
            receipt(self.state, 'case1', 'local')

    def test_protocol_abuse(self):
        c = self.ready()
        for bad in ('{"id":1,"id":2}', '{', '[]', '{"n":NaN}', '{"n":"\\ud800"}'):
            self.assertIn('error', self.raw(bad))
        for key in (False, None, 1, 'x' * 129):
            self.assertIn('error', self.raw(dict(jsonrpc='2.0', method='ping', id=key)))
        for name in ('apply_patch', 'exec_command', 'run_check', 'put_media', 'return_result'):
            response = self.raw(dict(jsonrpc='2.0', method='tools/call', id=name,
                                     params=dict(name=name, arguments={})))
            self.assertEqual(response['error']['code'], -32602)
        self.assertEqual(c.send('ping', {}), {})

    def test_frame_limit(self):
        self.launch()
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write('x' * (512 * 1024))
        self.proc.stdin.flush()
        self.assertEqual(self.proc.wait(3), 0)
        self.assertEqual(self.proc.stdout.read(), '')

    def test_completed_check_wins_late_cancel(self):
        from native_mcp074.serve import Session
        from concurrent.futures import Future
        from unittest.mock import Mock
        s = Session(Mock(sealed=False))
        f = Future()
        f.set_result(dict(ok=True, exit_code=0))
        s.pending = (7, 'run_check', None, f)
        s.stop.set()
        s.reply, s.event = Mock(), Mock()
        s.complete()
        s.reply.assert_called_once()
        s.event.assert_not_called()

    def test_cancellation(self):
        caps = {'experimental': {'dot-sandbox/events-v1': {}}}
        c = self.project('import time\ntime.sleep(30)\n', init=INIT | dict(capabilities=caps))
        args = dict(check='unittest', operation_id='slow')
        progress = self.raw(dict(jsonrpc='2.0', id='slow', method='tools/call', params=dict(
            name='run_check', arguments=args, _meta={'progressToken': 'p'})))
        self.assertEqual(progress['params']['progressToken'], 'p')
        time.sleep(0.2)
        c.send('notifications/cancelled', {'requestId': 'other'}, notify=True)
        busy = self.raw(dict(jsonrpc='2.0', id='other', method='tools/call', params=dict(name='list_files')))
        self.assertEqual(busy['error']['code'], -32001)
        started = time.monotonic()
        event = self.raw(dict(jsonrpc='2.0', method='notifications/cancelled', params=dict(requestId='slow')))
        self.assertEqual(event['params']['kind'], 'operation.cancelled')
        self.assertLess(time.monotonic() - started, 1.5)
        c.tool('run_check', args, denied=True)
        self.assertEqual(c.send('ping', {}), {})

    def test_output_budget(self):
        c = self.project('print("x" * 20000)\n' + TEST)
        c.tool('run_check', dict(check='unittest', operation_id='noisy'), denied=True)
        self.assertEqual(c.send('ping', {}), {})

    def test_premature_exit_is_not_a_pass(self):
        c = self.project('import os\nos._exit(0)\n')
        c.tool('run_check', dict(check='unittest', operation_id='early'), denied=True)

    def test_pdf_return(self):
        data = bytearray(b'%PDF-1.4\n')
        offsets = []
        for obj in ('/Type /Catalog /Pages 2 0 R', '/Type /Pages /Kids [3 0 R] /Count 1',
                    '/Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources << >>'):
            offsets.append(len(data))
            data.extend(f'{len(offsets)} 0 obj\n<< {obj} >>\nendobj\n'.encode())
        start = len(data)
        data.extend(b'xref\n0 4\n0000000000 65535 f \n')
        for pos in offsets:
            data.extend(f'{pos:010d} 00000 n \n'.encode())
        data.extend(f'trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode())
        c = self.ready(receive=['blank.pdf'], prompt='Return a blank page.')
        task = c.tool('read_task', {})
        c.tool('put_media', dict(path='blank.pdf', mimeType='application/pdf', sha256=sha(data),
                                 data=base64.b64encode(data).decode(), operation_id='page'))
        c.tool('return_result', dict(task='case1', answer='page', operation_id='deliver',
                                     challenge=task['challenge']))
        blob, = receipt(self.state, 'case1', 'local')['media']
        self.assertEqual(base64.b64decode(blob['data']), data)

    def test_worker_timeout(self):
        c = self.project('while True: pass\n')
        started = time.monotonic()
        c.tool('run_check', dict(check='unittest', operation_id='spin'), denied=True)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(c.send('ping', {}), {})

    def test_existing_adapter(self):
        from autopilot.mcp_adapter import MCPAdapter, MCPConflict
        from tests.test_mcp_adapter import Guard, prepare, SOURCE as name
        work, rules = prepare()
        file = self.work / name
        file.parent.mkdir(parents=True)
        data = work.contents()[name]
        file.write_bytes(data)
        c = self.ready(files={name: sha(data)}, editable=[name])
        class Client:
            def send(self, method: str, params: dict) -> dict:
                result = c.send(method, params)
                assert isinstance(result, dict)
                return result

        class FixtureGuard(Guard):
            def acknowledge(self, intent, request_id, result_digest, response_bytes):
                return super().acknowledge(intent, request_id, result_digest, response_bytes)

        client = Client()
        adapter = MCPAdapter(client, guard=FixtureGuard(client, work.workspace_id), workspace=work, policy=rules,
                             allowed_paths=[name], allow_patch=True, max_bytes=4096)
        self.assertIn('apply_patch', adapter.discover('catalog').tools)
        self.assertEqual(adapter.read_file('before', name).content, data.decode())
        adapter.apply_patch('change', name, before='old', after='new')
        with self.assertRaises(MCPConflict):
            adapter.apply_patch('change', name, before='new', after='other')
        self.assertEqual(adapter.read_file('after', name).content, 'new\n')
        self.assertEqual(file.read_bytes(), data)

    def test_owner_review_fleet_and_recovery(self):
        from native_mcp074.fleet import Handoff
        original = sys.path.copy()
        try:
            sys.path.insert(0, str(ROOT / 'experimental' / 'workspace'))
            from experimental.workspace import fleet
        finally:
            sys.path[:] = original
        dest = self.state.parent / 'approved'
        prompt = 'Return the name of the selected file.'
        argv = [sys.executable, '-ISB', str(ROOT / 'native_mcp074' / 'prepare.py'),
                '--source', str(self.work), '--destination', str(dest), '--task', 'case1',
                '--file', 'sums.py', '--recipient', 'dot1', '--with-task', '--fleet']
        def consent(answer):
            return sp.run(argv, text=True, input=prompt + '\n1\n' + answer + '\n', capture_output=True,
                          env=dict(DOT_HOME=str(self.state.parent / 'private')), timeout=5)
        self.assertNotEqual(consent('n').returncode, 0)
        self.assertFalse(dest.exists())
        approved = consent('y')
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.state, self.work = dest / 'state', dest / 'project'
        self.assertFalse((self.work / 'test_sums.py').exists())
        self.cmd[4], self.cmd[6] = str(self.work), str(self.state)
        from unittest.mock import patch
        pause_root = dest / 'queue'
        pause_root.mkdir()
        guard = patch.object(fleet, 'ROOT', pause_root)
        guard.start()
        self.addCleanup(guard.stop)
        channel = Handoff(self.state, 'case1', 1)
        self.assertIsNone(channel.send(1, 'case1', 'wrong'))
        self.assertTrue(channel.online(1))
        self.assertNotEqual(sp.run(self.cmd, input=b'', capture_output=True, timeout=5).returncode, 0)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        fleet.init(db)
        with db:
            db.execute("INSERT INTO jobs VALUES('case1',?,'ready',NULL)", (prompt,))
            db.execute("INSERT INTO expected VALUES('case1','sums.py')")
        (pause_root / 'pause1').touch()
        fleet.tick(db, send=channel.send, online=channel.online)
        self.assertEqual(db.execute('SELECT state FROM jobs').fetchone(), ('ready',))
        self.assertEqual(db.execute('SELECT count(*) FROM fleet').fetchone(), (0,))
        self.assertFalse((self.state / 'case1.dispatch').exists())
        (pause_root / 'pause1').unlink()
        def late_pause(slot, task, question):
            (pause_root / 'pause1').touch()
            return channel.send(slot, task, question)
        fleet.tick(db, send=late_pause, online=channel.online)
        self.assertFalse((self.state / 'case1.dispatch').exists())
        channel = Handoff(self.state, 'case1', 1)
        (pause_root / 'pause1').unlink()
        fleet.tick(db, send=channel.send, online=channel.online)
        self.assertTrue((self.state / 'case1.dispatch').is_file())
        for _ in range(2):
            fleet.tick(db, send=channel.send, online=channel.online)
            self.assertEqual(db.execute('SELECT state FROM jobs').fetchone(), ('unknown',))
        self.assertFalse(channel.online(1))
        c = self.start_transport()
        c.send('initialize', INIT)
        c.send('notifications/initialized', {}, notify=True)
        task = c.tool('read_task', {})
        self.assertEqual(task['prompt'], prompt)
        answer, = c.tool('list_files', {})['files']
        c.tool('return_result', dict(task=task['task'], challenge=task['challenge'],
                                     operation_id='result', answer=answer))
        self.stop_session()
        recovered = Handoff(self.state, 'case1', 1)
        self.assertIsNone(recovered.send(3, 'case1', None))
        fleet.tick(db, send=recovered.send, online=recovered.online)
        self.assertEqual(db.execute('SELECT state, answer FROM jobs').fetchall(), [('accepted', 'sums.py')])
        self.assertEqual(db.execute('SELECT slot, recovered FROM fleet').fetchall(), [(1, 1)])
