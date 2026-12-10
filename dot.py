#!/usr/bin/env python3
"""Prepare disposable tasks, check Docker/MCP, and export offline results."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import runpy
import shutil
import ssl
import subprocess as sp
import tempfile
import urllib.error
import urllib.parse
import urllib.request

FROM = Path(__file__).resolve().parent
IMAGE = os.environ.get('DOT_SANDBOX_IMAGE', 'dot-sandbox:local')
UID = 65532
FLAGS = ['--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
         '--pids-limit=64', '--memory=256m', '--cpus=1', '--user=65532:65532',
         '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=128m']
OID = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
BLOCKED = {'.git', '.gitmodules', '.gitattributes', '.gitignore', '.ssh', '.aws', '.docker', '.npmrc',
           '.pypirc', '.netrc', 'auth', 'secrets', '.venv', 'node_modules', 'endpoint.private'}
SUFFIXES = {'.pem', '.key', '.p12', '.pfx', '.session', '.db', '.sqlite', '.sqlite3', '.token', '.secret'}
MAX_FILE = 16 * 1024 * 1024


class SetupError(Exception):
    pass


def clean_path(name):
    path = PurePosixPath(name)
    if (path.is_absolute() or path.as_posix() != name or name == '.' or '\\' in name
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or any(p in ('..', '') or p.casefold() in BLOCKED or p.casefold().startswith('.env')
                   or PurePosixPath(p.lower()).suffix in SUFFIXES for p in path.parts)):
        raise SetupError('Include explicit relative source files, without secret or Git metadata paths')
    if path.parts[0].lower() in {'task.md', 'output'}:
        raise SetupError('TASK.md and output/ are reserved')
    return path


def git(workspace, *args, data=None):
    return sp.run(['git', '-c', f'safe.directory={workspace}', '-c', 'core.hooksPath=/dev/null',
                   '-C', str(workspace), *args], input=data, capture_output=True, check=True, timeout=30).stdout


def source_files(repo, revision, names):
    if not names or len(names) != len(set(names)) or len(names) > 256:
        raise SetupError('Choose 1–256 distinct --include paths')
    paths = [clean_path(name) for name in names]
    commit = git(repo, 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    if not OID.fullmatch(commit):
        raise SetupError('Could not resolve source commit')
    blobs = []
    for path in paths:
        raw = git(repo, '--literal-pathspecs', 'ls-tree', '-z', commit, '--', str(path))
        info, sep, filename = raw.rstrip(b'\0').partition(b'\t')
        fields = info.split()
        if not sep or filename != os.fsencode(path) or len(fields) != 3 or fields[0] not in (b'100644', b'100755') or fields[1] != b'blob':
            raise SetupError(f'Not a regular committed file: {path}')
        oid = fields[2].decode()
        if not OID.fullmatch(oid) or int(git(repo, 'cat-file', '-s', oid)) > MAX_FILE:
            raise SetupError(f'Unexpected file size or object: {path}')
        data = git(repo, 'cat-file', 'blob', oid)
        blobs.append((path, data, fields[0] == b'100755'))
        if sum(len(b) for _, b, _ in blobs) > 64 * 1024 * 1024:
            raise SetupError('Selected inputs exceed 64 MiB')
    return commit, blobs


def stage(target, blobs, origin, request, check, *, operator_gid=None):
    if os.getuid() != 0:
        raise SetupError('Run prepare/demo as root via sudo to set the isolated workspace UID')
    target = target.absolute()
    target.mkdir(mode=0o700)
    try:
        work = target / 'workspace'
        work.mkdir()
        for path, data, executable in blobs:
            dest = work / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            dest.chmod(0o755 if executable else 0o644)
        (work / 'TASK.md').write_text(f'# Task\n\n{request}\n\n## Check\n\n    {check}\n\nReview the Git diff and save notes in output/.\n', encoding='utf-8')
        (work / 'output').mkdir()
        git(work, 'init', '-q', '-b', 'main', '--template=')
        git(work, 'add', '--all')
        git(work, '-c', 'user.name=Dot Sandbox', '-c', 'user.email=sandbox@example.invalid',
            'commit', '-qm', 'Disposable task baseline')
        baseline = git(work, 'rev-parse', 'HEAD').decode().strip()
        for path in (work, *work.rglob('*')):
            os.chown(path, UID, UID)
        manifest = target / 'task.json'
        with open(manifest, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write(json.dumps({'baseline': baseline, 'source_commit': origin,
                                'files': [str(p) for p, _, _ in blobs], 'check': check}, indent=2) + '\n')
        if operator_gid is not None:
            os.chown(target, 0, operator_gid)
            target.chmod(0o710)
    except BaseException:
        shutil.rmtree(target)
        raise
    print(f'Workspace: {work}')
    print(f'Baseline: {baseline}')


def task_data(target):
    target = target.resolve(strict=True)
    work = target / 'workspace'
    manifest = target / 'task.json'
    if (target.stat().st_uid != 0 or target.stat().st_mode & 0o022 or manifest.is_symlink()
            or manifest.stat().st_uid != 0 or manifest.stat().st_mode & 0o022
            or work.is_symlink() or not work.is_dir() or work.stat().st_uid != UID):
        raise SetupError('Not a protected task from prepare/demo')
    data = json.loads(manifest.read_text())
    if not isinstance(data.get('baseline'), str) or not OID.fullmatch(data['baseline']) or not isinstance(data.get('check'), str):
        raise SetupError('Invalid task manifest')
    return work, data


def docker(work, command, *, writable=False, timeout=35):
    if ',' in str(work):
        raise SetupError('Workspace path must not contain commas')
    mount = f'type=bind,src={work},dst=/workspace' + ('' if writable else ',readonly')
    with tempfile.TemporaryDirectory(prefix='dot-container-') as tmp:
        cid = Path(tmp) / 'cid'
        try:
            return sp.run(['docker', 'run', '--rm', '--pull=never', '--cidfile', str(cid), *FLAGS,
                           '--mount', mount, '--entrypoint', '/bin/sh', IMAGE, '-c', CAPTURE, 'dot-sandbox', command],
                          capture_output=True, timeout=timeout)
        finally:
            if cid.exists():
                identifier = cid.read_text().strip()
                if re.fullmatch(r'[0-9a-f]{64}', identifier):
                    sp.run(['docker', 'stop', '-t', '1', identifier], capture_output=True, timeout=8)


CAPTURE = '''
mkdir /tmp/dot-output || exit 1
(ulimit -f 8192 && /bin/sh -ec "$1") >/tmp/dot-output/out 2>/tmp/dot-output/err
status=$?
head -c 4194304 /tmp/dot-output/out
head -c 4194304 /tmp/dot-output/err >&2
if [ "$(wc -c </tmp/dot-output/out)" -ge 4194304 ] || [ "$(wc -c </tmp/dot-output/err)" -ge 4194304 ]; then
    printf '\\nOutput limit reached.\\n' >&2
    exit 125
fi
exit "$status"
'''


DIFF = '''
mkdir /tmp/objects
export GIT_INDEX_FILE=/tmp/index GIT_OBJECT_DIRECTORY=/tmp/objects
export GIT_ALTERNATE_OBJECT_DIRECTORIES=/workspace/.git/objects
git read-tree BASELINE
git -c core.hooksPath=/dev/null add -A -- . ':!output' ':!TASK.md'
git diff --cached --no-ext-diff --no-textconv --binary BASELINE -- . ':!output' ':!TASK.md'
'''


def export(target):
    work, data = task_data(target)
    out = Path(tempfile.mkdtemp(prefix='result-', dir=work.parent))
    diff = docker(work, DIFF.replace('BASELINE', data['baseline']))
    if diff.returncode:
        raise SetupError(f'Could not export Git patch (exit {diff.returncode}); workspace was not changed')
    (out / 'changes.patch').write_bytes(diff.stdout)
    try:
        result = docker(work, data['check'], timeout=90)
    except sp.TimeoutExpired as exc:
        (out / 'tests.log').write_bytes((exc.stdout or b'') + (exc.stderr or b'') + b'\nTest timed out.\n')
        (out / 'result.json').write_text(json.dumps({'test_exit': None, 'timed_out': True}) + '\n')
        print(f'Results: {out} (test timed out)')
        return 1
    (out / 'tests.log').write_bytes(result.stdout + result.stderr)
    (out / 'result.json').write_text(json.dumps({'test_exit': result.returncode}) + '\n')
    print(f'Results: {out} (test exit {result.returncode})')
    return int(result.returncode != 0)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def remote_doctor(url, token_file, ca, path, expected):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.path != '/mcp' or parsed.username or parsed.query or parsed.fragment:
        raise SetupError('Use an HTTPS URL ending in /mcp, without credentials or query parameters')
    token_path = token_file.resolve(strict=True)
    if not token_path.is_file() or token_path.stat().st_mode & 0o077:
        raise SetupError('Bearer token must be in a private regular file (chmod 600)')
    token = token_path.read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', token):
        raise SetupError('Invalid bearer file; use a random URL-safe token of 32–128 characters')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca)))

    def send(method, params, n, secret):
        request = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if n is not None:
            request['id'] = n
        headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
        if secret:
            headers['Authorization'] = f'Bearer {secret}'
        try:
            with opener.open(urllib.request.Request(url, json.dumps(request).encode(), headers), timeout=12) as res:
                if n is None:
                    return res.status, None
                for line in (res if res.headers.get_content_type() == 'text/event-stream' else [res.read(262145)]):
                    if len(line) > 262144:
                        break
                    if res.headers.get_content_type() == 'text/event-stream':
                        if not line.startswith(b'data:'):
                            continue
                        line = line[5:]
                    msg = json.loads(line.decode())
                    if msg.get('id') == n and 'result' in msg:
                        return res.status, msg['result']
                raise SetupError(f'MCP returned no usable result for {method}')
        except urllib.error.HTTPError as exc:
            return exc.code, None
        except (urllib.error.URLError, OSError):
            raise SetupError('HTTPS connection or certificate verification failed') from None

    init = {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'dot-doctor', 'version': '1'}}
    if send('initialize', init, 1, None)[0] != 401 or send('initialize', init, 1, 'invalid-token')[0] != 401:
        raise SetupError('HTTPS is reachable, but missing/wrong authorization was not rejected with 401')
    print('HTTPS/auth: missing and incorrect credentials rejected')
    status, reply = send('initialize', init, 2, token)
    if status != 200 or not isinstance(reply, dict) or not reply.get('protocolVersion'):
        raise SetupError(f'Authenticated MCP initialize failed (HTTP {status})')
    send('notifications/initialized', {}, None, token)
    status, tools = send('tools/list', {}, 3, token)
    if status != 200 or not isinstance(tools, dict) or 'read_file' not in {t.get('name') for t in tools.get('tools', [])}:
        raise SetupError('MCP tool discovery failed: read_file unavailable')
    print('MCP: initialized and found read_file')
    status, result = send('tools/call', {'name': 'read_file', 'arguments': {'path': path}}, 4, token)
    if status != 200 or not isinstance(result, dict) or result.get('isError') or expected not in json.dumps(result, ensure_ascii=False):
        raise SetupError('MCP works, but the expected workspace content could not be read')
    print('Workspace: expected demo content read through authenticated MCP')


def local_doctor(work, version):
    if platform.machine() not in ('x86_64', 'amd64'):
        raise SetupError('Host architecture is not x86-64; ARM64 has not been verified')
    host = sp.check_output(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], text=True, timeout=10).strip()
    if host not in ('linux/x86_64', 'linux/amd64'):
        raise SetupError('Expected a Linux x86-64 Docker daemon')
    info = json.loads(sp.check_output(['docker', 'image', 'inspect', IMAGE], timeout=10))[0]
    tag = info['Config'].get('Labels', {}).get('org.opencontainers.image.version') if info['Config'].get('Labels') else None
    if info['Architecture'] != 'amd64' or info['Os'] != 'linux' or (version is not None and tag != version):
        raise SetupError('Image OS, architecture or version does not match; use the documented image')
    print(f'Docker: {host}; image: {info["Id"]}; release: {tag or "unlabelled local build"}')
    result = docker(work, 'test "$(id -u)" = 65532 && f=$(mktemp /workspace/.doctor.XXXXXX) && rm "$f"', writable=True)
    if result.returncode:
        raise SetupError('Docker/image available, but UID 65532 could not create and remove a workspace file')
    print('Workspace: writable by the non-root executor')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('repo', type=Path)
    prep.add_argument('target', type=Path)
    prep.add_argument('--revision', default='HEAD')
    prep.add_argument('--include', action='append', required=True)
    prep.add_argument('--task', required=True)
    prep.add_argument('--check', required=True)
    demo = sub.add_parser('demo')
    demo.add_argument('target', type=Path)
    demo.add_argument('--operator-gid', type=int, help=argparse.SUPPRESS)
    connect = sub.add_parser('connect', help='set up or reconnect the private ChatGPT tunnel')
    connect.add_argument('--reconfigure', action='store_true', help='replace the saved tunnel ID or runtime key')
    sub.add_parser('workspace', help='print the validated disposable workspace path').add_argument('target', type=Path)
    sub.add_parser('export').add_argument('target', type=Path)
    doctor = sub.add_parser('doctor')
    doctor.add_argument('workspace', type=Path, nargs='?')
    doctor.add_argument('--version')
    doctor.add_argument('--url')
    doctor.add_argument('--token-file', type=Path)
    doctor.add_argument('--ca-file')
    doctor.add_argument('--file', default='sums.py')
    doctor.add_argument('--expect', default='def total(a, b):')
    a = parser.parse_args()
    try:
        if a.operation == 'prepare':
            commit, blobs = source_files(a.repo.resolve(strict=True), a.revision, a.include)
            stage(a.target, blobs, commit, a.task, a.check)
        elif a.operation == 'demo':
            if a.operator_gid is not None and (a.operator_gid <= 0 or a.operator_gid >= 4294967295):
                raise SetupError('Expected a non-root operator group')
            names = ('sums.py', 'test_sums.py', 'README.md')
            stage(a.target, [(Path(n), (FROM / 'examples/demo' / n).read_bytes(), False) for n in names],
                  None, 'Fix the addition regression in sums.py.', 'python -B -m unittest -q', operator_gid=a.operator_gid)
        elif a.operation == 'connect':
            return runpy.run_path(str(FROM / 'remote/connect.py'))['connect'](FROM, IMAGE, local_doctor, a.reconfigure)
        elif a.operation == 'export':
            return export(a.target)
        elif a.operation == 'workspace':
            print(task_data(a.target)[0])
        else:
            if a.url and (not a.token_file or not a.expect):
                parser.error('remote doctor requires --token-file and nonempty --expect')
            if not (a.url or a.workspace):
                parser.error('give a disposable workspace and/or --url')
            if a.workspace:
                local_doctor(a.workspace.resolve(strict=True), a.version)
            if a.url:
                remote_doctor(a.url, a.token_file, a.ca_file, a.file, a.expect)
    except SetupError as exc:
        parser.exit(1, f'dot-sandbox: {exc}\n')
    except (OSError, ValueError, sp.SubprocessError) as exc:
        parser.exit(1, f'dot-sandbox: {type(exc).__name__}; check permissions, input paths and local tools\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
