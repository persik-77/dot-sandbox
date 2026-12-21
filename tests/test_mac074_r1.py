"""Local Provider lifecycle against a loopback page. Not live Dot."""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / 'tests/fixture_r1.html').read_bytes()
MODE = {'value': 'normal'}
STATE = {'sends': 0, 'upload': None}


def png_bytes():
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    raw = b'\x00\xff\x00\x00'
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def _send(self, body, content_type):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/mode':
            self._send(MODE['value'].encode(), 'text/plain')
        elif self.path == '/thread':
            self._send(HTML, 'text/html; charset=utf-8')
        elif self.path == '/sends':
            self._send(str(STATE['sends']).encode(), 'text/plain')
        elif self.path == '/upload':
            self._send(json.dumps(STATE['upload']).encode(), 'application/json')
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length)
        if self.path == '/sent':
            STATE['sends'] += 1
            self._send(b'ok', 'text/plain')
        elif self.path == '/upload':
            STATE['upload'] = json.loads(body.decode())
            self._send(b'ok', 'text/plain')
        else:
            self.send_error(404)


def free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin only')
class ProviderLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        STATE['sends'] = 0
        STATE['upload'] = None
        MODE['value'] = 'normal'
        cls.page_port = free_port()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', cls.page_port), Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.home = Path(tempfile.mkdtemp(prefix='mac074-r1-', dir='/tmp')).resolve()
        os.chmod(cls.home, 0o700)
        cls.port = free_port()
        cls.env = os.environ.copy()
        cls.env.update({
            'DOT_HOME': str(cls.home),
            'DOT_PORT': str(cls.port),
            'DOT_PROVIDER_TEST': '1',
            'DOT_PROVIDER_TEST_PAGE': f'http://127.0.0.1:{cls.page_port}/thread',
        })
        python = ROOT / '.venv074/bin/python'
        cls.python = str(python if python.exists() else sys.executable)
        setup = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'setup'],
                               cwd=ROOT, env=cls.env, capture_output=True, text=True)
        if setup.returncode != 0:
            raise RuntimeError(setup.stderr or setup.stdout)
        cls.key = (cls.home / 'key').read_text().strip()
        cls.server = None
        cls.start_server()

    @classmethod
    def start_server(cls):
        if getattr(cls, 'log', None):
            cls.log.close()
        cls.log = open(cls.home / 'serve.log', 'ab')
        cls.server = subprocess.Popen(
            [cls.python, '-IB', str(ROOT / 'tests' / 'port074_local.py'), 'provider', 'serve'],
            cwd=ROOT, env=cls.env, stdout=cls.log, stderr=cls.log)
        deadline = time.time() + 50
        while time.time() < deadline:
            if cls.server.poll() is not None:
                raise RuntimeError('serve exited: ' + (cls.home / 'serve.log').read_text(errors='replace')[-2000:])
            try:
                health = cls.health()
                if health.get('server') is True and health.get('browser') is True and (
                        health.get('ready') is True or health.get('pending_verification') is True):
                    return
            except Exception:
                pass
            time.sleep(0.4)
        raise RuntimeError('provider not ready: ' + (cls.home / 'serve.log').read_text(errors='replace')[-2000:])

    @classmethod
    def health(cls):
        req = urllib.request.Request(f'http://127.0.0.1:{cls.port}/health',
                                     headers={'Authorization': 'Bearer ' + cls.key})
        with urllib.request.urlopen(req, timeout=4) as reply:
            return json.loads(reply.read().decode())

    @classmethod
    def chat(cls, text, stream=False, tools=None, timeout=50, messages=None, images=None):
        content = text
        if images:
            content = [{'type': 'text', 'text': text},
                       {'type': 'image_url', 'image_url': {'url': images}}]
        body = {'model': 'astra-6.2-ultra',
                'messages': messages or [{'role': 'user', 'content': content}],
                'stream': stream}
        if tools:
            body['tools'] = tools
        data = json.dumps(body).encode()
        req = urllib.request.Request(
            f'http://127.0.0.1:{cls.port}/v1/chat/completions', data=data,
            headers={'Authorization': 'Bearer ' + cls.key, 'Content-Type': 'application/json',
                     'Idempotency-Key': os.urandom(8).hex(), 'X-Dot-Binding': 'r1-local'})
        return urllib.request.urlopen(req, timeout=timeout)

    @classmethod
    def sends(cls):
        with urllib.request.urlopen(f'http://127.0.0.1:{cls.page_port}/sends', timeout=3) as reply:
            return int(reply.read().decode())

    @classmethod
    def tearDownClass(cls):
        if cls.server and cls.server.poll() is None:
            cls.server.terminate()
            try:
                cls.server.wait(timeout=12)
            except subprocess.TimeoutExpired:
                cls.server.kill()
                cls.server.wait(timeout=4)
        if getattr(cls, 'log', None):
            cls.log.close()
        cls.httpd.shutdown()

    def test_health_ready_from_browser(self):
        health = self.health()
        self.assertTrue(health['ready'])
        self.assertTrue(health['browser'])
        self.assertTrue(health['authorized'])

    def test_fresh_reply_not_in_prompt(self):
        prompt = 'reply with a fresh token'
        with self.chat(prompt) as reply:
            payload = json.loads(reply.read().decode())
        text = payload['choices'][0]['message']['content']
        self.assertRegex(text, r'^R[0-9a-f]+$')
        self.assertNotIn(text, prompt)

    def test_streaming_prefix_before_completion(self):
        started = time.time()
        first = None
        chunks = []
        with self.chat('stream a fresh token', stream=True) as reply:
            while True:
                line = reply.readline()
                if not line:
                    break
                if line.startswith(b'data: ') and line.strip() != b'data: [DONE]':
                    chunks.append(line)
                    if first is None and b'"content"' in line:
                        first = time.time()
        finished = time.time()
        self.assertIsNotNone(first)
        self.assertGreaterEqual(finished - first, 0.4)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertLess(first - started, 30)

    def test_tool_continuation_shape(self):
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object', 'properties': {'q': {'type': 'string'}}}}}]
        with self.chat('call the tool', tools=tools) as reply:
            payload = json.loads(reply.read().decode())
        message = payload['choices'][0]['message']
        calls = message['tool_calls']
        self.assertEqual(calls[0]['function']['name'], 'lookup')
        follow = [
            {'role': 'user', 'content': 'call the tool'},
            {'role': 'assistant', 'content': None, 'tool_calls': calls},
            {'role': 'tool', 'tool_call_id': calls[0]['id'], 'content': 'found'},
        ]
        with self.chat('unused', tools=tools, messages=follow) as reply:
            done = json.loads(reply.read().decode())
        text = done['choices'][0]['message']['content']
        self.assertRegex(text, r'^R[0-9a-f]+$')

    def test_vision_upload_byte_readback(self):
        raw = png_bytes()
        uri = 'data:image/png;base64,' + base64.b64encode(raw).decode()
        sys.path.insert(0, str(ROOT / 'provider061'))
        import vision070
        prepared = vision070.prepare_image(uri)
        with self.chat('describe the image', images=uri) as reply:
            payload = json.loads(reply.read().decode())
        text = payload['choices'][0]['message']['content']
        self.assertRegex(text, r'^R[0-9a-f]+$')
        with urllib.request.urlopen(f'http://127.0.0.1:{self.page_port}/upload', timeout=3) as reply:
            uploaded = json.loads(reply.read().decode())
        self.assertTrue(uploaded['name'].startswith('vision-') and uploaded['name'].endswith('.png'))
        self.assertEqual(uploaded['size'], len(prepared['buffer']))
        self.assertEqual(uploaded['hash'], hashlib.sha256(prepared['buffer']).hexdigest())

    def test_existing_history_isolated(self):
        with self.chat('first isolated turn') as reply:
            first = json.loads(reply.read().decode())['choices'][0]['message']['content']
        with self.chat('second turn stays separate') as reply:
            text = json.loads(reply.read().decode())['choices'][0]['message']['content']
        self.assertNotIn(first, text)
        self.assertNotIn('old history', text)
        self.assertTrue((self.home / 'existing-boundary').is_file())

    def test_zx_unique_tab_required(self):
        port_file = self.home / 'browser' / 'DevToolsActivePort'
        port = int(port_file.read_text().splitlines()[0])
        script = (
            'import asyncio\n'
            'from playwright.async_api import async_playwright\n'
            'async def main():\n'
            '    p = await async_playwright().start()\n'
            f'    browser = await p.chromium.connect_over_cdp("http://127.0.0.1:{port}")\n'
            '    page = await browser.contexts[0].new_page()\n'
            f'    await page.goto("http://127.0.0.1:{self.page_port}/thread")\n'
            '    await p.stop()\n'
            'asyncio.run(main())\n'
        )
        before = self.sends()
        subprocess.run([self.python, '-c', script], check=True, timeout=20)
        health = self.health()
        self.assertFalse(health['ready'])
        with self.assertRaises(urllib.error.HTTPError):
            with self.chat('second tab must fail', timeout=20) as reply:
                reply.read()
        self.assertEqual(self.sends(), before)
        close = (
            'import asyncio\n'
            'from playwright.async_api import async_playwright\n'
            'async def main():\n'
            '    p = await async_playwright().start()\n'
            f'    browser = await p.chromium.connect_over_cdp("http://127.0.0.1:{port}")\n'
            '    pages = browser.contexts[0].pages\n'
            '    for extra in pages[1:]:\n'
            '        await extra.close()\n'
            '    await p.stop()\n'
            'asyncio.run(main())\n'
        )
        subprocess.run([self.python, '-c', close], check=True, timeout=20)
        self.assertEqual(self.sends(), before)

    def test_stop_and_restart(self):
        self.server.terminate()
        self.server.wait(timeout=12)
        time.sleep(1)
        with self.assertRaises(Exception):
            self.health()
        type(self).start_server()
        self.assertTrue(self.health()['ready'])

    def test_zw_uncertain_delivery_submits_once(self):
        MODE['value'] = 'uncertain'
        before = self.sends()
        with self.assertRaises(Exception):
            with self.chat('uncertain click', timeout=20) as reply:
                reply.read()
        self.assertEqual(self.sends(), before + 1)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            with self.chat('must not resubmit', timeout=10) as reply:
                reply.read()
        self.assertIn(caught.exception.code, (409, 503))
        self.assertEqual(self.sends(), before + 1)
        self.server.terminate()
        self.server.wait(timeout=12)
        time.sleep(1)
        type(self).start_server()
        health = self.health()
        self.assertTrue(health['pending_verification'])
        with self.assertRaises(urllib.error.HTTPError):
            with self.chat('must not resubmit after reconnect', timeout=10) as reply:
                reply.read()
        self.assertEqual(self.sends(), before + 1)
        MODE['value'] = 'normal'

    def test_zy_unavailable_backend_fails_closed(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        try:
            with self.assertRaises(Exception):
                with self.chat('backend gone', timeout=15) as reply:
                    reply.read()
        finally:
            time.sleep(0.2)
            type(self).httpd = ThreadingHTTPServer(('127.0.0.1', self.page_port), Handler)
            type(self).httpd.allow_reuse_address = True
            type(self).thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
            type(self).thread.start()


class ProductionGuards(unittest.TestCase):
    def test_loopback_rejected_without_test_mode(self):
        env = os.environ.copy()
        env.pop('DOT_PROVIDER_TEST', None)
        env.pop('DOT_PROVIDER_TEST_PAGE', None)
        code = (
            'import binding071\n'
            'assert binding071.test_origin() is None\n'
            'assert binding071.allowed("http://127.0.0.1:9/thread") is False\n'
            'assert binding071.DOT.fullmatch("https://chatgpt.com/dots/abc")\n'
        )
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT / 'provider061', env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_provider_up_requires_terminal_and_rejects_test_injection(self):
        home = Path(tempfile.mkdtemp(prefix='mac074-r1-guard-', dir='/tmp')).resolve()
        os.chmod(home, 0o700)
        env = os.environ.copy()
        env.update({'DOT_HOME': str(home), 'DOT_PORT': str(free_port())})
        setup = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'setup'],
                               cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        up = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'up'],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(up.returncode, 0)
        env['DOT_PROVIDER_TEST'] = '1'
        env['DOT_PROVIDER_TEST_PAGE'] = 'http://127.0.0.1:9/thread'
        blocked = subprocess.run([str(ROOT / 'dot-sandbox'), 'provider', 'up'],
                                 cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('sign-in', (blocked.stderr + blocked.stdout).lower())


if __name__ == '__main__':
    unittest.main()
