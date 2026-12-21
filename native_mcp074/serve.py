"""Opt-in single-task MCP stdio server. Run with python -ISB /trusted/.../serve.py."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import select
import sys
from threading import Event
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from native_mcp074.workspace import FRAME, Workspace, decode, encode, require

VERSIONS = ('2025-11-25', '2025-06-18')
EVENTS = 'dot-sandbox/events-v1'


def send(**fields):
    line = encode(dict(jsonrpc='2.0', **fields)) + b'\n'
    if len(line) > FRAME:
        return error(fields.get('id'), -32603, 'Response too large')
    view = memoryview(line)
    deadline = time.monotonic() + 5
    while view:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([], [1], [], left)[1]:
            raise TimeoutError
        view = view[os.write(1, view):]


def error(rid, code, message):
    send(id=rid, error=dict(code=code, message=message))


def valid_id(key):
    return ((type(key) is int and abs(key) < 2**53)
            or (type(key) is str and len(key.encode()) <= 128))


class Session:
    def __init__(self, work):
        self.work = work
        self.phase = 'new'
        self.ids = set()
        self.events = False
        self.pending = None
        self.stop = Event()

    def event(self, kind, **params):
        if self.events:
            send(method='notifications/dot-sandbox/event',
                 params=dict(kind=kind, task=self.work.task, **params))

    def tool(self, rid, name, args, token):
        if self.pending:
            return error(rid, -32001, 'Task busy')
        if token is not None:
            send(method='notifications/progress', params=dict(progressToken=token, progress=0, total=1))
        if name in ('run_check', 'git_diff', 'return_result'):
            self.stop.clear()
            self.pending = (rid, name, token, self.pool.submit(self.execute, name, args))
        else:
            self.reply(rid, name, token, self.execute(name, args))

    def execute(self, name, args):
        try:
            return dict(ok=True, **self.work.call(name, args, self.stop.is_set))
        except (ValueError, KeyError, OSError):
            return dict(ok=False, error='Refused')

    def complete(self):
        if self.pending and self.pending[-1].done():
            rid, name, token, future = self.pending
            self.pending = None
            body = future.result()
            # A committed check is complete even if its reply was not consumed yet.
            committed = name == 'run_check' and body['ok']
            if self.stop.is_set() and not (self.work.sealed or committed):
                self.event('operation.cancelled', requestId=rid)
            else:
                self.reply(rid, name, token, body)

    def reply(self, rid, name, token, body):
        if token is not None:
            send(method='notifications/progress', params=dict(progressToken=token, progress=1, total=1))
        if name == 'return_result' and body['ok']:
            self.event('result.recorded', requestId=rid, sha256=body['sha256'])
        result = dict(isError=not body['ok'], structuredContent=body,
                      content=[dict(type='text', text=encode(body).decode())])
        send(id=rid, result=result)

    def frame(self, raw):
        try:
            msg = decode(raw)
        except (ValueError, RecursionError):
            return error(None, -32700, 'Parse error')
        if (type(msg) is not dict or msg.get('jsonrpc') != '2.0'
                or type(msg.get('method')) is not str
                or msg.keys() - {'jsonrpc', 'id', 'method', 'params'}):
            return error(None, -32600, 'Invalid request')
        method, params = msg['method'], msg.get('params', {})
        if 'id' not in msg:
            if (method == 'notifications/initialized' and self.phase == 'init'
                    and type(params) is dict and not params.keys() - {'_meta'}
                    and type(params.get('_meta', {})) is dict):
                self.phase = 'ready'
                if 'read_task' in self.work.tools:
                    self.event('task.available')
            elif (method == 'notifications/cancelled' and self.pending and type(params) is dict
                  and valid_id(params.get('requestId')) and params['requestId'] == self.pending[0]):
                self.stop.set()
            return
        rid = msg['id']
        if not valid_id(rid) or rid in self.ids:
            return error(None, -32600, 'Invalid or reused id')
        self.ids.add(rid)
        try:
            require(type(params) is dict)
            meta = params.pop('_meta', {})
            require(type(meta) is dict)
            if method == 'ping':
                require(not params)
                result = {}
            elif method == 'initialize' and self.phase == 'new':
                info = params.get('clientInfo')
                version = params.get('protocolVersion')
                require(type(params.get('capabilities')) is dict and type(version) is str
                        and type(info) is dict and type(info.get('name')) is str
                        and type(info.get('version')) is str)
                experimental = params['capabilities'].get('experimental', {})
                require(type(experimental) is dict)
                self.events = experimental.get(EVENTS) == {}
                capabilities: dict = {'tools': {}}
                if self.events:
                    capabilities['experimental'] = {EVENTS: {}}
                self.phase = 'init'
                result = dict(protocolVersion=version if version in VERSIONS else VERSIONS[0],
                              capabilities=capabilities,
                              serverInfo=dict(name='dot-native-mcp', version='0.7.4'))
            elif self.phase != 'ready' or method == 'initialize':
                return error(rid, -32600, 'Invalid lifecycle')
            elif method == 'tools/list':
                require(not params)
                result = {'tools': self.work.catalog()}
            elif method == 'tools/call':
                name, args = params.get('name'), params.get('arguments', {})
                require(not params.keys() - {'name', 'arguments'} and type(name) is str
                        and name in self.work.tools and type(args) is dict)
                require('progressToken' not in meta or valid_id(meta['progressToken']))
                return self.tool(rid, name, args, meta.get('progressToken'))
            else:
                return error(rid, -32601, 'Method not found')
        except ValueError:
            return error(rid, -32602, 'Invalid params')
        send(id=rid, result=result)

    def run(self):
        os.set_blocking(1, False)
        with ThreadPoolExecutor(max_workers=1) as self.pool:
            try:
                self.loop()
            finally:
                self.stop.set()

    def loop(self):
        buf = bytearray()
        deadline = time.monotonic() + 900
        frames, budget = 8192, 32 << 20
        while time.monotonic() < deadline:
            self.complete()
            timeout = 0.02 if self.pending else 120
            if not select.select([0], [], [], min(timeout, max(0, deadline - time.monotonic())))[0]:
                if self.pending:
                    continue
                return
            chunk = os.read(0, 16384)
            budget -= len(chunk)
            if not chunk or budget < 0:
                return
            buf.extend(chunk)
            while b'\n' in buf:
                line, _, buf = buf.partition(b'\n')
                frames -= 1
                if len(line) >= FRAME or frames < 0 or len(self.ids) >= 4096 or time.monotonic() >= deadline:
                    return
                self.frame(line)
            if len(buf) >= FRAME:
                return


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--disposable', required=True, type=Path)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--task', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        Session(Workspace(**vars(args))).run()
    except (OSError, ValueError, TypeError, RecursionError, KeyError):
        sys.exit('Native task refused or closed; reconcile before reuse.')


if __name__ == '__main__':
    main()
