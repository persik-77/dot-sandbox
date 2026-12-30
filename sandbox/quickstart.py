"""One entry for a first task: `./dot-sandbox quickstart` (Linux, macOS) or `.\\dot-sandbox.ps1 quickstart` (Windows).

It shows what is ready and what is missing before it writes anything, then, with --yes, runs a small first task
in the chosen mode and prints where the export is. Modes:
  local     no Docker, no account: a scripted reference program fixes a bundled fixture in a private copy and
            its own tests run with your Python. Not container-isolated; use it to learn the export flow.
  sandbox   the same task in an isolated container through Trusted Autopilot (needs Docker and the image).
  provider  checks for the local Dot API; sign-in stays a manual step in your own browser.
  both      sandbox and provider.
It never installs packages, uses sudo, signs in or contacts the network. Stdlib only, Python 3.8+.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import re
import tempfile
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 1
MODES = ('local', 'sandbox', 'provider', 'both')
FIXTURE = {
    'calc/__init__.py': '',
    'calc/ops.py': 'def add(a, b):\n    return a - b\n',
    'tests/__init__.py': '',
    'tests/test_ops.py': 'import unittest\nfrom calc.ops import add\n\n\nclass Ops(unittest.TestCase):\n'
                         '    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n',
}
CHANGE = {
    'calc/ops.py': 'def add(a, b):\n    return a + b\n',
    'tests/test_add.py': 'import unittest\nfrom calc.ops import add\n\n\nclass Add(unittest.TestCase):\n'
                         '    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n',
}


class Stop(Exception):
    def __init__(self, message, code=3):
        super().__init__(message)
        self.code = code


def default_state():
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'DotSandbox' / 'quickstart'
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/dot-sandbox/quickstart'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share') / 'dot-sandbox' / 'quickstart'


def _run(argv, timeout=8):
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout.decode(errors='replace').strip()
    except (OSError, subprocess.SubprocessError):
        return None, ''


def _python311():
    if sys.version_info >= (3, 11):
        return sys.executable
    names = ['python3.14', 'python3.13', 'python3.12', 'python3.11', 'python3', 'python'] + (['py'] if os.name == 'nt' else [])
    for name in names:
        path = shutil.which(name)
        if not path:
            continue
        code, out = _run([path] + (['-3'] if name == 'py' else []) + ['-I', '-c', 'import sys;print(sys.version_info[:2]>=(3,11))'])
        if code == 0 and out == 'True':
            return path
    return None


def _chrome():
    names = ('google-chrome', 'google-chrome-stable', 'chrome', 'chromium')
    found = next((shutil.which(n) for n in names if shutil.which(n)), None)
    places = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
              os.path.expandvars(r'%ProgramFiles%\Google\Chrome\Application\chrome.exe')]
    return found or next((p for p in places if os.path.isfile(p)), None)


def _admin():
    if hasattr(os, 'geteuid'):
        return os.geteuid() == 0
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return None


def detect(env=None):
    """Read-only facts about this host. Each value is a fact or None; nothing is installed or changed."""
    env = os.environ if env is None else env
    docker = shutil.which('docker')
    docker_ok = image = None
    if docker:
        code, _ = _run([docker, 'info', '--format', '{{.ServerVersion}}'])
        docker_ok = code == 0
        if docker_ok:
            code, out = _run([docker, 'image', 'inspect', '-f', '{{.Id}}', 'dot-sandbox:local'])
            image = out if code == 0 and out.startswith('sha256:') else None
    display = bool(env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')) or sys.platform in ('darwin', 'win32')
    admin = _admin()
    return dict(os=platform.system(), machine=platform.machine(), python=platform.python_version(),
                python311=_python311(), uv=shutil.which('uv'), git=shutil.which('git'), docker=docker,
                docker_access=docker_ok, image=image, chrome=_chrome(), display=display, admin=admin,
                wsl=bool(env.get('WSL_DISTRO_NAME')), source=str(ROOT), version=_version())


def _version():
    try:
        return (ROOT / 'VERSION').read_text().strip()
    except OSError:
        return None


def integrity(root=ROOT):
    """Check SHA256SUMS next to the source if present. Missing file is reported, not treated as success."""
    sums = root / 'SHA256SUMS'
    if not sums.is_file():
        return dict(status='not_verified', reason='no SHA256SUMS next to the source')
    bad = []
    for line in sums.read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split(None, 1)
        path = root / name.lstrip('*')
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            bad.append(name)
    return dict(status='ok' if not bad else 'mismatch', mismatched=bad[:20])


def plan(mode, facts):
    """Steps in order. kind: ready | download | login | manual | privileged. Nothing here runs anything."""
    steps = []
    add = lambda kind, what, how='': steps.append(dict(kind=kind, what=what, how=how))
    need_cli = mode in ('sandbox', 'provider', 'both')
    if facts['python311']:
        add('ready', 'Python 3.11+ for the main CLI', facts['python311'])
    elif need_cli:
        add('download', 'Install Python 3.11 or newer for your user (no admin needed with uv or python.org)',
            'https://www.python.org/downloads/ or: uv python install 3.11')
    else:
        add('ready', 'Python %s runs the local first task; the main CLI later needs 3.11+' % facts['python'])
    if mode in ('sandbox', 'both'):
        if facts['os'] != 'Linux':
            add('manual', 'Sandbox containers run in Linux: on Windows use WSL2, on macOS a Linux VM',
                './dot-sandbox vm setup  (see docs/vm-hosts.md)')
        elif not facts['docker']:
            add('privileged', 'Install Docker Engine (needs an administrator)', 'https://docs.docker.com/engine/install/')
        elif not facts['docker_access']:
            add('privileged', 'Give your user access to the Docker daemon, or start it', 'sudo usermod -aG docker $USER  (then log in again)')
        elif not facts['image']:
            add('download', 'Build the local image dot-sandbox:local (downloads base layers)', './dot-sandbox setup --build')
        else:
            add('ready', 'Docker and image dot-sandbox:local', facts['image'][:19])
        if not facts['git']:
            add('download', 'Install Git', 'https://git-scm.com/downloads')
    if mode in ('provider', 'both'):
        add('ready' if facts['uv'] else 'download', 'uv runs Provider with pinned packages',
            facts['uv'] or 'https://docs.astral.sh/uv/getting-started/installation/')
        add('ready' if facts['chrome'] else 'download',
            'Chrome found: %s (Provider expects Google Chrome Stable)' % facts['chrome'] if facts['chrome'] else 'Google Chrome Stable',
            '' if facts['chrome'] else 'https://www.google.com/chrome/')
        if not facts['display']:
            add('manual', 'A desktop session for browser sign-in (this host has no display)',
                'Run on a desktop, or follow provider/README.md for a remote viewer')
        add('login', 'Sign in to ChatGPT in the Provider browser window yourself', './dot-sandbox provider up')
    if facts['admin']:
        add('manual', 'You are running as root/administrator; run as your normal user instead',
            'WSL: create a user with adduser, then wsl -u NAME' if facts.get('wsl') else '')
    return steps


def ready(steps):
    # Sign-in is the owner's own step after quickstart; it never blocks the check.
    return all(s['kind'] in ('ready', 'login') for s in steps)


class State:
    """Private quickstart state with a manifest of created paths and a journal for interrupted runs."""

    def __init__(self, root):
        self.root = Path(root)

    def validate(self, remove=False):
        root=self.root.absolute()
        for p in (root, *root.parents):
            if p.is_symlink() or (os.name=='nt' and p.exists() and getattr(p.stat(),'st_file_attributes',0)&1024):
                raise Stop('use a dedicated state directory without links',5)
        if not root.exists():return
        if not root.is_dir() or root in (Path.home(),Path.cwd(),Path(root.anchor)):
            raise Stop('dedicated quickstart state required',5)
        marker=root/'.quickstart-v1'
        if not any(root.iterdir()) and not remove:return
        if marker.is_symlink() or not marker.is_file() or marker.read_bytes()!=b'dot-sandbox quickstart v1\n':
            raise Stop('not an owned quickstart directory; choose a fresh directory',5)
        for path in root.rglob('*'):
            if (path.is_symlink() or getattr(path.stat(),'st_file_attributes',0)&1024 or
                    not (path.is_dir() or path.is_file() and path.stat().st_nlink==1)):
                raise Stop('unsafe entry in state',5)
        if remove:
            manifest=self.load('manifest.json',{})
            if not isinstance(manifest,dict) or not isinstance(manifest.get('artifacts'),dict):
                raise Stop('no completed quickstart manifest',5)
            expected=manifest['artifacts']
            for path in root.rglob('*'):
                rel=path.relative_to(root).as_posix()
                if path.is_dir() and any(n.startswith(rel+'/') for n in expected):continue
                if path.is_file() and re.fullmatch(r'\.quickstart-v1|manifest\.json|config\.json(?:\.bak-\d+)?',rel):continue
                if rel not in expected or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected[rel]:
                    raise Stop('unrecognized or changed files; nothing removed',5)

    def _private(self, path):
        path.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise Stop('state path is a symlink: %s' % path, 5)
        if os.name != 'nt':
            os.chmod(path, 0o700)

    def load(self, name, default):
        try:
            return json.loads((self.root / name).read_text())
        except (OSError, ValueError):
            return default

    def write(self, name, value):
        self._private(self.root)
        fd,name_tmp=tempfile.mkstemp(dir=str(self.root))
        tmp=Path(name_tmp)
        try:
            with os.fdopen(fd,'w') as stream:
                json.dump(value,stream,indent=1)
                stream.flush();os.fsync(stream.fileno())
            json.loads(tmp.read_text())
            os.replace(str(tmp),str(self.root/name))
        finally:
            if tmp.exists():tmp.unlink()

    def recover(self):
        """Move interrupted work aside after consent. Never discard unknown edits."""
        journal = self.load('journal.json', None)
        if not journal:
            return None
        removed = []
        created=journal.get('created') if isinstance(journal,dict) else None
        if not isinstance(created,list) or any(not isinstance(n,str) or not re.fullmatch(
                r'(work|exports)/\d{8}-\d{6}-[0-9a-f]{6}',n) for n in created):
            raise Stop('invalid recovery journal; nothing removed',5)
        if set(created).intersection(self.load('manifest.json',{}).get('created',[])):
            raise Stop('completed run in recovery journal; inspect before continuing',5)
        for path in reversed(created):
            p = self.root / path
            if p.exists():
                saved=Path(tempfile.mkdtemp(prefix='recovered-',dir=str(self.root))) / p.name
                p.rename(saved)
                removed.append(saved.relative_to(self.root).as_posix())
        (self.root / 'journal.json').unlink()
        return removed

    def begin(self, created):
        self.validate()
        self._private(self.root)
        marker=self.root/'.quickstart-v1'
        if not marker.exists():
            with marker.open('xb') as f:f.write(b'dot-sandbox quickstart v1\n')
        self.write('journal.json', dict(created=created, at=time.time()))

    def commit(self, created, config):
        manifest = self.load('manifest.json', dict(format=FORMAT, created=[], runs=0))
        manifest['created'] = sorted(set(manifest['created']) | set(created))
        artifacts=manifest.setdefault('artifacts',{})
        for name in created:
            for p in (self.root/name).rglob('*'):
                if p.is_file():artifacts[p.relative_to(self.root).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
        manifest['runs'] += 1
        manifest['version'] = _version()
        old = self.load('config.json', None)
        if old is not None and old != config:
            numbers=[int(p.name.rsplit('-',1)[1]) for p in self.root.glob('config.json.bak-*')
                     if p.name.rsplit('-',1)[1].isdigit()]
            n=max(numbers,default=0)+1
            with (self.root / ('config.json.bak-%d' % n)).open('x') as out:
                json.dump(old,out);out.flush();os.fsync(out.fileno())
        self.write('config.json', config)
        self.write('manifest.json', manifest)
        (self.root / 'journal.json').unlink()

    def undo(self):
        backups = sorted(self.root.glob('config.json.bak-*'), key=lambda p: int(p.name.rsplit('-', 1)[1]))
        if not backups:
            raise Stop('nothing to undo: no earlier configuration', 4)
        os.replace(str(backups[-1]), str(self.root / 'config.json'))
        return self.load('config.json', None)

    def uninstall(self):
        if not self.root.exists():
            return dict(removed=[], kept=[])
        self.validate(remove=True)
        shutil.rmtree(str(self.root))
        return dict(removed=[str(self.root)], kept=[])


def _patch(before, after):
    import difflib
    out = []
    for name in sorted(set(before) | set(after)):
        a, b = before.get(name), after.get(name)
        if a == b:
            continue
        out.append('diff --git a/%s b/%s\n' % (name, name))
        if a is None:
            out.append('new file mode 100644\n')
        out.extend(difflib.unified_diff((a or '').splitlines(True), (b or '').splitlines(True),
                                        '/dev/null' if a is None else 'a/' + name, 'b/' + name))
    return ''.join(out)


def local_task(state, fail_after=None):
    """Fix the bundled fixture in a private copy; the new test must fail before and pass after."""
    run_id = time.strftime('%Y%m%d-%H%M%S') + '-' + os.urandom(3).hex()
    work, export = 'work/' + run_id, 'exports/' + run_id
    state.begin([work, export])
    started = time.monotonic()
    original = state.root / work / 'original'
    for name, text in FIXTURE.items():
        (original / name).parent.mkdir(parents=True, exist_ok=True)
        (original / name).write_bytes(text.encode())
    copy = state.root / work / 'copy'
    shutil.copytree(str(original), str(copy))
    if fail_after == 'copy':
        raise Stop('simulated interruption after the copy', 9)
    test = CHANGE['tests/test_add.py']
    (copy / 'tests/test_add.py').write_bytes(test.encode())
    py = [sys.executable, '-I', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-t', '.']
    env = dict(PATH=os.environ.get('PATH', ''), PYTHONDONTWRITEBYTECODE='1', SYSTEMROOT=os.environ.get('SYSTEMROOT', ''))
    before = subprocess.run(py, cwd=str(copy), capture_output=True, timeout=60, env=env)
    if before.returncode == 0:
        raise Stop('the new test passed before the fix; nothing was proven', 6)
    for name, text in CHANGE.items():
        (copy / name).write_bytes(text.encode())
    after = subprocess.run(py, cwd=str(copy), capture_output=True, timeout=60, env=env)
    out = state.root / export
    out.mkdir(parents=True)
    changed = {n: (copy / n).read_text() for n in sorted(set(FIXTURE) | set(CHANGE))}
    patch = _patch(FIXTURE, changed)
    (out / 'changes.patch').write_bytes(patch.encode())  # bytes match patch_sha256 on every OS
    (out / 'tests.log').write_text('before fix (must fail):\n' + before.stderr.decode(errors='replace')[-4000:]
                                   + '\nafter fix:\n' + after.stderr.decode(errors='replace')[-4000:])
    result = dict(mode='local', isolated=False, executor='scripted reference program (not a model)',
                  failed_before=before.returncode != 0, passed_after=after.returncode == 0,
                  changed=sorted(n for n in changed if FIXTURE.get(n) != changed[n]),
                  patch_sha256=hashlib.sha256(patch.encode()).hexdigest(),
                  original_unchanged=all((original / n).read_text() == t for n, t in FIXTURE.items()),
                  seconds=round(time.monotonic() - started, 3))
    (out / 'result.json').write_text(json.dumps(result, indent=1))
    if fail_after == 'export':
        raise Stop('simulated interruption after the export', 9)
    if not result['passed_after']:
        raise Stop('checks failed after the change; see ' + str(out / 'tests.log'), 7)
    return [work, export], dict(result, export=str(out))


def sandbox_task(facts):
    """Isolated first task through the existing Trusted runner (sandbox.recipes.regression_fix)."""
    code = ('import json,sys;sys.path.insert(0,sys.argv[1]);from sandbox import recipes;import shutil;'
            'lab=recipes.Lab(sys.argv[2]);r=recipes.regression_fix(lab);shutil.rmtree(lab.base,True);print(json.dumps(r))')
    started = time.monotonic()
    done = subprocess.run([facts['python311'], '-I', '-B', '-c', code, str(ROOT), facts['image']],
                          capture_output=True, timeout=900)
    try:
        result = json.loads(done.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Stop('isolated task did not report a result: ' + done.stderr.decode(errors='replace')[-400:], 7)
    result.update(mode='sandbox', isolated=True, seconds=round(time.monotonic() - started, 3))
    if result.get('status') != 'PASS':
        raise Stop('isolated task failed: ' + json.dumps(result)[:400], 7)
    return result


def render(mode, facts, steps, check):
    lines = ['Dot Sandbox quickstart (%s, %s %s, Python %s)' % (facts['version'], facts['os'], facts['machine'], facts['python']),
             'Mode: %s' % mode, '']
    marks = dict(ready='[ok]', download='[download]', login='[sign-in]', manual='[manual]', privileged='[admin]')
    for s in steps:
        lines.append('%-11s %s%s' % (marks[s['kind']], s['what'], ('\n            ' + s['how']) if s['how'] and s['kind'] != 'ready' else ''))
    lines.append('')
    if ready(steps):
        lines.append('Ready. Nothing has been written yet.' + ('' if check else ' Run again with --yes to do the first task.'))
    else:
        lines.append('Not ready: do the steps above yourself, then run this again. Nothing has been written.')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='dot-sandbox quickstart', description=__doc__.split('\n')[0])
    parser.add_argument('--mode', choices=MODES, default='local')
    parser.add_argument('--yes', action='store_true', help='write state and run the first task')
    parser.add_argument('--check', action='store_true', help='only show what is ready and missing')
    parser.add_argument('--recover',action='store_true',help='move interrupted work aside and stop')
    parser.add_argument('--undo', action='store_true', help='restore the previous quickstart configuration')
    parser.add_argument('--uninstall', action='store_true', help='remove the quickstart state directory only')
    parser.add_argument('--state', type=Path, default=None)
    parser.add_argument('--json', action='store_true')
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['quickstart']:
        argv = argv[1:]  # Windows launchers forward the command name.
    args = parser.parse_args(argv)
    state = State(args.state or Path(os.environ.get('DOT_QUICKSTART_STATE') or default_state()))
    out = dict(mode=args.mode)
    try:
        if sum((args.yes,args.undo,args.uninstall,args.check,args.recover))>1:raise Stop('choose a single action',5)
        state.validate()
        if args.uninstall:
            out.update(action='uninstall', **state.uninstall())
            return _emit(out, args.json, 'Removed %s. Source, images and Provider profiles were not touched.' % state.root)
        if args.undo:
            out.update(action='undo', config=state.undo())
            return _emit(out, args.json, 'Restored the previous configuration: %s' % out['config'])
        recovered = state.recover() if (args.yes or args.recover) and (state.root / 'journal.json').exists() else None
        if args.recover:
            out.update(recovered=recovered or [])
            return _emit(out,args.json,'Preserved partial work: '+str(recovered or []))
        facts = detect()
        steps = plan(args.mode, facts)
        out.update(facts=facts, steps=steps, ready=ready(steps), integrity=integrity(), recovered=recovered)
        text = render(args.mode, facts, steps, args.check)
        if recovered is not None:
            text = 'A previous run was interrupted; preserved %d partial paths.\n' % len(recovered) + text
        if args.check or not args.yes or not ready(steps):
            _emit(out, args.json, text)
            return 0 if ready(steps) else 3
        config = dict(format=FORMAT, mode=args.mode, version=facts['version'])
        if args.mode == 'local':
            created, result = local_task(state, os.environ.get('DOT_QUICKSTART_FAIL_AFTER'))
        else:
            created, result = [], (sandbox_task(facts) if args.mode in ('sandbox', 'both') else
                                    dict(mode='provider', note='Provider is ready to start: ./dot-sandbox provider up'))
            state.begin(created)
        state.commit(created, config)
        out.update(result=result)
        summary = text + '\n\nFirst task done in %.1f s. ' % result.get('seconds', 0)
        if 'export' in result:
            summary += 'Review %s/changes.patch, tests.log and result.json.' % result['export']
        return _emit(out, args.json, summary)
    except Stop as stop:
        out.update(error=str(stop), code=stop.code)
        _emit(out, args.json, 'Stopped: %s' % stop, stream=sys.stderr)
        return stop.code


def _emit(out, as_json, text, stream=None):
    print(json.dumps(out, indent=1, default=str) if as_json else text, file=stream or sys.stdout)
    return out.get('code', 0)


if __name__ == '__main__':
    sys.exit(main())