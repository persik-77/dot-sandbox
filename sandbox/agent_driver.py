"""Run one Trusted Autopilot task with a fixture or operator-supplied responder."""
import argparse
import json
import os
from pathlib import Path
import select
import shlex
import subprocess
import sys
import time

from sandbox.agents.fixture_responder import LABEL as FIXTURE_LABEL, respond as fixture_respond

ROOT = Path(__file__).resolve().parents[1]
FRAME = 512 * 1024


class AgentDriverError(RuntimeError):
    pass


def metadata(agent_cmd=None):
    if agent_cmd:
        return dict(agent_kind='external', agent='external responder',
                    model_quality='operator-run')
    return dict(agent_kind='fixture', agent=FIXTURE_LABEL,
                model_quality='UNVERIFIED: no model was called')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Drive one Trusted task over Native MCP stdio.')
    parser.add_argument('task')
    parser.add_argument('--agent-cmd', help='external responder command; stdin/stdout use the JSON contract')
    return parser.parse_args(argv)


def _command_for_subprocess(agent_cmd):
    return agent_cmd if os.name == 'nt' else shlex.split(agent_cmd)


def _json_line(value):
    data = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode() + b'\n'
    if len(data) > FRAME:
        raise AgentDriverError('Native MCP frame exceeds the local limit')
    return data


class _MCP:
    def __init__(self, task, *, root=ROOT, cwd=None, env=None, timeout=1200):
        self.timeout = timeout
        self.buffer = bytearray()
        self.next_id = 1
        child_env = os.environ.copy() if env is None else dict(env)
        self.proc = subprocess.Popen(
            [str(Path(root) / 'dot-sandbox'), 'autopilot', 'mcp', task],
            cwd=str(cwd or root), env=child_env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.input_fd = self.proc.stdin.fileno()
        self.output_fd = self.proc.stdout.fileno()

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2)
        for pipe in (self.proc.stdin, self.proc.stdout):
            if pipe and not pipe.closed:
                try:
                    pipe.close()
                except OSError:
                    pass

    def _write(self, data, deadline):
        view = memoryview(data)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.input_fd], [], remaining)[1]:
                raise AgentDriverError('Native MCP write timed out')
            count = os.write(self.input_fd, view)
            if count <= 0:
                raise AgentDriverError('Native MCP input closed')
            view = view[count:]

    def _read(self, deadline):
        while b'\n' not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.output_fd], [], [], remaining)[0]:
                raise AgentDriverError('Native MCP response timed out')
            chunk = os.read(self.output_fd, min(8192, FRAME - len(self.buffer)))
            if not chunk or len(self.buffer) + len(chunk) > FRAME:
                raise AgentDriverError('Native MCP output closed or exceeded the frame limit')
            self.buffer.extend(chunk)
        line, _, rest = self.buffer.partition(b'\n')
        self.buffer = bytearray(rest)
        try:
            message = json.loads(line.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise AgentDriverError('Native MCP returned invalid JSON') from None
        if type(message) is not dict:
            raise AgentDriverError('Native MCP returned an invalid message')
        return message

    def notify(self, method, params=None):
        deadline = time.monotonic() + self.timeout
        self._write(_json_line(dict(jsonrpc='2.0', method=method, params=params or {})), deadline)

    def rpc(self, method, params=None):
        rid = self.next_id
        self.next_id += 1
        deadline = time.monotonic() + self.timeout
        self._write(_json_line(dict(jsonrpc='2.0', id=rid, method=method, params=params or {})), deadline)
        while True:
            message = self._read(deadline)
            if 'id' not in message:
                continue
            if message.get('id') != rid:
                raise AgentDriverError('Native MCP response ID did not match the request')
            if 'error' in message:
                raise AgentDriverError('Native MCP request was refused')
            result = message.get('result')
            if type(result) is not dict:
                raise AgentDriverError('Native MCP returned an invalid result')
            return result

    def initialize(self):
        result = self.rpc('initialize', dict(protocolVersion='2025-11-25', capabilities={},
                                              clientInfo=dict(name='dot-sandbox-issue-fix', version='0.14.1')))
        if result.get('serverInfo', {}).get('name') != 'dot-native-mcp':
            raise AgentDriverError('Unexpected Native MCP server')
        self.notify('notifications/initialized')
        catalog = self.rpc('tools/list').get('tools')
        names = {tool.get('name') for tool in catalog or [] if type(tool) is dict}
        required = {'read_task', 'list_files', 'read_file', 'write_file', 'run_checks', 'export_task'}
        if not required <= names:
            raise AgentDriverError('Trusted task does not expose the required tools')

    def call(self, name, **arguments):
        result = self.rpc('tools/call', dict(name=name, arguments=arguments))
        body = result.get('structuredContent')
        if result.get('isError') is not False or type(body) is not dict or body.get('ok') is not True:
            message = body.get('error', 'Trusted MCP tool refused the request') if type(body) is dict else (
                'Trusted MCP returned no structured result')
            raise AgentDriverError(message)
        return {key: value for key, value in body.items() if key != 'ok'}


def _responder(payload, agent_cmd, *, env, cwd):
    if not agent_cmd:
        result = fixture_respond(payload)
    else:
        try:
            command = _command_for_subprocess(agent_cmd)
        except ValueError:
            raise AgentDriverError('Invalid external responder command') from None
        if not command:
            raise AgentDriverError('External responder command is empty')
        try:
            done = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                                  timeout=120, check=False)
        except subprocess.TimeoutExpired:
            raise AgentDriverError('External responder timed out') from None
        if done.returncode:
            raise AgentDriverError('External responder exited unsuccessfully')
        try:
            result = json.loads(done.stdout.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise AgentDriverError('External responder returned invalid JSON') from None
    if type(result) is not dict or set(result) != {'edits'} or type(result['edits']) is not list:
        raise AgentDriverError('Responder output must be an object containing edits')
    for edit in result['edits']:
        if (type(edit) is not dict or set(edit) != {'path', 'content'}
                or type(edit['path']) is not str or type(edit['content']) is not str):
            raise AgentDriverError('Each responder edit needs string path and content fields')
    return result['edits']


def run_task(task, agent_cmd=None, *, root=ROOT, cwd=None, env=None, timeout=1200):
    child_env = os.environ.copy() if env is None else dict(env)
    working_dir = Path(cwd or root)
    client = _MCP(task, root=root, cwd=working_dir, env=child_env, timeout=timeout)
    try:
        client.initialize()
        task_info = client.call('read_task')
        listing = client.call('list_files')
        paths = listing.get('files')
        if type(paths) is not list or any(type(path) is not str for path in paths):
            raise AgentDriverError('Trusted MCP returned an invalid file list')
        contents, documents = {}, {}
        for path in paths:
            document = client.call('read_file', path=path)
            contents[path] = document['content']
            documents[path] = document
        payload = dict(problem=task_info['goal'], files=contents, editable=task_info['editable'],
                       creatable=task_info['creatable'], tests=task_info['tests'])
        edits = _responder(payload, agent_cmd, env=child_env, cwd=working_dir)
        written = []
        for index, edit in enumerate(edits, 1):
            document = documents.get(edit['path'])
            digest = document['sha256'] if document else ''
            client.call('write_file', path=edit['path'], sha256=digest, content=edit['content'],
                        operation_id='issue-fix-' + str(index))
            written.append(edit['path'])
        checks = client.call('run_checks')
        try:
            exported = client.call('export_task')
        except AgentDriverError as exc:
            if checks.get('passed') is not False or 'no changes' not in str(exc).lower():
                raise
            exported = dict(exported=False, refused=True)
        return dict(metadata(agent_cmd), task=task, written=written, checks=checks, export=exported)
    finally:
        client.close()


def main(argv=None):
    args = parse_args(argv)
    try:
        print(json.dumps(run_task(args.task, args.agent_cmd), ensure_ascii=False))
    except (AgentDriverError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc))), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())