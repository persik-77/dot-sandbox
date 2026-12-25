"""One private stdio capability, pinned before initialize. Never reopen the source."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat

import policy
from native_mcp074.commands import git_diff, run_check
from native_mcp074.media import mime, transfer, upload

FRAME = 512 * 1024
TEXT = 32 * 1024


class Public(ValueError):
    """A fixed diagnostic that is safe to show to the client."""


def require(ok):
    if not ok:
        raise ValueError('Refused')


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def decode(raw, limit=FRAME):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj
    value = json.loads(raw.decode(), object_pairs_hook=unique)
    require(len(encode(value)) <= limit)
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identifier(value):
    require(type(value) is str and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}', value))
    return value


def path_ok(path):
    require(type(path) is str and len(path) <= 200 and not policy.excluded(path)
            and path.split('/')[0].lower() not in ('task.md', 'output')
            and all(re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9._-]*', p) for p in path.split('/')))
    policy.scan(path.encode())


def private_dir(state):
    require(state == state.resolve(strict=True) and state.is_dir()
            and state.stat().st_uid == os.getuid() and stat.S_IMODE(state.stat().st_mode) == 0o700)


def persist(state, filename, data):
    # Exclusive durable tombstone; a crash is not permission to retry.
    with (state / filename).open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(state, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt(state, task, recipient):
    """Owner-only lookup. Incomplete, altered or differently bound records never count."""
    private_dir(state)
    identifier(task)
    binding = digest(policy.read_member(state, task + '.json')[0])
    require(policy.read_member(state, task + '.claim')[0] == binding.encode())
    raw = policy.read_member(state, task + '.result')[0]
    require(len(raw) <= 2 << 20 and policy.read_member(state, task + '.done')[0] == digest(raw).encode())
    result = decode(raw, 2 << 20)
    require(result['grant'] == binding and result['task'] == task
            and result['recipient'] == identifier(recipient) and result['state'] == 'UNVERIFIED')
    return result


TOOLS = {
    'read_file': ('Read a complete selected UTF-8 file.', ['path']),
    'list_files': ('List only selected text files.', []),
    'search_files': ('Literal line search; at most 50 locations.', ['query']),
    'write_file': ('Replace selected editable text at its current digest.',
                   ['path', 'sha256', 'content', 'operation_id']),
    'edit_file': ('Replace one unique literal in selected editable text.',
                  ['path', 'sha256', 'before', 'after', 'operation_id']),
    'apply_patch': ('One exact Update File hunk with LF lines. Never replay.', ['input']),
    'run_check': ('Run an owner-selected isolated Python check. No command strings.',
                  ['check', 'operation_id']),
    'git_diff': ('Scanned Git diff against the pinned selection.', []),
    'git_status': ('Changed selected paths.', []),
    'get_media': ('Read a pinned or uploaded inline file with digest.', ['path']),
    'put_media': ('Fill a single approved return slot with canonical base64.',
                  ['path', 'mimeType', 'sha256', 'data', 'operation_id']),
    'read_task': ('Read the assigned prompt and fresh return challenge.', []),
    'return_result': ('Seal an unverified answer, current patch and uploaded files once.',
                      ['task', 'challenge', 'answer', 'operation_id']),
}


def patch_parts(text):
    require(len(text.encode()) <= TEXT * 2 and '\r' not in text)
    policy.patch_scan(text.encode())
    lines = text.removesuffix('\n').split('\n')
    require(len(lines) >= 6 and lines[0] == '*** Begin Patch'
            and lines[1].startswith('*** Update File: ') and lines[2] == '@@'
            and lines[-1] == '*** End Patch')
    old, new = [], []
    for line in lines[3:-1]:
        require(line and line[0] in ' +-')
        if line[0] != '+':
            old.append(line[1:])
        if line[0] != '-':
            new.append(line[1:])
    require(old and new and ''.join(old).strip())
    return lines[1][len('*** Update File: '):], '\n'.join(old), '\n'.join(new)


def replace_once(text, before, after, *, lines=False):
    if lines:
        text, before, after = ('\n' + s + '\n' for s in (text, before, after))
    start = text.find(before)
    require(before and start >= 0 and text.find(before, start + 1) == -1)
    changed = text.replace(before, after, 1)
    return changed[1:-1] if lines else changed


class Workspace:
    def __init__(self, disposable: Path, state: Path, task: str):
        private_dir(state)
        require(disposable == disposable.resolve(strict=True) and disposable.is_dir()
                and not state.is_relative_to(disposable) and not disposable.is_relative_to(state))
        self.state, self.task = state, identifier(task)
        raw = policy.read_member(state, task + '.json')[0]
        require(len(raw) <= 65536)
        grant = decode(raw)
        require(type(grant) is dict and grant['task'] == task
                and not grant.keys() - {'task', 'recipient', 'files', 'editable', 'checks',
                                        'media', 'receive', 'prompt', 'fleet'})
        if 'fleet' in grant:
            require(grant['fleet'] is True and 'prompt' in grant
                    and policy.read_member(state, task + '.dispatch')[0] == digest(raw).encode())
        self.recipient = identifier(grant['recipient'])
        files = grant['files']
        if type(files) is not dict or not 1 <= len(files) <= 64:
            raise ValueError('Selection required')
        self.files = {}
        for path, expected in files.items():
            path_ok(path)
            data = policy.read_member(disposable, path)[0]
            require(len(data) <= TEXT and digest(data) == expected)
            policy.scan_file(path, data)
            self.files[path] = data.decode()
        self.baseline = self.files.copy()
        editable = grant.get('editable', [])
        require(type(editable) is list and len(set(editable)) == len(editable)
                and set(editable) <= self.files.keys())
        self.editable = frozenset(editable)
        self.used = set()
        self.tools = ['read_file', 'list_files', 'search_files']
        if self.editable:
            self.tools.extend(['write_file', 'edit_file', 'apply_patch', 'git_diff', 'git_status'])
        self.checks = grant.get('checks', [])
        require(type(self.checks) is list and set(self.checks) <= {'compile', 'unittest'}
                and len(set(self.checks)) == len(self.checks))
        if self.checks:
            self.tools.append('run_check')
        sent, self.receive = grant.get('media', {}), grant.get('receive', [])
        require(type(sent) is dict and type(self.receive) is list and len(sent) + len(self.receive) <= 8)
        slots = set(sent) | set(self.receive)
        require(len(slots) == len(sent) + len(self.receive) and not slots.intersection(files))
        self.blobs = {}
        for path in slots:
            path_ok(path)
            mime(path)
            if path in sent:
                self.blobs[path] = transfer(path, policy.read_member(disposable, path)[0], sent[path])
        if slots:
            self.tools.append('get_media')
        if self.receive:
            self.tools.append('put_media')
        self.binding = digest(raw)
        self.sealed = False
        self.outcomes = {}
        if 'prompt' in grant:
            prompt = grant['prompt']
            if type(prompt) is not str or not prompt.strip() or len(prompt.encode()) > TEXT:
                raise ValueError('Prompt')
            self.prompt = prompt
            policy.scan(self.prompt.encode())
            self.challenge = secrets.token_hex(16)
            self.tools.extend(['read_task', 'return_result'])
        persist(state, task + '.claim', self.binding.encode())

    def catalog(self):
        tools = []
        for name in self.tools:
            description, keys = TOOLS[name]
            schema: dict = dict(type='object', required=keys, additionalProperties=False,
                          properties={k: dict(type='string') for k in keys})
            if name == 'run_check':
                schema['properties']['check']['enum'] = self.checks
            if name in ('get_media', 'put_media'):
                paths = set(self.receive)
                if name == 'get_media':
                    paths.update(self.blobs)
                schema['properties']['path']['enum'] = sorted(paths)
            tools.append(dict(name=name, description=description, inputSchema=schema))
        return tools

    def reserve(self, key):
        require(key not in self.used and len(self.used) < 256)
        self.used.add(key)

    def finish(self, args, cancelled):
        require(args['task'] == self.task and args['challenge'] == self.challenge
                and args['answer'].strip() and len(args['answer'].encode()) <= TEXT)
        policy.scan(args['answer'].encode())
        self.reserve(identifier(args['operation_id']))
        patch = git_diff(self.state, self.baseline, self.files, cancelled) if self.editable else ''
        record = dict(task=self.task, recipient=self.recipient, grant=self.binding,
                      prompt_sha256=digest(self.prompt.encode()), answer=args['answer'],
                      operation_id=args['operation_id'], state='UNVERIFIED', diff=patch,
                      checks=self.outcomes, media=[self.blobs[p] for p in self.receive if p in self.blobs])
        raw = encode(record)
        require(len(raw) <= 2 << 20 and not cancelled())
        self.sealed = True
        persist(self.state, self.task + '.result', raw)
        persist(self.state, self.task + '.done', digest(raw).encode())
        require(receipt(self.state, self.task, self.recipient) == record)
        return dict(state='UNVERIFIED', task=self.task, sha256=digest(raw))

    def call(self, name, args, cancelled=lambda: False):
        require(not self.sealed and name in self.tools and set(args) == set(TOOLS[name][1])
                and all(type(v) is str for v in args.values()))
        if name == 'read_task':
            return dict(task=self.task, prompt=self.prompt, challenge=self.challenge)
        if name == 'return_result':
            return self.finish(args, cancelled)
        if name == 'read_file':
            path = args['path']
            text = self.files[path]
            return dict(path=path, content=text, sha256=digest(text.encode()))
        if name == 'list_files':
            return dict(files=sorted(self.files), editable=sorted(self.editable))
        if name == 'search_files':
            query = args['query']
            require(0 < len(query) <= 256 and query.isprintable())
            hits = []
            for path, text in self.files.items():
                for i, line in enumerate(text.split('\n'), 1):
                    if query in line:
                        if len(hits) == 50:
                            return dict(matches=hits, truncated=True)
                        hits.append(dict(path=path, line=i))
            return dict(matches=hits, truncated=False)
        if name == 'get_media':
            return self.blobs[args['path']]
        if name == 'put_media':
            path = args['path']
            require(path in self.receive and path not in self.blobs)
            self.reserve(identifier(args['operation_id']))
            self.blobs[path] = upload(path, args)
            return {k: v for k, v in self.blobs[path].items() if k != 'data'}
        if name == 'git_status':
            return dict(changed=sorted(p for p in self.files if self.files[p] != self.baseline[p]))
        if name == 'git_diff':
            return dict(diff=git_diff(self.state, self.baseline, self.files, cancelled))
        if name == 'run_check':
            require(args['check'] in self.checks)
            self.reserve(identifier(args['operation_id']))
            self.outcomes.pop(args['check'], None)
            result = run_check(self.state, self.files, args['check'], cancelled)
            self.outcomes[args['check']] = result['exit_code']
            return result
        if name == 'apply_patch':
            # A037 supports exactly one argument, not an operation_id.
            path, before, after = patch_parts(args['input'])
            self.reserve(('patch', path, digest(encode([before, after]))))
            content = replace_once(self.files[path], before, after, lines=True)
        elif name in ('write_file', 'edit_file'):
            self.reserve(identifier(args['operation_id']))
            path = args['path']
            require(digest(self.files[path].encode()) == args['sha256'])
            content = (args['content'] if name == 'write_file' else
                       replace_once(self.files[path], args['before'], args['after']))
        else:
            raise ValueError('Denied')
        require(path in self.editable and content != self.files[path] and len(content.encode()) <= TEXT)
        policy.scan_file(path, content.encode())
        self.files[path] = content
        self.outcomes.clear()
        return dict(sha256=digest(content.encode()), affected_files=[
            dict(path=path, operation='update', match_quality='exact')])
