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

from native_mcp074.workspace import FRAME, Public, Workspace, decode, encode, require

VERSIONS = ('2025-11-25', '2025-06-18')
# From this revision on a request is self-contained: no initialize, its version and capabilities are in _meta.
SELF_CONTAINED = ('2026-07-28',)
META = 'io.modelcontextprotocol/'
SERVER = dict(name='dot-native-mcp', version='0.7.4')
EVENTS = 'dot-sandbox/events-v1'
BUSY = 'A check or export of this task is still running. Wait, then repeat the same call.'
STALE = 'Unknown tool. This server has other tools than the client expects. Refresh the tools of the connector.'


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


def error(rid, code, message, data=None):
    send(id=rid, error=dict(code=code, message=message, **({} if data is None else dict(data=data))))


def valid_id(key):
    return ((type(key) is int and abs(key) < 2**53)
            or (type(key) is str and len(key.encode()) <= 128))


def implementation(info):
    return type(info) is dict and type(info.get('name')) is str and type(info.get('version')) is str


class Session:
    """One client on one task. `adapter` is the owner's opt-in for an old tunnel that lost the handshake."""

    def __init__(self, work, adapter=False):
        self.work = work
        self.adapter = adapter
        self.seen = set()
        self.phase = 'new'
        self.ids = set()
        self.events = False
        self.pending = None
        self.stateless = False  # Reply form of the pending request.
        self.stop = Event()

    def event(self, kind, **params):
        if self.events:
            send(method='notifications/dot-sandbox/event',
                 params=dict(kind=kind, task=self.work.task, **params))

    def observe(self, protocol, outcome):
        """Tell the owner once which kind of client this is. Request contents are not recorded."""
        if (protocol, outcome) not in self.seen and hasattr(self.work, 'observe'):
            self.seen.add((protocol, outcome))
            self.work.observe(protocol, outcome)

    def tool(self, rid, name, args, token, modern=False):
        if self.pending:
            if modern or self.adapter:
                return self.reply(rid, name, None, dict(ok=False, error=BUSY), modern)
            return error(rid, -32001, 'Task busy')
        if token is not None:
            send(method='notifications/progress', params=dict(progressToken=token, progress=0, total=1))
        if name in ('run_check', 'git_diff', 'return_result') or name in getattr(self.work, 'slow', ()):
            self.stop.clear()
            self.stateless = modern
            self.pending = (rid, name, token, self.pool.submit(self.execute, name, args))
        else:
            self.reply(rid, name, token, self.execute(name, args), modern)

    def execute(self, name, args):
        try:
            return dict(ok=True, **self.work.call(name, args, self.stop.is_set))
        except Public as exc:
            return dict(ok=False, error=str(exc))
        except (ValueError, KeyError, OSError):
            return dict(ok=False, error='Refused')

    def complete(self):
        if self.pending and self.pending[-1].done():
            rid, name, token, future = self.pending
            self.pending = None
            body = future.result()
            # A committed check is complete even if its reply was not consumed yet.
            committed = name in ('run_check', 'run_checks', 'export_task') and body['ok']
            if self.stop.is_set() and not (self.work.sealed or committed):
                self.event('operation.cancelled', requestId=rid)
            else:
                self.reply(rid, name, token, body, self.stateless)

    def reply(self, rid, name, token, body, modern=False):
        if token is not None:
            send(method='notifications/progress', params=dict(progressToken=token, progress=1, total=1))
        if name == 'return_result' and body['ok']:
            self.event('result.recorded', requestId=rid, sha256=body['sha256'])
        result = dict(isError=not body['ok'], structuredContent=body,
                      content=[dict(type='text', text=encode(body).decode())])
        send(id=rid, result=self.complete_result(result) if modern else result)

    @staticmethod
    def complete_result(result):
        return dict(result, resultType='complete', _meta={META + 'serverInfo': SERVER})

    def self_contained(self, rid, method, params, meta):
        """Serve one request of the stateless protocol. It never touches the initialize state."""
        version = meta[META + 'protocolVersion']
        require(type(version) is str and len(version) <= 32 and type(meta.get(META + 'clientCapabilities')) is dict
                and implementation(meta.get(META + 'clientInfo', dict(name='', version=''))))
        if version not in SELF_CONTAINED:
            return error(rid, -32022, 'Unsupported protocol version',
                         dict(supported=list(SELF_CONTAINED), requested=version))
        self.observe(version, 'ALLOWED')
        if method == 'tools/call':
            return self.call(rid, params, meta, modern=True)
        if method == 'server/discover':
            result = dict(supportedVersions=list(SELF_CONTAINED), capabilities={'tools': {}})
        elif method == 'tools/list':
            result = dict(tools=self.work.catalog())
        else:
            return error(rid, -32601, 'Method not found')
        require(not params)
        # The tools belong to one task. A client must not keep them for the next server behind the same tunnel.
        send(id=rid, result=self.complete_result(dict(result, ttlMs=0, cacheScope='private')))

    def call(self, rid, params, meta, modern=False):
        name, args = params.get('name'), params.get('arguments', {})
        require(not params.keys() - {'name', 'arguments'} and type(name) is str and type(args) is dict)
        require('progressToken' not in meta or valid_id(meta['progressToken']))
        if name not in self.work.tools:
            self.observe('tools of another server', 'DENIED')
            return error(rid, -32602, STALE, dict(tools=list(self.work.tools)))
        return self.tool(rid, name, args, meta.get('progressToken'), modern)

    def fresh(self, rid, meta):
        """A 2025 session never repeats an ID. Otherwise only a request in progress owns its ID."""
        if not valid_id(rid) or (self.pending and self.pending[0] == rid):
            return False
        if self.adapter or META + 'protocolVersion' in meta:
            return True
        if rid in self.ids:
            return False
        self.ids.add(rid)
        return True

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
        meta = params.get('_meta', {}) if type(params) is dict else {}
        if not self.fresh(rid, meta if type(meta) is dict else {}):
            return error(None, -32600, 'Invalid or reused id')
        try:
            require(type(params) is dict)
            params.pop('_meta', None)
            require(type(meta) is dict)
            if META + 'protocolVersion' in meta:
                return self.self_contained(rid, method, params, meta)
            if method == 'ping':
                require(not params)
                result = {}
            elif method == 'initialize' and (self.phase == 'new' or self.adapter):
                version = params.get('protocolVersion')
                require(type(params.get('capabilities')) is dict and type(version) is str
                        and implementation(params.get('clientInfo')))
                experimental = params['capabilities'].get('experimental', {})
                require(type(experimental) is dict)
                self.events = experimental.get(EVENTS) == {}
                capabilities: dict = {'tools': {}}
                if self.events:
                    capabilities['experimental'] = {EVENTS: {}}
                self.phase = 'init'
                result = dict(protocolVersion=version if version in VERSIONS else VERSIONS[0],
                              capabilities=capabilities,
                              serverInfo=SERVER)
                self.observe(result['protocolVersion'], 'ALLOWED')
            elif method == 'initialize' or (self.phase != 'ready' and not (
                    self.adapter and method in ('tools/list', 'tools/call'))):
                self.observe('call without initialize', 'DENIED')
                return error(rid, -32600, 'Invalid lifecycle')
            elif method in ('tools/list', 'tools/call'):
                if self.phase != 'ready':
                    self.observe('call without initialize', 'ALLOWED')
                if method == 'tools/call':
                    return self.call(rid, params, meta)
                require(not params)
                result = {'tools': self.work.catalog()}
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
        deadline = time.monotonic() + getattr(self.work, 'lifetime', 900)
        idle = getattr(self.work, 'idle', 120)
        frames, budget = 8192, 32 << 20
        while time.monotonic() < deadline:
            self.complete()
            timeout = 0.02 if self.pending else idle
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
