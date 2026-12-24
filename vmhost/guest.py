"""Run commands in the guest and keep one matching source copy there."""
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import subprocess as sp

from . import VMError, transfer

ROOT = Path(__file__).resolve().parents[1]
STATE = '/var/lib/dot-sandbox-vm'
SKIP = {'.git', '__pycache__', 'node_modules', 'media'}
# Values travel as base64 so no host shell, wsl.exe or ssh layer can requote them.
_BOOT = '''import base64,json,os,sys
a,e,d,u=json.loads(base64.b64decode("%s"))
os.umask(u)
os.environ.update(e)
os.chdir(d or os.path.expanduser("~"))
sys.stdout.flush()
try: os.execvp(a[0],a)
except OSError: sys.exit(127)
'''
_EXTRACT = '''import io,os,sys,tarfile
dest=sys.argv[1]
os.makedirs(os.path.dirname(dest),mode=0o755,exist_ok=True)
os.mkdir(dest,0o755)
with tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read())) as t:
    for m in t:
        assert m.isreg()
        p=os.path.join(dest,m.name)
        os.makedirs(os.path.dirname(p),mode=0o755,exist_ok=True)
        with open(p,"xb") as f: f.write(t.extractfile(m).read())
        os.chmod(p,m.mode)
'''
_PROBE = '''import json,os,platform,shutil,subprocess,sys
def ok(*a):
    try: return subprocess.run(a,capture_output=True,timeout=20).returncode==0
    except (OSError,subprocess.SubprocessError): return False
print(json.dumps(dict(system=platform.system(),machine=platform.machine(),kernel=platform.release(),
 python=list(sys.version_info[:3]),uid=os.getuid(),gid=os.getgid(),docker=ok("docker","info"),
 image=ok("docker","image","inspect","dot-sandbox:local"),
 git=bool(shutil.which("git")),ffmpeg=os.path.isfile("/usr/bin/ffmpeg"))))
'''


class Guest:
    """backend.argv(command, root=, tty=) returns the host argv for one guest command."""

    def __init__(self, backend):
        self.backend = backend

    def argv(self, command, *, root=False, tty=False, env=None, cwd=None, umask=0o022):
        spec = json.dumps([list(command), env or {}, cwd, umask]).encode()
        boot = (_BOOT % base64.b64encode(spec).decode()).encode()
        code = "exec(__import__('base64').b64decode('%s'))" % base64.b64encode(boot).decode()
        result = self.backend.argv(['python3', '-IBc', code], root=root, tty=tty)
        if sum(map(len, result)) > 30000:  # Windows allows 32767 characters.
            raise VMError('too_long', 'The command is too long; shorten the task text')
        return result

    def run(self, command, *, data=b'', timeout=120, check=True, **options):
        try:
            result = sp.run(self.argv(command, **options), input=data, capture_output=True, timeout=timeout)
        except sp.TimeoutExpired:
            raise VMError('timeout', 'The VM did not answer in time; the command may still be running') from None
        except OSError:
            raise VMError('missing_vm', self.backend.help) from None
        if check and result.returncode:
            detail = result.stderr.decode('utf-8', 'replace').strip()[-2000:]
            raise VMError('guest_failed', f'VM command failed ({result.returncode}): {detail}')
        return result

    def attach(self, command, **options):
        """Hand this terminal or these pipes directly to the guest command."""
        try:
            return sp.call(self.argv(command, **options))
        except OSError:
            raise VMError('missing_vm', self.backend.help) from None

    def probe(self):
        out = self.run(['python3', '-IBc', _PROBE], timeout=60).stdout
        try:
            facts = json.loads(out)
        except ValueError:
            raise VMError('guest_failed', 'The VM returned an unreadable status') from None
        problems = []
        if facts['system'] != 'Linux':
            problems.append('the guest is not Linux')
        if facts['python'] < [3, 11]:
            problems.append('Python 3.11 or newer is missing')
        problems += [text for name, text in (('git', 'Git is missing'), ('docker', 'Docker is not ready'),
                                           ('image', 'the dot-sandbox:local image is missing')) if not facts[name]]
        return {**facts, 'problems': problems, 'ready': not problems}

    def write(self, files, target, *, root=False):
        self.run(['python3', '-IBc', _EXTRACT, target], data=transfer.pack(files), root=root)

    def install(self):
        """Copy this exact checkout once. A digest names it, so versions never mix."""
        files = checkout()
        digest = hashlib.sha256(transfer.pack(files)).hexdigest()
        target = f'{STATE}/src/{digest[:32]}'
        if self.run(['test', '-d', target], check=False, root=True).returncode:
            # Rename last: an interrupted or parallel copy never looks complete.
            partial = f'{target}.{secrets.token_hex(8)}'
            self.write(files, partial, root=True)
            self.run(['sh', '-c', 'mv -T -- "$1" "$2" 2>/dev/null || { rm -rf -- "$1"; test -d "$2"; }',
                      'sh', partial, target], root=True)
        return target


def checkout(root=ROOT):
    """List distributed files only: never .env, keys or other untracked local state."""
    if (root / '.git').exists():
        listed = sp.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=True)
        names = [n for n in listed.stdout.decode().split('\0') if n]
    else:
        names = [p.relative_to(root).as_posix() for p in sorted(root.rglob('*'))]
    files = []
    for name in sorted(names):
        path, parts = root / name, name.split('/')
        if (any(p in SKIP or p.startswith('.venv') for p in parts) or path.suffix == '.pyc'
                or parts[-1].startswith('.env') or path.is_symlink() or not path.is_file()):
            continue
        data = path.read_bytes()
        files.append((name, data, data[:2] == b'#!'))
    return files


def task_id(value):
    if type(value) is not str or not re.fullmatch('[a-f0-9]{32}', value):
        raise VMError('bad_task', 'This folder is not a VM task created by this tool')
    return value
