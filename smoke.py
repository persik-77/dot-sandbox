#!/usr/bin/env python3
"""Exercise the isolated local MCP candidate. No remote connections or secrets."""
import json
import os
from pathlib import Path
import selectors
import subprocess as sp
import tempfile

IMAGE = os.environ.get("DOT_SANDBOX_IMAGE", "dot-sandbox:local")
BOUNDARY_ARGS = ['--network=none', '--read-only', '--cap-drop=ALL',
                 '--security-opt=no-new-privileges', '--pids-limit=64',
                 '--memory=256m', '--cpus=1', '--user=65532:65532',
                 '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=256m']
SOURCE = 'def total(a, b):\n    return a - b\n'
FIXED = 'def total(a, b):\n    return a + b\n'
TEST = ('import unittest\nfrom sums import total\n\n'
        'class SumTest(unittest.TestCase):\n'
        '    def test_total(self):\n'
        '        self.assertEqual(total(3, 5), 8)\n')


def docker(work, extra, *, entry=None):
    args = ['docker', 'run', '--rm', '--pull=never', '-i', *BOUNDARY_ARGS,
            '--mount', f'type=bind,src={work},dst=/workspace']
    if entry:
        args += ['--entrypoint', entry]
    return [*args, IMAGE, *extra]


class Protocol:
    def __init__(self, process):
        self.process = process
        self.ready = selectors.DefaultSelector()
        self.ready.register(process.stdout, selectors.EVENT_READ)
        self.serial = 0

    def send(self, method, params, *, notify=False):
        request = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if not notify:
            self.serial += 1
            request['id'] = self.serial
        self.process.stdin.write(json.dumps(request) + '\n')
        self.process.stdin.flush()
        if notify:
            return
        assert self.ready.select(timeout=20), f'No response: {method}'
        line = self.process.stdout.readline()
        assert line, f'MCP exited at {method}'
        message = json.loads(line)
        assert message.get('id') == self.serial and 'error' not in message, message
        return message['result']

    def tool(self, name, args, *, denied=False):
        result = self.send('tools/call', {'name': name, 'arguments': args})
        assert bool(result.get('isError')) == denied, (name, result)
        return result['structuredContent']


def git(args, work):
    return sp.check_output(['git', '-c', f'safe.directory={work}', '-c', 'maintenance.auto=false',
                            '-c', 'gc.auto=0', '-C', str(work), *args], text=True)


def verify():
    with tempfile.TemporaryDirectory(prefix='mcp-verify-') as folder:
        parent = Path(folder)
        work = parent / 'repo'
        work.mkdir()
        (parent / 'host-only.txt').write_text('outside fixture\n')
        (work / 'sums.py').write_text(SOURCE)
        (work / 'test_sums.py').write_text(TEST)
        git(['init', '-q', '-b', 'main'], work)
        git(['add', 'sums.py', 'test_sums.py'], work)
        git(['-c', 'user.name=Sandbox fixture', '-c', 'user.email=sandbox@example.invalid',
             'commit', '-qm', 'Fixture with a regression'], work)
        for p in (work, *work.rglob('*')):
            os.chown(p, 65532, 65532)
        print('Fixture and clean Git baseline created', flush=True)
        launch = ['sh', str(Path(__file__).resolve().with_name('run.sh')), str(work)]
        with sp.Popen(launch, stdin=sp.PIPE, stdout=sp.PIPE, text=True) as process:
            try:
                c = Protocol(process)
                init = c.send('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                                             'clientInfo': {'name': 'dot-isolation-check', 'version': '1'}})
                c.send('notifications/initialized', {}, notify=True)
                tools = {t['name']: t for t in c.send('tools/list', {})['tools']}
                assert {'read_file', 'apply_patch', 'exec_command', 'git_status', 'git_diff'} <= tools.keys()
                first = c.tool('read_file', {'path': 'sums.py'})
                assert 'return a - b' in json.dumps(first)
                arg = tools['apply_patch']['inputSchema']['required'][0]
                failure = c.tool('exec_command', {'cmd': 'python -B -m unittest -q', 'workdir': '.'})
                assert failure['exit_code'] == 1 and 'AssertionError' in json.dumps(failure)
                patch = ('*** Begin Patch\n*** Update File: sums.py\n@@\n def total(a, b):\n'
                         '-    return a - b\n+    return a + b\n*** End Patch\n')
                c.tool('apply_patch', {arg: patch})
                assert (work / 'sums.py').read_text() == FIXED
                passed = c.tool('exec_command', {'cmd': 'python -B -m unittest -q', 'workdir': '.'})
                assert passed['exit_code'] == 0 and 'Ran 1 test' in json.dumps(passed)
                status = c.tool('git_status', {'path': '.'})
                diff = c.tool('git_diff', {'path': '.'})
                assert 'sums.py' in json.dumps(status) and '+    return a + b' in json.dumps(diff)
                c.tool('read_file', {'path': '../host-only.txt'}, denied=True)
                change = '*** Begin Patch\n*** Add File: ../outside.txt\n+denied\n*** End Patch\n'
                c.tool('apply_patch', {arg: change}, denied=True)
                assert not (parent / 'outside.txt').exists()
                exact_diff = git(['diff', '--', 'sums.py'], work)
                assert '+    return a + b' in exact_diff
                assert git(['status', '--porcelain'], work).splitlines() == [' M sums.py']
                print(f'MCP {init["serverInfo"]["version"]}: {len(tools)} tools; read -> failing test -> patch -> passing test -> Git diff; outside read and patch denied', flush=True)
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=8)
                except sp.TimeoutExpired:
                    process.terminate()
        probe = '''
from pathlib import Path
import os, socket
assert os.geteuid() == 65532
assert not Path('/var/run/docker.sock').exists()
assert socket.if_nameindex() == [(1, 'lo')]
mounts = [x.split() for x in Path('/proc/self/mountinfo').read_text().splitlines()]
assert 'ro' in next(x[5].split(',') for x in mounts if x[4] == '/')
assert '/root' not in {x[4] for x in mounts}
try:
    Path('/etc/dot-sandbox-host-fixture').read_bytes()
except (FileNotFoundError, PermissionError):
    pass
else:
    raise AssertionError('Host build source readable')
assert not Path('/host-only.txt').exists()
print('Container: non-root; read-only root; loopback only; host files and Docker socket unavailable')
'''
        print(sp.check_output(docker(work, ['-c', probe], entry='python'), text=True, timeout=16).strip())
        print(exact_diff, end='')


if __name__ == "__main__":
    verify()
