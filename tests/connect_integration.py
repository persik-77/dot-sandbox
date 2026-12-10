#!/usr/bin/env python3
"""Exercise connect with real Docker and a loopback-only fake tunnel-client."""
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import pty
import select
import signal
import stat
import subprocess as sp
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOT = [sys.executable, '-I', '-B', str(ROOT / 'dot.py'), 'connect']
TUNNEL = b'tunnel_0123456789abcdef0123456789abcdef'
GOOD = b'fixture-runtime-accepted'
REJECTED = b'fixture-runtime-rejected'
MOCK = r'''#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os, pathlib, shlex, subprocess, sys
args = sys.argv[1:]
key = os.environ['CONTROL_PLANE_API_KEY']
assert key not in args and 'LOG_HTTP_RAW_UNSAFE' not in os.environ and 'OPENAI_ADMIN_KEY' not in os.environ
profile = pathlib.Path(args[args.index('--profile-dir') + 1])
if args[0] == 'init':
    command = args[args.index('--mcp-command') + 1]
    assert command.startswith('env -u CONTROL_PLANE_API_KEY DOT_SANDBOX_IMAGE=')
    assert command.endswith(('/demo/workspace', '/prepared/workspace'))
    if command.endswith('/prepared/workspace'):
        calls = [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
                'name': 'read_file', 'arguments': {'path': 'TASK.md'}}},
        ]
        with subprocess.Popen(shlex.split(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as mcp:
            for call in calls:
                mcp.stdin.write(json.dumps(call) + '\n')
                mcp.stdin.flush()
                if 'id' in call:
                    result = json.loads(mcp.stdout.readline())['result']
            mcp.stdin.close()
            assert mcp.wait(timeout=7) == 0
        assert not result.get('isError') and 'fixture task' in json.dumps(result)
    print(key)  # Deliberately noisy fixture: the wizard must never forward this.
    (profile / 'init.ok').touch()
elif args[0] == 'doctor':
    assert (profile / 'init.ok').exists()
    (profile / 'doctor.ok').touch()
elif args[0] == 'run':
    assert (profile / 'doctor.ok').exists() and '--control-plane.poll-channel=main' in args
    assert args[args.index('--health.listen-addr') + 1] == '127.0.0.1:0'
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            good = key == 'fixture-runtime-accepted'
            if self.path == '/health/control-plane':
                body = json.dumps({'component': 'control-plane', 'status': 'ok' if good else 'degraded',
                    'details': {'last_success': '2026-01-01T00:00:00Z', 'consecutive_failures': 0} if good
                    else {'http_status': 403, 'consecutive_failures': 1}}).encode()
            elif self.path == '/readyz':
                body = b'ready'  # 200 even with rejected auth, like a local startup gate.
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        url_file = pathlib.Path(args[args.index('--health.url-file') + 1])
        url_file.write_text('http://127.0.0.1:%s' % server.server_port)
        (profile / 'pid').write_text(str(os.getpid()))
        server.serve_forever()
else:
    raise SystemExit(2)
'''


class Terminal:
    def __init__(self, process, master):
        self.process, self.master = process, master
        self.output = bytearray()

    def until(self, text):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if text in self.output:
                return
            if select.select([self.master], [], [], .2)[0]:
                try:
                    data = os.read(self.master, 4096)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                self.output.extend(data)
        raise AssertionError(f'No expected prompt/status: {text!r}; received {self.output!r}')

    def enter(self, value):
        os.write(self.master, value + b'\n')


class ConnectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='dot-connect-test-')
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name)
        fake = path / 'tunnel-client'
        fake.write_text(MOCK)
        fake.chmod(0o700)
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(path / 'config'), PATH=f'{path}:{os.environ["PATH"]}',
                        LOG_HTTP_RAW_UNSAFE='true', OPENAI_ADMIN_KEY='fake-admin-must-not-be-inherited')
        self.state = path / 'config' / 'dot-sandbox'

    @contextmanager
    def terminal(self, *args):
        master, slave = pty.openpty()
        p = sp.Popen([*DOT, *args], env=self.env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        try:
            yield Terminal(p, master)
        finally:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
            try:
                p.wait(timeout=12)
            except sp.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)
            os.close(master)

    def test_setup_resume_denied_rotation_and_cleanup(self):
        config = self.state / 'settings.secret'
        with self.terminal() as terminal:
            terminal.until(b'Tunnel ID (hidden):')
            terminal.enter(TUNNEL)
            terminal.until(b'Platform runtime key (hidden):')
            terminal.enter(GOOD)
            terminal.until(b'Tunnel ready and OpenAI polling succeeded')
            terminal.until(b'Add custom MCP server')
            self.assertNotIn(GOOD, terminal.output)
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
            self.assertEqual(json.loads(config.read_text())['runtime_key'].encode(), GOOD)
            photo, = self.state.glob('run-*/pid')
            child_pid = int(photo.read_text())
            parallel = sp.run(DOT, env=self.env, capture_output=True, timeout=8)
            self.assertEqual(parallel.returncode, 1)
            self.assertIn(b'already running', parallel.stderr)
        self.assertFalse(Path(f'/proc/{child_pid}').exists())
        self.assertFalse(list(self.state.glob('run-*')))
        stamp = config.stat().st_mtime_ns
        with self.terminal() as second:
            second.until(b'Tunnel ready and OpenAI polling succeeded')
            self.assertNotIn(b'(hidden)', second.output)
        self.assertEqual(config.stat().st_mtime_ns, stamp)
        with self.terminal('--reconfigure') as denied:
            denied.until(b'Tunnel ID (hidden):')
            denied.enter(TUNNEL)
            denied.until(b'Platform runtime key (hidden):')
            denied.enter(REJECTED)
            denied.until(b'OpenAI rejected the runtime key or tunnel')
            self.assertNotIn(b'Tunnel ready', denied.output)
            self.assertNotIn(REJECTED, denied.output)
            self.assertEqual(denied.process.wait(timeout=5), 1)
        self.assertEqual(config.stat().st_mtime_ns, stamp)
        self.assertEqual(json.loads(config.read_text())['runtime_key'].encode(), GOOD)
        self.assertFalse(list(self.state.glob('run-*')))

    def test_non_interactive_setup_refuses_prompt(self):
        p = sp.run(DOT, stdin=sp.DEVNULL, env=self.env, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b'interactive terminal', p.stderr)
        self.assertFalse((self.state / 'settings.secret').exists())

    def test_prepared_task_and_reject_arbitrary_directory(self):
        path = Path(self.tmp.name)
        children = [path, ROOT]
        for directory in children:
            rejected = sp.run([*DOT, '--task', str(directory)], env=self.env, capture_output=True, timeout=15)
            self.assertEqual(rejected.returncode, 1)
            self.assertIn(b'Not a protected task from prepare/demo', rejected.stderr)
        task = path / 'prepared'
        sp.run([*DOT[:-1], 'prepare', str(ROOT), str(task), '--include', 'dot.py',
                '--task', 'fixture task', '--check', 'test -f dot.py'], check=True, capture_output=True, timeout=15)
        with self.terminal('--task', str(task)) as terminal:
            terminal.until(b'Tunnel ID (hidden):')
            terminal.enter(TUNNEL)
            terminal.until(b'Platform runtime key (hidden):')
            terminal.enter(GOOD)
            terminal.until(b'Read TASK.md and summarize')
            self.assertFalse((self.state / 'demo').exists())
            self.assertNotIn(GOOD, terminal.output)

    def test_rejects_symlink_for_saved_secret(self):
        self.state.mkdir(mode=0o700, parents=True)
        target = self.state / 'owner-file'
        target.write_text('unrelated')
        (self.state / 'settings.secret').symlink_to(target)
        p = sp.run(DOT, stdin=sp.DEVNULL, env=self.env, capture_output=True, timeout=12)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(target.read_text(), 'unrelated')
        self.assertNotIn(b'Tunnel ready', p.stdout)


if __name__ == '__main__':
    unittest.main()
