"""Autopilot, native MCP and MP4 decoding through the guest."""
import base64
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess as sp
import tempfile
import threading
import time

import policy

from . import VMError, transfer
from .guest import STATE, task_id
from .setup import PYTHON
from .tasks import selected

MARKER = 'vm-mcp.json'
# Parsers read untrusted files, so they must not run as the VM user: its docker group amounts to root.
LOCKED = ['setpriv', '--reuid=65534', '--regid=65534', '--clear-groups', '--no-new-privs',
          '--inh-caps=-all', '--bounding-set=-all']
PARSER = dict(root=True, cwd='/', env={'HOME': '/nonexistent'})  # Root only to start setpriv.
_MEDIA = '''import base64,json,sys
sys.path.insert(0,sys.argv[1])
from media073_mp4 import prepare
from vision070_https import VisionError
try: data,times=prepare(sys.stdin.buffer.read(),sys.argv[2]=="1",extract=sys.argv[3]=="1")
except VisionError as e: r=dict(error=str(e))
else: r=dict(urls=data,times=times) if times else dict(mp4=base64.b64encode(data).decode())
print(json.dumps(r))
'''
_COMMIT = '''import json,subprocess,sys
p=json.load(open(sys.argv[1]))
if p.get("source_kind","git")=="git":
    subprocess.run(["git","-C",p["source"],"log","-1","--format=%s",p["commit"]],check=True)
'''


# The host keeps stdin open while it waits. End of input means it gave up, so stop the parser.
_DOCUMENT = '''import base64,json,os,sys,threading
sys.path.insert(0,sys.argv[1])
import documents070
data=sys.stdin.buffer.read(int(sys.argv[4]))
gone=threading.Event()
threading.Thread(target=lambda:(os.read(0,1),gone.set()),daemon=True).start()
try: r=documents070._run(sys.argv[2],data,gone,sys.argv[3])
except InterruptedError: sys.exit(1)
except ValueError as e: r=dict(error=str(e))
else: r['images']=[base64.b64encode(x).decode() for x in r['images']]
print(json.dumps(r))
'''


def _home(guest, *parts):
    """Files here belong to the guest user. Autopilot and MCP refuse to trust anyone else's."""
    home = guest.run(['sh', '-c', 'umask 077; mkdir -p "$HOME/.dot-sandbox-vm"; cd "$HOME" && pwd -P'],
                     umask=0o077).stdout.decode().strip()
    return '/'.join([home, '.dot-sandbox-vm', *parts])


def _folder(root, names):
    root, files, left = Path(root).resolve(strict=True), [], transfer.LIMIT
    for name in names:
        transfer.relative(name)
        path = root
        for part in name.split('/'):
            path = path / part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise VMError('link', 'Links are not copied: ' + ascii(name))
        if not stat.S_ISREG(info.st_mode):
            raise VMError('file', 'Select regular files only: ' + ascii(name))
        with path.open('rb') as f:
            data = f.read(left + 1)
        left -= len(data)
        if left < 0:
            raise VMError('transfer', 'The selected files exceed 64 MiB')
        files.append((name, data, False))
    return files


def autopilot(guest, args):
    source = guest.install()
    return guest.attach(['python3', '-IB', source + '/dot.py', 'autopilot', *args],
                        env={'DOT_SANDBOX_AUTOPILOT_ROOT': _home(guest, 'autopilot')}, umask=0o077)


def autopilot_start(guest, name, config, goal):
    plan = json.loads(Path(config).read_text(encoding='utf-8'))
    if type(plan) is not dict or type(plan.get('files')) is not list or type(plan.get('source')) is not str:
        raise VMError('config', 'The config needs a source path and a files list')
    if plan.get('executor') == 'direct':
        raise VMError('unsupported', 'The direct executor needs a Linux desktop and does not run in the VM')
    folder = plan.get('source_kind', 'git') == 'folder'
    # The VM sees only the selected files, so check here that new files are really new.
    root, create = Path(plan['source']).resolve(strict=True), plan.get('create', [])
    for path in create:
        transfer.relative(path)
        if os.path.lexists(root / path) or (root / path).resolve() != root / path:
            raise VMError('exists', 'A file to create already exists or is behind a link: ' + ascii(path))
    commit, files = ((None, _folder(root, plan['files'])) if folder
                     else selected(root, 'HEAD', plan['files'], absent=create))
    for path, data, _ in files if folder else ():
        try:
            policy.scan_file(path, data)
        except ValueError as exc:
            raise VMError('secret', f'Not copied to the VM: {ascii(path)}: {exc}') from None
    if 'image' not in plan:
        plan['image'] = guest.run(['docker', 'image', 'inspect', '--format', '{{.Id}}',
                                   'dot-sandbox:local']).stdout.decode().strip()
    base = _home(guest, 'inputs', secrets.token_hex(16))
    plan['source'] = base + '/source'
    guest.write(files, plan['source'])
    if not folder:
        git = ['git', '-C', plan['source'], '-c', 'user.name=Dot Sandbox',
               '-c', 'user.email=sandbox@example.invalid']
        guest.run([*git, 'init', '-q', '--template='])
        guest.run([*git, 'add', '--all', '--force'])
        guest.run([*git, 'commit', '-qm', commit])
    guest.write([('plan.json', json.dumps(plan).encode(), False)], base + '/config')
    return autopilot(guest, ['start', name, '--config', base + '/config/plan.json', '--goal', goal, '--json'])


def autopilot_export(guest, key, target):
    if Path(key).name != key or not key.replace('-', '').replace('_', '').isalnum():
        raise VMError('bad_task', 'Use the task ID shown by autopilot status')
    payload = guest.run(['tar', '-C', _home(guest, 'autopilot/autopilot/exports', key), '-cf', '-', '.']).stdout
    commit = guest.run(['python3', '-IBc', _COMMIT, _home(guest, 'autopilot/autopilot/plans', key + '.json')]
                       ).stdout.decode().strip()
    names = transfer.unpack(payload, target)
    if commit:  # result.json is sealed and names the VM's own commit, so add the owner's beside it.
        with open(Path(target) / 'source.json', 'x', encoding='utf-8') as f:
            json.dump(dict(source_commit=commit), f)
    return names


def mcp_prepare(guest, source, target, files, options):
    """The review questions run in this terminal, against the copy in the VM."""
    target = Path(target).absolute()
    if target.exists():
        raise VMError('exists', 'Choose a new task folder')
    copied, trusted, key = _folder(source, files), guest.install(), secrets.token_hex(16)
    base = _home(guest, 'mcp', key)
    guest.write(copied, base + '/source')
    command = ['python3', '-ISB', trusted + '/native_mcp074/prepare.py', '--source', base + '/source',
               '--destination', base + '/copy', '--task', 'case1', '--recipient', 'offline-local']
    for name in files:
        command.append('--file=' + name)
    code = guest.attach([*command, *options], tty=True, umask=0o077,
                        env={'DOT_HOME': _home(guest, 'mcp-review')})
    if code:
        guest.run(['rm', '-rf', '--', base], check=False)
        return code
    target.mkdir(mode=0o700)
    with open(target / MARKER, 'x', encoding='utf-8') as f:
        json.dump(dict(schema=1, id=key, source=trusted), f)
    return 0


def mcp_serve(guest, target):
    """Plain stdio, so an MCP client can start this command itself."""
    try:
        data = json.loads((Path(target) / MARKER).read_text(encoding='utf-8'))
        base, trusted = _home(guest, 'mcp', task_id(data['id'])), data['source']
        if not trusted.startswith(STATE + '/src/'):
            raise KeyError
        task_id(trusted.removeprefix(STATE + '/src/'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise VMError('bad_task', 'This folder is not an MCP task created by this tool') from None
    return guest.attach(['python3', '-ISB', trusted + '/native_mcp074/serve.py', '--state', base + '/copy/state',
                         '--task', 'case1', '--disposable', base + '/copy/project'], umask=0o077)


def mp4(guest, raw, sound, extract, *, python=PYTHON):
    source = guest.install()
    out = guest.run([*LOCKED, python, '-IBc', _MEDIA, source + '/provider061', str(int(sound)), str(int(extract))],
                    data=raw, timeout=90, **PARSER).stdout
    result = json.loads(out)
    if 'error' in result:
        raise VMError('media', result['error'])
    if 'mp4' in result:
        return base64.b64decode(result['mp4'], validate=True), ()
    return result['urls'], tuple(result['times'])


def document(guest, ext, data, language, *, python=PYTHON, cancel=None):
    """Return the parser's JSON, with images still in base64."""
    source = guest.install()
    argv = guest.argv([*LOCKED, python, '-IBc', _DOCUMENT, source + '/provider061', ext, language,
                       str(len(data))], **PARSER)
    deadline = time.monotonic() + 60
    with tempfile.TemporaryFile() as out, sp.Popen(argv, stdin=sp.PIPE, stdout=out, stderr=sp.DEVNULL,
                                                    bufsize=0) as proc:
        def send():
            try:
                left = memoryview(data)
                while left:
                    left = left[proc.stdin.write(left):]
            except OSError:
                pass  # The exit code reports the failure.
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        try:
            while proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError('document extraction cancelled')
                if time.monotonic() > deadline:
                    raise VMError('timeout', 'The VM did not answer in time')
                time.sleep(.05)
        finally:
            if proc.poll() is None and not sender.is_alive():
                proc.stdin.close()  # Killing the client alone would leave the parser running in the VM.
                try:
                    proc.wait(3)
                except sp.TimeoutExpired:
                    pass
            if proc.poll() is None:
                proc.kill()
            sender.join()
        if proc.returncode:
            raise VMError('guest_failed', 'The document parser failed in the VM')
        out.seek(0)
        return json.loads(out.read())
