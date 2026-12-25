"""What a real private tunnel sends to `autopilot mcp`: no initialize, reused children, stale tools, lost replies.

Set DOT_TEST_EXEC_IMAGE to a local Python image. DOT_TEST_TUNNEL_CLIENT adds a run through the official
tunnel-client binary and its local control plane. No account and no Dot are involved.
"""
import json
import os
import signal
import subprocess as sp
import time
import unittest
import urllib.error
import urllib.request

from sandbox_next.test_project_grant import FILES, IMAGE, ROOT
from sandbox_next.test_trusted_flow import NEW, PREFERENCES, REGRESSION, STORE, Case, Client

TUNNEL = os.getenv('DOT_TEST_TUNNEL_CLIENT')
KEY = 'io.modelcontextprotocol/'
META = {KEY + 'protocolVersion': '2026-07-28', KEY + 'clientCapabilities': {},
        KEY + 'clientInfo': dict(name='openai-mcp', version='1.0.0')}
SLOW = dict(regression=True, tests=[], checks=[dict(
    id='slow', stdout='True\n', argv=['python', '-c', "import time; time.sleep(4); "
                                      "print('write_text' in open('settings/store.py').read())"])])


class Raw(Client):
    """A client that never sends initialize. IDs are chosen by the test."""
    def __init__(self, case, tid, *options):
        self.proc = sp.Popen([ROOT/'dot-sandbox', 'autopilot', 'mcp', *options, tid], env=case.env,
                             stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        case.addCleanup(self.close)
        self.meta = None

    def ask(self, rid, method, **params):
        if self.meta:
            params['_meta'] = self.meta
        self.send(id=rid, method=method, params=params)

    def rpc(self, method, rid=1, **params):
        self.ask(rid, method, **params)
        reply = self.read()
        assert reply['id'] == rid, reply
        return reply.get('result') or reply['error']

    def close(self):
        if self.proc.stdin.closed:
            return
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        self.proc.wait(timeout=30)
        self.proc.stdout.close()
        self.proc.stderr.close()


class Modern(Raw):
    def __init__(self, case, tid, *options):
        super().__init__(case, tid, *options)
        self.meta = META


class Tunnel(Modern):
    """The official tunnel-client with its own in-memory control plane."""
    def __init__(self, case, tid, *options, timeout='60s'):
        self.case, self.meta = case, META
        info = case.base/'tunnel.json'
        info.unlink(missing_ok=True)
        command = ' '.join(map(str, (ROOT/'dot-sandbox', 'autopilot', 'mcp', *options, tid)))
        self.proc = sp.Popen([TUNNEL, 'dev', 'proxy', '--url-file', info, '--mcp-command', command,
                              '--response-timeout', timeout], env=case.env, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        case.addCleanup(self.close)
        for _ in range(200):
            if info.exists():
                break
            time.sleep(.1)
        self.url = json.loads(info.read_text())['mcp_url']

    def rpc(self, method, rid=1, **params):
        if self.meta:
            params['_meta'] = self.meta
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
        if self.meta:
            headers |= {'MCP-Protocol-Version': '2026-07-28', 'Mcp-Method': method}
            if 'name' in params:
                headers['Mcp-Name'] = params['name']
        body = json.dumps(dict(jsonrpc='2.0', id=rid, method=method, params=params)).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url, body, headers), timeout=90) as reply:
                data = json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            body = exc.read()  # The local control plane answers a missed deadline in plain text.
            data = json.loads(body) if body.startswith(b'{') else dict(error=dict(message=body.decode()))
        return data.get('result') or data['error']

    def close(self):
        self.proc.terminate()
        self.proc.wait(timeout=30)


class Base(Case):
    def start_mcp(self, name='app', **changes):
        plan = self.plan(name, executor='mcp', **changes)
        if not plan['tests']:
            del plan['tests']
        return self.start(plan)

    def count(self, tid, action, **fields):
        return sum(e['action'] == action and fields.items() <= (e['detail'] | dict(outcome=e['outcome'])).items()
                   for e in self.projects('activity', tid))

    def edit(self, client, path, text, key):
        sha = client.call('read_file', path=path)['sha256'] if path != NEW else ''
        return dict(path=path, sha256=sha, content=text, operation_id=key)

    def workflow(self, tid, connect):
        """read_task, inspect, edit, regression test, run_checks, export_task. Every reply after a change is lost."""
        client = connect()
        task = client.call('read_task')
        self.assertEqual((task['creatable'], task['tests']), ([NEW], [NEW]))
        self.assertIn('settings/store.py', client.call('list_files')['files'])
        self.assertTrue(client.call('search_files', query='ui.theme')['matches'])
        test = self.edit(client, NEW, REGRESSION, 'step-1')
        client.call('write_file', **test)
        self.assertFalse(client.call('run_checks')['passed'])
        self.assertTrue(client.call('run_checks')['repeated'])
        failed = client.call('export_task')
        self.assertEqual((failed['exported'], failed['repeated']), (False, True))
        store = self.edit(client, 'settings/store.py', STORE, 'step-2')
        client.call('write_file', **store)
        client = connect()
        self.assertTrue(client.call('write_file', **store)['repeated'])
        self.assertTrue(client.call('write_file', **test)['repeated'])
        client.call('write_file', **self.edit(client, 'settings/preferences.py', PREFERENCES, 'step-3'))
        passed = client.call('run_checks')
        self.assertTrue(passed['passed'])
        checks = self.count(tid, 'check')
        client = connect()
        again = client.call('run_checks')
        self.assertEqual((again['tests'], again['repeated']), (passed['tests'], True))
        self.assertEqual(self.count(tid, 'check'), checks)
        receipt = client.call('export_task')
        self.assertTrue(receipt['exported'])
        client = connect()
        self.assertEqual(client.call('export_task')['patch_sha256'], receipt['patch_sha256'])
        client.call('write_file', False, **dict(store, operation_id='late'))
        kinds = [e['kind'] for e in self.autopilot('history', tid)['events']]
        self.assertEqual((kinds.count('PROJECT_INTENT'), kinds.count('PROJECT_EXPORTED')), (1, 1))
        report, diff = self.result(tid)
        self.assertEqual((report['status'], report['patch_sha256']), ('PASSED', receipt['patch_sha256']))
        self.assertIn(NEW, diff)
        self.assertEqual((self.base/'app/settings/store.py').read_text(), FILES['settings/store.py'])


@unittest.skipUnless(IMAGE, 'requires a local Python image')
class Direct(Base):
    def reconnecting(self, tid, kind, *options):
        """Kill the previous child, as a restarted tunnel does, and start the next one."""
        last: list = []

        def connect():
            while last:
                client = last.pop()
                client.kill()
                client.close()
            last.append(kind(self, tid, *options))
            return last[0]
        return connect

    def test_whole_workflow_without_initialize(self):
        tid = self.start_mcp()
        self.workflow(tid, self.reconnecting(tid, Modern))
        self.assertTrue(self.count(tid, 'protocol', protocol='2026-07-28', outcome='ALLOWED'))
        self.assertFalse(self.count(tid, 'protocol', outcome='DENIED'))

    def test_old_tunnel_needs_the_owner_option(self):
        tid = self.start_mcp()
        client = Raw(self, tid)
        for rid, name in enumerate(('read_task', 'write_file', 'export_task')):
            self.assertEqual(client.rpc('tools/call', rid, name=name, arguments={})['message'], 'Invalid lifecycle')
        self.assertEqual(client.rpc('tools/list', 9)['code'], -32600)
        client.close()
        self.assertEqual(self.count(tid, 'protocol', protocol='call without initialize', outcome='DENIED'), 1)
        self.workflow(tid, self.reconnecting(tid, Raw, '--legacy-tunnel'))
        self.assertTrue(self.count(tid, 'protocol', protocol='call without initialize', outcome='ALLOWED'))

    def test_old_tunnel_reuses_one_child(self):
        tid = self.start_mcp()
        client = Raw(self, tid, '--legacy-tunnel')
        hello = dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='t', version='1'))
        for _ in range(2):  # Discovery, then the conversation. Both start their IDs at 1.
            self.assertEqual(client.rpc('initialize', 1, **hello)['protocolVersion'], '2025-06-18')
            client.send(method='notifications/initialized')
            self.assertTrue(client.rpc('tools/list', 2)['tools'])
            client.call('read_task')
        client.close()
        strict = Client(self, tid)
        strict.send(id=7, method='initialize', params=hello)
        self.assertEqual(strict.read()['error']['message'], 'Invalid lifecycle')

    def test_the_option_needs_private_pipes_and_a_valid_grant(self):
        tid = self.start_mcp()
        command = [ROOT/'dot-sandbox', 'autopilot', 'mcp', '--legacy-tunnel', tid]
        refused = sp.run(command, env=self.env, stdin=sp.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(refused.returncode, 5)
        self.assertIn('private pipes', refused.stderr)
        for kind, options in ((Modern, ()), (Raw, ('--legacy-tunnel',))):
            client = kind(self, tid, *options)
            client.call('read_task')
            client.call('read_file', False, path='notes.txt')
            client.call('write_file', False, path='settings/__init__.py', sha256='', content='x', operation_id='o')
            client.close()
        self.projects('stop', 'task', 'app-fix')
        for kind, options in ((Modern, ()), (Raw, ('--legacy-tunnel',))):
            client = kind(self, tid, *options)
            self.assertEqual(client.proc.wait(timeout=60), 5)
            self.assertIn(b'revoked', client.proc.stderr.read())

    def test_tools_of_another_server(self):
        """The client still shows the tools of the Coding Tools MCP that used this tunnel before."""
        tid = self.start_mcp()
        client = Modern(self, tid)
        for name, args in (('exec_command', dict(cmd='id')), ('apply_patch', dict(patch='x')), ('list_dir', {})):
            refused = client.rpc('tools/call', name=name, arguments=args)
            self.assertEqual(refused['code'], -32602)
            self.assertIn('Refresh the tools', refused['message'])
            self.assertIn('read_task', refused['data']['tools'])
        before = client.call('list_files')
        for name, args in (('read_file', dict(path='settings/store.py', max_bytes=100)), ('list_files', dict(path='.')),
                           ('write_file', dict(path='settings/store.py', content='x')), ('git_diff', dict(staged=True))):
            self.assertIn(f'{name} needs exactly', client.call(name, False, **args)['error'])
        self.assertEqual(client.call('list_files'), before)
        listed = client.rpc('tools/list')
        self.assertEqual((listed['ttlMs'], listed['cacheScope'], listed['resultType']), (0, 'private', 'complete'))
        self.assertEqual(self.count(tid, 'protocol', protocol='tools of another server'), 1)
        self.assertEqual(self.count(tid, 'change'), 0)

    def test_interrupted_check_and_busy_session(self):
        tid = self.start_mcp(**SLOW)
        client = Modern(self, tid)
        client.call('write_file', **self.edit(client, 'settings/store.py', STORE, 'c1'))
        client.ask('first', 'tools/call', name='run_checks', arguments={})
        self.assertIn('still running', client.call('run_checks', False)['error'])
        self.assertIn('still running', client.call('export_task', False)['error'])
        reply = client.read()
        self.assertEqual((reply['id'], reply['result']['structuredContent']['passed']), ('first', True))
        self.assertTrue(client.call('run_checks')['repeated'])
        # Only a new operation_id runs the same copy again, once.
        done = self.count(tid, 'check')
        self.assertNotIn('repeated', client.call('run_checks', operation_id='again'))
        self.assertTrue(client.call('run_checks', operation_id='again')['repeated'])
        self.assertEqual(self.count(tid, 'check'), done + 1)
        client.call('write_file', **self.edit(client, 'settings/preferences.py', PREFERENCES, 'c2'))
        self.assertIn('earlier version', client.call('run_checks', False, operation_id='again')['error'])
        client.ask(5, 'tools/call', name='run_checks', arguments={})
        time.sleep(1.5)
        client.kill()
        client = Modern(self, tid)
        self.assertEqual(client.call('task_status')['state'], 'RUNNING')
        self.assertFalse(self.containers(tid))
        self.assertNotIn('repeated', client.call('run_checks'))
        client.call('cancel_task')
        self.assertEqual(client.call('cancel_task')['state'], 'CANCELLED')


@unittest.skipUnless(IMAGE and TUNNEL, 'Set DOT_TEST_EXEC_IMAGE, and DOT_TEST_TUNNEL_CLIENT to the official tunnel-client binary')
class OfficialClient(Base):
    def version(self):
        text = sp.run([TUNNEL, '--version'], capture_output=True, text=True, check=True).stdout
        return tuple(map(int, text.split('+')[0].strip().split('.')))

    def test_whole_workflow_through_the_tunnel(self):
        tid = self.start_mcp()
        last: list = []

        def connect():
            while last:
                last.pop().close()
            last.append(Tunnel(self, tid))
            return last[0]
        self.workflow(tid, connect)

    def test_call_without_initialize_or_metadata(self):
        """Since 0.0.15 the tunnel client refuses it. Older ones pass it on, which the owner has to allow."""
        tid = self.start_mcp()
        client = Tunnel(self, tid)
        client.meta = None
        refused = client.rpc('tools/call', name='read_task', arguments={})
        client.close()
        if self.version() >= (0, 0, 15):
            self.assertEqual(refused['data']['error_type'], 'mcp_initialization_required')
            self.assertFalse(self.count(tid, 'protocol'))
            return
        self.assertEqual(refused['message'], 'Invalid lifecycle')
        client = Tunnel(self, tid, '--legacy-tunnel')
        client.meta = None
        client.call('write_file', **self.edit(client, 'settings/store.py', STORE, 'o1'))
        self.assertTrue(self.count(tid, 'protocol', protocol='call without initialize', outcome='ALLOWED'))

    def test_tunnel_restarts_a_lost_child(self):
        if self.version() < (0, 0, 19):
            self.skipTest('This tunnel client does not restart its server')
        tid = self.start_mcp()
        client = Tunnel(self, tid)
        store = self.edit(client, 'settings/store.py', STORE, 'r1')
        client.call('write_file', **store)
        found = sp.run(['pgrep', '-f', 'autopilot mcp ' + tid], capture_output=True, text=True, check=True).stdout
        children = {int(pid) for pid in found.split()} - {client.proc.pid}
        self.assertTrue(children)
        for pid in children:
            os.kill(pid, signal.SIGKILL)
        for _ in range(60):
            try:
                if client.call('write_file', **store)['repeated']:
                    break
            except (KeyError, AssertionError, OSError):
                time.sleep(.5)
        else:
            self.fail('The restarted child did not answer')
        self.assertEqual(self.count(tid, 'change', outcome='ALLOWED', operation='write_file'), 2)
        self.assertEqual(self.count(tid, 'change', repeated=True), 1)
        self.assertEqual(self.count(tid, 'change', repeated=False), 1)

    def test_response_deadline_does_not_repeat_work(self):
        tid = self.start_mcp(**SLOW)
        client = Tunnel(self, tid, timeout='3s')
        end = time.monotonic() + 60
        while self.autopilot('inspect', tid)['state'] != 'RUNNING':  # The baseline is slower than the deadline.
            self.assertLess(time.monotonic(), end)
            time.sleep(.2)
        client.call('write_file', **self.edit(client, 'settings/store.py', STORE, 'd1'))
        done = self.count(tid, 'check')
        self.assertIn('message', client.rpc('tools/call', name='run_checks', arguments={}))
        time.sleep(6)
        self.assertTrue(client.call('run_checks')['repeated'])
        self.assertEqual(self.count(tid, 'check'), done + 1)


def load_tests(loader, _tests, _pattern):
    """Skip the cases inherited from the shared helper class."""
    suite = unittest.TestSuite()
    inherited = set(loader.getTestCaseNames(Case))
    for case in (Direct, OfficialClient):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name not in inherited)
    return suite


if __name__ == '__main__':
    unittest.main()
