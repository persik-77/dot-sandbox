#!/usr/bin/env python3
"""Prepare disposable tasks, check Docker/MCP, and export offline results."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import runpy
import shutil
import ssl
import stat
import subprocess as sp
import tempfile
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

FROM = Path(__file__).resolve().parent
if __name__ == '__main__' and sys.version_info < (3, 11):
    os.execvp('sh', ['sh', str(FROM / 'dot-sandbox'), *sys.argv[1:]])
sys.path.insert(0, str(FROM))
if __name__ == '__main__':
    sys.modules['dot'] = sys.modules[__name__]
import policy
from core import ARCHES, bounded_read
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
    policy.scan(os.fsencode(name))
    if (path.is_absolute() or path.as_posix() != name or name == '.' or '\\' in name
            or not name.isprintable() or policy.excluded(name)
            or any(p in ('..', '') or p.casefold() in BLOCKED or p.casefold().startswith('.env')
                   or PurePosixPath(p.lower()).suffix in SUFFIXES for p in path.parts)):
        raise SetupError('Include explicit relative source files, without secret or Git metadata paths')
    if path.parts[0].lower() in {'task.md', 'output'}:
        raise SetupError('TASK.md and output/ are reserved')
    return path


def git(workspace, *args, data=None):
    return sp.run(['git', '--no-replace-objects', '-c', f'safe.directory={workspace}', '-c', 'core.hooksPath=/dev/null',
                   '-C', str(workspace), *args], input=data, capture_output=True, check=True, timeout=30,
                  env={**{k: v for k, v in os.environ.items() if not k.startswith('GIT_')},
                       'GIT_ALLOW_PROTOCOL': '', 'GIT_CONFIG_NOSYSTEM': '1',
                       'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_NO_LAZY_FETCH': '1'}).stdout


def source_files(repo, revision, names, *, review_recipient=None, required=()):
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
        if review_recipient is None:
            policy.scan_file(path, data)
        blobs.append((path, data, fields[0] == b'100755'))
        if sum(len(b) for _, b, _ in blobs) > 64 * 1024 * 1024:
            raise SetupError('Selected inputs exceed 64 MiB')
    if review_recipient is not None:
        from connect_guide import review_blobs
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise SetupError('Review project access on the local operator terminal')
        approved = review_blobs(repo, blobs, required=required, recipient=review_recipient)
        blobs = [(PurePosixPath(n), b, x) for n, b, x in approved.files]
    return commit, blobs


def project071(root, paths, *, task, session, recipient, serve, required=(),
               profile='read-only', editable=(), checks=None):
    """Host integration only. serve must bind a private authenticated route to this recipient."""
    from integrations import open_task
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SetupError('Review project access on the local operator terminal')
    handler, bearer = open_task(root, paths, task=task, session=session, recipient=recipient,
                                required=required, profile=profile, editable=editable, checks=checks)
    with handler:
        # Never inject the issued bearer on behalf of an unauthenticated caller.
        serve(recipient, task, session, bearer, handler.request, handler.revoke)
        return handler.close(export=True)


def write_blobs(directory, blobs):
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    for path, data, executable in blobs:
        dest = directory / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        for parent in dest.parents:
            if parent == directory:
                break
            parent.chmod(0o755)
        dest.write_bytes(data)
        dest.chmod(0o755 if executable else 0o644)


def stage(target, blobs, origin, request, check, *, operator_gid=None, checks=(),
          scopes=None, image=None, mode='fix'):
    from projects import rules
    policy.scan(request.encode())
    policy.scan(check.encode())
    if mode == 'review':
        raise SetupError('Use review.py for read-only Review tasks')
    for path, data, _ in (*blobs, *checks):
        clean_path(str(path))
        policy.scan_file(path, data)
    darwin_stage = sys.platform == 'darwin' and os.getuid() != 0
    if os.getuid() != 0 and not darwin_stage:
        raise SetupError('Run prepare/demo as root via sudo to set the isolated workspace UID')
    target = target.absolute()
    target.mkdir(mode=0o700)
    try:
        work = target / 'workspace'
        write_blobs(work, blobs)
        write_blobs(target / 'baseline', blobs)
        if checks:
            write_blobs(target / 'checks', checks)
        note = ('\nProtected checks are only mounted during export, not in this workspace.\n' if checks else '')
        (work / 'TASK.md').write_text(
            f'# Task\n\n{request}\n\n## Check\n\n'
            + ''.join(f'    {line}\n' for line in check.splitlines()) + note
            + '\n## Working rules\n\nStay within the task. For a bug, reproduce it before changing code. '
              'Do not weaken checks to make them pass. Review the Git diff and save notes in output/: '
              'what changed, which checks actually ran, and what was not verified.\n\n'
            + rules(mode) + ('\n\nEdit/create scopes: ' + json.dumps(scopes) if scopes is not None else '')
            + '\n', encoding='utf-8')
        (work / 'output').mkdir()
        git(work, 'init', '-q', '-b', 'main', '--template=')
        git(work, 'add', '--all')
        git(work, '-c', 'user.name=Dot Sandbox', '-c', 'user.email=sandbox@example.invalid',
            'commit', '-qm', 'Disposable task baseline')
        baseline = git(work, 'rev-parse', 'HEAD').decode().strip()
        if not darwin_stage:
            for path in (work, *work.rglob('*')):
                os.chown(path, UID, UID)
        manifest = target / 'task.json'
        with open(manifest, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write(json.dumps({'baseline': baseline, 'source_commit': origin,
                                'files': [str(p) for p, _, _ in blobs], 'check': check,
                                'snapshot': True, 'binding': 'patch-snapshot', 'protected_checks': blob_hashes(checks),
                                'scopes': scopes, 'image': image, 'mode': mode, 'request': request,
                                'baseline_files': blob_hashes(blobs)}, indent=2) + '\n')
        if operator_gid is not None:
            os.chown(target, 0, operator_gid)
            target.chmod(0o710)
    except BaseException:
        shutil.rmtree(target)
        raise
    if scopes is not None:
        from lifecycle import save
        save(target, "initial")
    print(f'Workspace: {work}')
    print(f'Baseline: {baseline}')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob_hashes(blobs):
    return {str(path): {'sha256': sha(data), 'executable': executable} for path, data, executable in blobs}


_pinned_task: Path | None = None  # Only the administrative context can supply this exact Path object.


def protected_workspace(target):
    pinned = target is _pinned_task and target is not None
    if not pinned and target.is_symlink():
        raise SetupError('Use the prepared task directory, not a symlink')
    if not pinned:
        target = target.resolve(strict=True)
    work = target / 'workspace'
    manifest = target / 'task.json'
    if not manifest.exists() or not work.exists():
        raise SetupError('Not a protected task from prepare/demo')
    td, mf, ws = target.stat() if pinned else target.lstat(), manifest.lstat(), work.lstat()
    darwin_owned = sys.platform == 'darwin' and td.st_uid == os.getuid() and mf.st_uid == os.getuid() and ws.st_uid == os.getuid()
    if not darwin_owned and (not stat.S_ISDIR(td.st_mode) or td.st_uid != 0 or td.st_mode & 0o022
            or not stat.S_ISREG(mf.st_mode) or mf.st_uid != 0 or mf.st_mode & 0o077
            or not stat.S_ISDIR(ws.st_mode) or ws.st_uid != UID):
        raise SetupError('Not a protected task from prepare/demo')
    if darwin_owned and (not stat.S_ISDIR(td.st_mode) or td.st_mode & 0o022
            or not stat.S_ISREG(mf.st_mode) or mf.st_mode & 0o077
            or not stat.S_ISDIR(ws.st_mode)):
        raise SetupError('Not a protected task from prepare/demo')
    return work


def task_data(target):
    work = protected_workspace(target)
    manifest = work.parent / 'task.json'
    data = json.loads(manifest.read_text())
    if not isinstance(data.get('baseline'), str) or not OID.fullmatch(data['baseline']) or not isinstance(data.get('check'), str):
        raise SetupError('Invalid task manifest')
    return work, data


def docker(work, command, *, writable=False, timeout=35, image=None, checks=None, input_bytes=None):
    if any(',' in str(path) for path in (work, checks) if path is not None):
        raise SetupError('Mount paths must not contain commas')
    mount = f'type=bind,src={work},dst=/workspace' + ('' if writable else ',readonly')
    extra = [] if checks is None else ['--mount', f'type=bind,src={checks},dst=/checks,readonly']
    interactive = [] if input_bytes is None else ['-i']
    with tempfile.TemporaryDirectory(prefix='dot-container-') as tmp:
        cid = Path(tmp) / 'cid'
        try:
            return sp.run(['docker', 'run', '--rm', *interactive, '--pull=never', '--cidfile', str(cid), *FLAGS,
                           '--mount', mount, *extra, '--entrypoint', '/bin/sh', image or IMAGE,
                           '-c', CAPTURE, 'dot-sandbox', command],
                          input=input_bytes, capture_output=True, timeout=timeout)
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
git diff --cached --no-ext-diff --no-textconv --no-renames --binary BASELINE -- . ':!output' ':!TASK.md'
'''


def verify_inputs(directory, entries):
    if not directory.is_dir() or directory.is_symlink() or not isinstance(entries, dict):
        raise SetupError('Missing prepared verification files')
    found = {}
    for path in directory.rglob('*'):
        meta = path.lstat()
        if meta.st_uid != 0 or meta.st_mode & 0o022 or not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode)):
            raise SetupError('Unsafe prepared verification files')
        if stat.S_ISREG(meta.st_mode):
            name = path.relative_to(directory).as_posix()
            clean_path(name)
            # storage.pinned owns this exact descriptor. Never follow an arbitrary
            # /proc symlink or resolve a task back through mutable parent names.
            if (_pinned_task is not None and _pinned_task.parent == Path('/proc/self/fd')
                    and directory.is_relative_to(_pinned_task)):
                body, executable, identity = policy.read_member(directory.relative_to(_pinned_task), name,
                                                               anchor_fd=int(_pinned_task.name))
            else:
                body, executable, identity = policy.read_member(directory, name)
            if identity != (meta.st_dev, meta.st_ino, meta.st_ctime_ns):
                raise SetupError('Prepared input changed during preflight')
            policy.scan_file(name, body)
            found[name] = {'sha256': sha(body), 'executable': executable}
    if found != entries:
        raise SetupError('Prepared verification files have changed; prepare a new task')


def image_id(image=None):
    result = sp.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', image or IMAGE],
                    capture_output=True, text=True, timeout=10)
    digest = result.stdout.strip()
    if result.returncode or not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise SetupError('Load the sandbox image before exporting')
    return digest


def matching_receipt(task, identity):
    return _matching_result(task, identity)


def _matching_result(task, identity, *, fresh=None):
    from compare import evidence_kind
    paths = sorted(task.glob('result-*'))
    kind = 'suite' if fresh is None else 'exit-only'
    if fresh is not None and paths:
        # Only deduplicate against the latest output, never an older outcome.
        try:
            times = {p: p.lstat().st_mtime_ns for p in paths}
            latest = max(times.values())
            paths = [p for p in paths if times[p] == latest]
            if len(paths) != 1:
                return None
        except OSError:
            return None
    for path in paths:
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            options = dict(owner=0,private_file=True)
            record = json.loads(bounded_read(path/'result.json',512*1024,**options))
            if not isinstance(record,dict) or record.get('evidence') != kind:
                continue
            log = bounded_read(path/'tests.log',9*1024*1024,**options)
            patch = bounded_read(path/'changes.patch',9*1024*1024,**options)
            policy.scan(log, path='tests.log')
            policy.patch_scan(patch)
            if (record.get('test_exit') == 0
                    and all(record.get(key) == value for key, value in identity.items())
                    and sha(patch) == identity['patch_sha256']
                    and sha(log) == record.get('test_log_sha256')
                    and (fresh is None or fresh == (patch,log))
                    and kind==evidence_kind(identity['check'],log,record['test_exit'])):
                if kind=='suite' and identity.get('scopes') is not None:
                    from results import receipt
                    receipt(task,path,require_suite=True)
                return path
        except (OSError, ValueError, SetupError, KeyError):
            continue  # Incomplete or damaged results are never reused.
    return None


def check_patch(task, work, diff, data, image, checks):
    if not data.get('snapshot'):
        return docker(work, data['check'], timeout=90, image=image)
    with tempfile.TemporaryDirectory(prefix='dot-verify-', dir=task) as temp:
        candidate = Path(temp) / 'candidate'
        shutil.copytree(task / 'baseline', candidate)
        for path in (candidate, *candidate.rglob('*')):
            os.chown(path, UID, UID)
        if diff:
            applied = docker(candidate, 'git apply --no-index --binary -', writable=True,
                             image=image, input_bytes=diff)
            if applied.returncode:
                raise SetupError('The exported patch could not be applied to the prepared baseline')
        policy.workspace(candidate)
        tested = None
        if data.get('scopes') is not None:
            from checkpoints import collect
            tested = collect(candidate)
        result = docker(candidate, data['check'], timeout=90, image=image, checks=checks)
        result.tested_files = tested
        return result


def private_write(path, data):
    with open(path, 'xb', opener=lambda value, flags: os.open(value, flags, 0o600)) as stream:
        stream.write(data)


def verifier_digest():
    return sha(b''.join((FROM / module).read_bytes() for module in
                        ('dot.py', 'policy.py', 'results.py', 'core.py', 'verify.py', 'compare.py', 'checkpoints.py')))


def export(target, *, resume=False, metrics=None):
    started = time.monotonic()
    work, data = task_data(target)
    task = work.parent
    checks = None
    if data.get('snapshot'):
        verify_inputs(task / 'baseline', data['baseline_files'])
        if data['protected_checks']:
            checks = task / 'checks'
            verify_inputs(checks, data['protected_checks'])
    elif resume:
        raise SetupError('Resume requires a task created by the current prepare/demo command')
    image = image_id(data.get('image'))
    from storage import fingerprint
    workspace_hash = fingerprint(work) if data.get('scopes') is not None else None
    diff = docker(work, DIFF.replace('BASELINE', data['baseline']), image=image)
    if diff.returncode:
        raise SetupError(f'Could not export Git patch (exit {diff.returncode}); workspace was not changed')
    if data.get('scopes') is not None:
        policy.scope_patch(diff.stdout, data['baseline_files'], **data['scopes'], cwd=task)
    policy.patch_scan(diff.stdout)
    identity = {'schema': 2, 'scopes': data.get('scopes'),
                'source_commit': data.get('source_commit'), 'baseline_commit': data['baseline'],
                'patch_sha256': sha(diff.stdout), 'check': data['check'], 'image_id': image,
                'verifier_sha256': verifier_digest(),
                'binding': 'patch-snapshot' if data.get('snapshot') else 'legacy-live-workspace',
                'baseline_files': data.get('baseline_files', {}), 'protected_checks': data.get('protected_checks', {})}
    if resume and metrics is None and (previous := matching_receipt(task, identity)) is not None:
        saved = json.loads(bounded_read(previous/'result.json',512*1024,owner=0,private_file=True))
        print(f"Reusing verified result: {previous} ({saved['evidence']})")
        return 0
    tested = None
    try:
        result = check_patch(task, work, diff.stdout, data, image, checks)
        tested = getattr(result,'tested_files',None)
        log = result.stdout + result.stderr
        outcome = {'test_exit': result.returncode}
    except sp.TimeoutExpired as exc:
        log = (exc.stdout or b'') + (exc.stderr or b'') + b'\nVerification timed out.\n'
        outcome = {'test_exit': None, 'timed_out': True}
    policy.scan(log, path='tests.log')
    from compare import evidence_kind
    kind = evidence_kind(data['check'],log,outcome['test_exit'])
    outcome['evidence'] = kind
    if resume and metrics is None and kind == 'exit-only':
        identical = _matching_result(task, identity, fresh=(diff.stdout,log))
        if identical is not None:
            print(f'Check reran (exit-only); identical output: {identical}')
            return 0
    out = Path(tempfile.mkdtemp(prefix='result-', dir=task))
    private_write(out / 'changes.patch', diff.stdout)
    if kind=='suite' and data.get('scopes') is not None:
        if tested is None:
            raise SetupError('No frozen candidate for scoped export')
        from lifecycle import save
        outcome['tested_files'] = blob_hashes([(Path(n),body,x) for n,(body,x) in tested.items()])
        outcome['checkpoint'] = save(task,'tests-passed',tested=tested)
    private_write(out / 'tests.log', log)
    receipt = out / '.result.tmp'
    count = None
    if metrics is not None:
        measured = json.loads(bounded_read(metrics, 8192, private_file=True))
        if (measured.get('workspace_sha256') != sha(os.fsencode(work))
                or type(measured.get('mcp_context_bytes')) is not int or measured['mcp_context_bytes'] < 0):
            raise SetupError('MCP metrics do not match this workspace')
        count = measured['mcp_context_bytes']
    row = {**identity, **outcome, 'test_log_sha256': sha(log), 'mcp_context_bytes': count,
           'workspace_sha256': workspace_hash if workspace_hash and fingerprint(work)==workspace_hash else None,
           'elapsed_seconds': round(time.monotonic() - started, 3)}
    private_write(receipt, (json.dumps(row, indent=2) + '\n').encode())
    receipt.replace(out / 'result.json')
    print(f"Results: {out} (test exit {outcome['test_exit']}; evidence: {kind})")
    return int(kind not in ('suite','exit-only'))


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


def local_doctor(work, version, image=None):
    arch = ARCHES.get(platform.machine())
    if not arch:
        raise SetupError('Expected an amd64 or arm64 host')
    host = sp.check_output(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], text=True, timeout=10).strip()
    components = host.split('/')
    if len(components) != 2 or components[0] != 'linux' or ARCHES.get(components[1]) != arch:
        raise SetupError('Expected a native Linux Docker daemon')
    info = json.loads(sp.check_output(['docker', 'image', 'inspect', image or IMAGE], timeout=10))[0]
    tag = info['Config'].get('Labels', {}).get('org.opencontainers.image.version') if info['Config'].get('Labels') else None
    if info['Architecture'] != arch or info['Os'] != 'linux' or (version is not None and tag != version):
        raise SetupError('Image OS, architecture or version does not match; use the documented image')
    print(f'Docker: {host}; image: {info["Id"]}; release: {tag or "unlabelled local build"}')
    result = docker(work, 'test "$(id -u)" = 65532 && f=$(mktemp /workspace/.doctor.XXXXXX) && rm "$f"', writable=True, image=image)
    if result.returncode:
        raise SetupError('Docker/image available, but UID 65532 could not create and remove a workspace file')
    print('Workspace: writable by the non-root executor')


def main():
    if os.path.lexists(FROM/'cli.py') == os.path.lexists(FROM/'cli040.py'):
        raise SystemExit('Ambiguous CLI layout')
    if (FROM / 'cli.py').is_file():
        import cli
    else:  # Existing Core updater archive layout.
        import cli040 as cli
    if len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty():
        import dashboard
        return dashboard.main([])
    if len(sys.argv) > 1:
        operation, argv = sys.argv[1], sys.argv[2:]
        try:
            if operation in ('projects', 'permissions', 'playground'):
                if not (FROM / 'sandbox_next' / 'cli.py').is_file():
                    raise SetupError('Project commands require the full source distribution')
                from sandbox_next.cli import main as next_main
                return next_main(operation, argv)
            if operation == 'provider':
                entry = FROM / 'provider/setup.py'
                if not entry.is_file() or entry.resolve() != entry:
                    raise SetupError('Provider requires the full source archive')
                if argv[:1] and argv[0] in ('setup','pair','serve','hermes','opencode','autopilot'):
                    return sp.call(['sh', str(FROM/'dot-sandbox'), 'provider', *argv])
                return sp.call([sys.executable, '-IB', str(entry), *argv])
            if operation == 'connect' and any((FROM/name).exists() for name in ('host_setup/wizard.py','bootstrap.sh','provider/manage.py')):
                entry = FROM/'host_setup/wizard.py'
                if not entry.is_file() or entry.resolve() != entry:
                    raise SetupError('Incomplete connect wizard; recover the full source archive')
                from host_setup.wizard import main as wizard
                return wizard([operation, *argv])
            if operation == 'autopilot' and argv[:1] == ['trusted-copy']:
                if not (FROM / 'sandbox_next' / 'queue_run.py').is_file():
                    raise SetupError('Copy queue requires the full source distribution')
                from sandbox_next.cli import main as next_main
                return next_main('projects', argv[1:])
            if operation == 'autopilot':
                # Keep the optional group out of every existing command's import path.
                try:
                    from importlib.util import find_spec
                    # A regular package elsewhere wins over a namespace, even
                    # with FROM first. Reject that or a mixed namespace before
                    # importing its initializer or any of its submodules.
                    directory = FROM / 'autopilot'
                    entry = directory / 'commands.py'
                    package = find_spec('autopilot')
                    if package is None or package.origin is not None:
                        raise ImportError
                    locations = {Path(p).absolute() for p in package.submodule_search_locations or ()}
                    if (locations != {directory} or directory.is_symlink()
                            or entry.is_symlink() or not entry.is_file()):
                        raise ImportError
                    spec = find_spec('autopilot.commands')
                    if spec is None or spec.origin != str(entry):
                        raise ImportError
                    from autopilot.commands import main as autopilot_main
                except (ImportError, OSError, SyntaxError, ValueError):
                    message = 'Autopilot is missing, incomplete or conflicts with another package.'
                    if '--json' in argv:
                        print(json.dumps(dict(ok=False, code='unavailable', error=message)))
                    else:
                        print('dot-sandbox: ' + message, file=sys.stderr)
                    return 5
                return autopilot_main(argv)
            if operation in cli.NEW or (
                    operation == 'doctor' and len(argv) == 1 and cli.named(argv[0])):
                return cli.dispatch(operation, argv)
            if operation in {'project', 'shell', 'start', 'review-fix'}:
                import projects
                return projects.parser(operation, argv)
            if operation in {'setup', 'build-env', 'checkpoint'}:
                import importlib
                module = {'setup': 'setup_cli', 'build-env': 'build_env', 'checkpoint': 'checkpoints'}[operation]
                return importlib.import_module(module).main(argv)
            if operation == 'metrics':
                import sessions
                return sessions.metrics_main(argv)
            if operation in {'compare', 'branch'}:
                import results
                return results.main(operation, argv)
        except (SetupError, ValueError, OSError, sp.SubprocessError, EOFError, KeyError) as exc:
            print('dot-sandbox: ' + (str(exc) if isinstance(exc, (ValueError, SetupError)) else type(exc).__name__),
                  file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(description=__doc__, epilog='Full source: projects --help | playground demo | permissions inspect')
    sub = parser.add_subparsers(dest='operation', required=True)
    parser.add_argument('--version', action='version', version='Dot Sandbox 0.14.1')
    sub.add_parser('autopilot', help='manage local Autopilot tasks')
    if (FROM/'provider/manage.py').is_file():
        sub.add_parser('provider', help='set up and manage the local Dot API')
    for command, help_text in cli.HELP.items():
        sub.add_parser(command, help=help_text)
    prep = sub.add_parser('prepare', help='prepare an isolated task')
    prep.add_argument('repo', type=Path)
    prep.add_argument('target', type=Path)
    prep.add_argument('--revision', default='HEAD')
    prep.add_argument('--from-commit', help=argparse.SUPPRESS)  # Set by vmhost: the owner's commit.
    prep.add_argument('--include', action='append', required=True)
    prep.add_argument('--check-include', action='append', default=[], help='copy a committed test file for export only')
    prep.add_argument('--task', required=True)
    prep.add_argument('--check', required=True)
    from projects import MODES, IMAGE_NAME, scope_list
    prep.add_argument('--mode', choices=MODES, default='fix')
    prep.add_argument('--image')
    prep.add_argument('--scoped', action='store_true')
    prep.add_argument('--edit', action='append', default=[])
    prep.add_argument('--new', action='append', default=[])
    prep.add_argument('--operator-gid', type=int, help='allow this trusted group to open the task with connect')
    demo = sub.add_parser('demo', help='create the addition demo')
    demo.add_argument('target', type=Path)
    demo.add_argument('--operator-gid', type=int, help=argparse.SUPPRESS)
    connect = sub.add_parser('connect', help='set up or reconnect the private ChatGPT tunnel')
    connect.add_argument('--reconfigure', action='store_true', help='replace the saved tunnel ID or runtime key')
    connect.add_argument('--session', help='use a named private tunnel session')
    connect.add_argument('--image')
    connect.add_argument('--task', type=Path, help='use a protected task from prepare instead of the demo')
    sub.add_parser('workspace', help='print the validated disposable workspace path').add_argument('target', type=Path)
    export_parser = sub.add_parser('export', help='export a checked patch')
    export_parser.add_argument('target', type=Path)
    metric_flags = export_parser.add_mutually_exclusive_group()
    metric_flags.add_argument('--metrics', type=Path, help='optional measured local MCP session report')
    metric_flags.add_argument('--metrics-session', help='include the named session’s latest matching MCP measurements')
    export_parser.add_argument('--resume', action='store_true', help='reuse a verified receipt only for unchanged inputs')
    doctor = sub.add_parser('doctor', help='diagnose a project or workspace')
    doctor.add_argument('workspace', type=Path, nargs='?', metavar='NAME_OR_WORKSPACE',
                        help='named project baseline or a prepared disposable workspace')
    doctor.add_argument('--version')
    doctor.add_argument('--url')
    doctor.add_argument('--token-file', type=Path)
    doctor.add_argument('--ca-file')
    doctor.add_argument('--file', default='sums.py')
    doctor.add_argument('--expect', default='def total(a, b):')
    a = parser.parse_args()
    try:
        gid = getattr(a, 'operator_gid', None)
        image = getattr(a, 'image', None)
        if image is not None and not IMAGE_NAME.fullmatch(image):
            raise SetupError('Invalid local image name')
        if gid is not None and not 0 < gid < 2**32 - 1:
            raise SetupError('Expected a non-root operator group')
        if a.operation == 'prepare':
            if {n.casefold() for n in a.include} & {n.casefold() for n in a.check_include}:
                raise SetupError('Working files and protected check files must not overlap')
            if not a.check.strip():
                raise SetupError('Provide a nonempty check command')
            repo = a.repo.resolve(strict=True)
            if a.from_commit is not None and not OID.fullmatch(a.from_commit):
                raise SetupError('Invalid source commit')
            commit, blobs = source_files(repo, a.revision, a.include)
            checks = source_files(repo, commit, a.check_include)[1] if a.check_include else ()
            scopes = ({'editable': scope_list(a.edit, clean_path, a.check_include),
                       'new': scope_list(a.new, clean_path, a.check_include)}
                      if a.scoped or a.edit or a.new else None)
            stage(a.target, blobs, a.from_commit or commit, a.task, a.check, operator_gid=gid, checks=checks,
                  scopes=scopes, image=image, mode=a.mode)
        elif a.operation == 'demo':
            names = ('sums.py', 'test_sums.py', 'README.md')
            stage(a.target, [(Path(n), (FROM / 'examples/demo' / n).read_bytes(), False) for n in names],
                  None, 'Fix the addition regression in sums.py.', 'python -B -m unittest -q', operator_gid=a.operator_gid)
        elif a.operation == 'connect':
            try:
                work = protected_workspace(a.task) if a.task is not None else None
            except PermissionError as exc:
                raise SetupError('Cannot access the task; prepare it with --operator-gid for this user') from exc
            return runpy.run_path(str(FROM / 'remote/connect.py'))['connect'](
                FROM, image or IMAGE, lambda w, v: local_doctor(w, v, image), a.reconfigure,
                work=work, session_name=a.session)
        elif a.operation == 'export':
            metric = a.metrics
            if a.metrics_session:
                from sessions import metrics_file
                metric, _ = metrics_file(a.metrics_session)
            return export(a.target, resume=a.resume, metrics=metric)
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
    except (SetupError, ValueError) as exc:
        parser.exit(1, f'dot-sandbox: {exc}\n')
    except (OSError, sp.SubprocessError) as exc:
        parser.exit(1, f'dot-sandbox: {type(exc).__name__}; check permissions, input paths and local tools\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())