"""Opt-in MCP settings and host-owned task handlers. No network listener."""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Lock

import policy
from connect_guide import Refused, _identifier, review_snapshot
from core import name


def render(client, argv):
    key = {"vscode":"servers","hermes":"mcp_servers","codex":"mcp_servers"}.get(client,"mcpServers")
    server = dict(command=argv[0],args=argv[1:])
    if client in ("vscode","claude"):
        server["type"] = "stdio"
    if client=="codex":
        return "[mcp_servers.dot_sandbox]\n" + "".join(k+" = "+json.dumps(v)+"\n" for k,v in server.items())
    return json.dumps({key:{"dot_sandbox":server}},indent=2)


def main(argv):
    import dot
    import projects
    from verify import resolve
    p = argparse.ArgumentParser(prog="dot integrate")
    p.add_argument("client", choices=("dot","hermes","claude","codex","cursor","vscode"))
    p.add_argument("project",nargs="?")
    p.add_argument("--task",type=Path)
    p.add_argument("--output",type=Path)
    a = p.parse_args(argv)
    if a.client=="dot":
        print("Run dot connect or dot start NAME. Verify the random read challenge in ChatGPT.")
        return
    if not a.project:
        p.error("Supply a saved project")
    config = projects.profile(name(a.project))
    command = ["env","DOT_SANDBOX_IMAGE="+config["image"]]
    if config["mode"]=="review":
        import review
        review.selected_snapshot(review.load_profile(config["review_profile"]))
        command += [sys.executable,"-IB",str(projects.ROOT/"review.py"),"serve",config["review_profile"]]
    else:
        task = a.task or resolve(a.project)
        work = dot.protected_workspace(task)
        command += ["sh",str(projects.ROOT/"run.sh"),str(work)]
    output = render(a.client,command)
    if a.output:
        dot.private_write(a.output,output.encode())
    else:
        print(output)


_MAX_ACTIONS = 4096
_MAX_TEXT = 64 * 1024
_PROFILES = {
    'read-only': ('read_file',),
    'review': ('read_file', 'propose_patch'),
    'edit': ('read_file', 'apply_patch'),
    'autopilot': ('read_file', 'apply_patch', 'run_check'),
}
_ARGS = {
    'read_file': ('path',),
    'propose_patch': ('path', 'content'),
    'apply_patch': ('path', 'content', 'operation_id'),
    'run_check': ('check', 'operation_id'),
}


def _spec(name):
    props = {key: {'type': 'string', 'maxLength': _MAX_TEXT} for key in _ARGS[name]}
    if name == 'read_file':
        props['offset'] = {'type': 'integer', 'minimum': 0, 'maximum': policy.MAX_FILE}
    return {'name': name, 'inputSchema': {'type': 'object', 'properties': props,
            'required': list(_ARGS[name]), 'additionalProperties': False}}


def _delta(path, before, after):
    """Single-file unified replacement, no rename, no generic patch interpreter."""
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./-]*', path):
        raise Refused('Unsupported patch path.')
    if len(before) + len(after) > _MAX_TEXT or before == after:
        raise Refused('Empty or oversized change.')

    def block(prefix, data):
        count = data.count(b'\n') + int(bool(data) and not data.endswith(b'\n'))
        body = b''.join(prefix + line + b'\n' for line in data.split(b'\n')[:count])
        if data and not data.endswith(b'\n'):
            body += b'\\ No newline at end of file\n'
        return f'{int(bool(count))},{count}', body

    old, removed = block(b'-', before)
    new, added = block(b'+', after)
    header = f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -{old} +{new} @@\n'
    patch = header.encode() + removed + added
    policy.patch_scan(patch)
    return patch


class Task:
    """Construct only via open_task. The trusted owner, not MCP, controls lifecycle."""

    def __init__(self, snapshot, task, session, checks, digest):
        self._lock = Lock()
        self._task = task
        self._session = session
        self._digest = digest
        self._original = {n: b for n, b, _ in snapshot.files}
        self._modes = {n: x for n, _, x in snapshot.files}
        self._copy = self._original.copy()
        self._editable = frozenset(snapshot.editable)
        self._checks = checks
        self._tools = tuple(tool for tool in _PROFILES[snapshot.profile]
                            if (tool != 'run_check' or checks) and (tool != 'apply_patch' or self._editable))
        self._used = set()

    def revoke(self):
        """Invalidate the credential without removing the owner's approved result."""
        with self._lock:
            self._digest = None

    def close(self, *, export=False):
        """Optionally return the reviewed copy's diff to the trusted owner, then forget it."""
        with self._lock:
            self._digest = None
            try:
                if export is True:
                    result = bytearray()
                    for name, body in self._copy.items():
                        if body != self._original[name]:
                            result.extend(_delta(name, self._original[name], body))
                            if len(result) > policy.MAX_FILE:
                                raise Refused('Export exceeds the preflight limit.')
                    patch = bytes(result)
                    policy.patch_scan(patch)
                    return patch
            finally:
                self._copy.clear()
                self._modes.clear()
                self._original.clear()
                self._checks.clear()
                self._editable = frozenset()
                self._used.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def request(self, authorization, task, session, method, params):
        """MCP method/params after framing. Reject missing or duplicate auth before calling."""
        with self._lock:
            if (self._digest is None or type(authorization) is not str
                    or not re.fullmatch('Bearer [a-f0-9]{64}', authorization)
                    or not hmac.compare_digest(self._digest, hashlib.sha256(authorization[7:].encode()).digest())
                    or type(task) is not str or task != self._task
                    or type(session) is not str or session != self._session):
                raise Refused('Access denied.')
            try:
                if type(method) is not str or type(params) is not dict:
                    raise Refused('Invalid request.')
                if method == 'tools/list' and not params:
                    return {'tools': [_spec(t) for t in self._tools]}
                if method != 'tools/call' or params.keys() != {'name', 'arguments'}:
                    raise Refused('Unsupported request.')
                name, args = params['name'], params['arguments']
                if type(name) is not str or name not in self._tools or type(args) is not dict:
                    raise Refused('Tool denied.')
                text = self._call(name, args.copy())
                return {'content': [{'type': 'text', 'text': text}]}
            except Refused:
                raise
            except Exception:
                raise Refused('Operation failed; no automatic retry.') from None

    def _call(self, name, args):
        offset = args.pop('offset', 0) if name == 'read_file' else 0
        if (args.keys() != set(_ARGS[name]) or type(offset) is not int or not 0 <= offset <= policy.MAX_FILE
                or any(type(v) is not str or len(v) > _MAX_TEXT for v in args.values())):
            raise Refused('Invalid tool arguments.')
        if name == 'run_check':
            check = self._checks.get(args['check'])
            if check is None:
                raise Refused('Check not approved.')
            self._reserve(args['operation_id'])
            # The host provides a fixed, bounded, isolated verifier, never command text.
            files = tuple((n, b, self._modes[n]) for n, b in self._copy.items())
            try:
                passed = check(files)
            except Exception:
                raise Refused('Check unavailable; do not retry automatically.') from None
            if type(passed) is not bool:
                raise Refused('Invalid check result.')
            return 'passed' if passed else 'failed'
        path = args['path']
        if path not in self._copy:
            raise Refused('File outside selection.')
        if name == 'read_file':
            return self._copy[path].decode()[offset:offset + 8192]
        if name == 'apply_patch' and path not in self._editable:
            raise Refused('Path not editable.')
        body = args['content'].encode()
        policy.scan_file(path, body)
        delta = _delta(path, self._original[path], body)
        if name == 'propose_patch':
            return delta.decode()
        if (name != 'apply_patch' or body == self._copy[path]
                or sum(map(len, self._copy.values())) - len(self._copy[path]) + len(body) > policy.MAX_TREE):
            raise Refused('Invalid or oversized change.')
        self._reserve(args['operation_id'])
        self._copy[path] = body
        return 'updated isolated copy'

    def _reserve(self, operation):
        # Never evict or unreserve on error. RPC ids and bearer reuse are unrelated.
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', operation)
                or operation in self._used or len(self._used) >= _MAX_ACTIONS):
            raise Refused('Missing, duplicate or exhausted operation identity.')
        self._used.add(operation)


def open_task(root, paths, *, task, session, recipient, required=(), profile='read-only',
              editable=(), checks=None):
    """Trusted local owner only. Return (task handler, fresh session bearer value)."""
    task, session = _identifier(task), _identifier(session)
    checks = {} if checks is None else dict(checks)
    if any(not callable(c) for c in checks.values()):
        raise Refused('No trusted verifier supplied.')
    snapshot = review_snapshot(root, paths, required=required, profile=profile, recipient=recipient,
                               checks=tuple(checks), editable=editable)
    bearer = secrets.token_hex(32)
    digest = hashlib.sha256(bearer.encode()).digest()
    return Task(snapshot, task, session, checks, digest), bearer
