"""Shared, consent-gated host operations. Never execute project commands here."""
import os
from importlib.util import find_spec
from pathlib import Path
import platform
import shutil
import subprocess as sp
import sys
import tempfile

import core

ROOT = Path(__file__).resolve().parents[1]


class Problem(Exception):
    """Only fixed, non-sensitive operator messages belong here."""


def local_package(name):
    # A same-named regular package in site-packages wins over a local
    # namespace, even with the distribution at sys.path[0]. Do not import it.
    directory = ROOT/name
    spec = find_spec(name)
    if (spec is None or spec.origin is not None or directory.is_symlink()
            or {Path(p).absolute() for p in spec.submodule_search_locations or ()} != {directory}):
        raise Problem('Incomplete installation or conflicting Python package. Use the full source archive.')


def confirm(message):
    return input(message + ' [y/N] ').strip().lower() in ('y', 'yes')


def consent(message):
    if not confirm(message):
        raise Problem('Cancelled; permission was not granted.')


def host(path, mib=1024):
    if platform.system() == 'Darwin' and platform.machine() in core.ARCHES:
        pass
    elif platform.system() != 'Linux' or platform.machine() not in core.ARCHES:
        raise Problem('Requires Linux x86_64 or aarch64.')
    if os.getuid() == 0 or os.geteuid() != os.getuid():
        raise Problem('Run as an ordinary user, not sudo/root.')
    if sys.version_info < (3, 11):
        raise Problem('Install Python 3.11+ and retry.')
    while not path.exists():
        path = path.parent
    if not path.is_dir() or not os.access(path, os.W_OK | os.X_OK):
        raise Problem('Choose a writable installation or state directory.')
    if shutil.disk_usage(path).free < mib * 1024**2:
        raise Problem(f'Free at least {mib} MiB in the destination filesystem.')


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            if os.name == 'nt':
                out.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def private_bytes(path, limit=65536):
    if os.name == 'nt':
        import stat
        from windows.win_os import private_ok, reject_reparse
        path = Path(path)
        if not path.is_absolute() or path.resolve(strict=True)!=path:
            raise Problem('Invalid private file path.')
        for parent in path.parents:
            reject_reparse(parent)
        if not private_ok(path.parent) or not private_ok(path):
            raise Problem('Private file ACL required.')
        before=path.lstat()
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as src:
            meta=os.fstat(src.fileno())
            if not (stat.S_ISREG(meta.st_mode) and meta.st_nlink==1 and meta.st_size<=limit
                    and os.path.samestat(before,meta)):
                raise Problem('Invalid private file.')
            data=src.read(limit+1)
            if len(data)!=meta.st_size or not os.path.samestat(meta,path.lstat()):
                raise Problem('Private file changed.')
            return data
    return core.bounded_read(path, limit, owner=os.getuid(), private_file=True)


def packages(names):
    if not names:
        return
    plan = ' '.join(dict.fromkeys(names))
    if not shutil.which('apt-get') or not shutil.which('sudo'):
        raise Problem(f'Automatic installation needs sudo and apt. Install {plan} with your distribution tools and retry.')
    consent('Install missing packages via sudo apt-get (including dependencies): ' + plan + '?')
    sp.run(['sudo', '--', 'apt-get', 'install', '--no-install-recommends', *plan.split()], check=True)


def docker(*, need_git=True):
    if platform.system() == 'Darwin' and not shutil.which('docker'):
        raise Problem('Docker unavailable. Start the local daemon and verify docker info works as this user.')
    tools = [('docker', 'docker.io')]
    if need_git:
        tools.append(('git', 'git'))
    packages([pkg for cmd, pkg in tools if not shutil.which(cmd)])
    if platform.system() == 'Darwin':
        from darwin074.docker_local import selected
        try:
            sock = selected()
        except ValueError as exc:
            raise Problem(str(exc)) from None
        if sock is None:
            raise Problem('Docker unavailable. Start the local daemon and verify docker info works as this user.')
        os.environ['DOCKER_HOST'] = 'unix://' + str(sock)
    elif os.environ.get('DOCKER_HOST', 'unix:///var/run/docker.sock') != 'unix:///var/run/docker.sock' or os.environ.get('DOCKER_CONTEXT', 'default') != 'default':
        raise Problem('Select the default local Docker daemon. Remote mounts are not supported.')
    try:
        endpoint = sp.check_output(['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'],
                                   stderr=sp.DEVNULL, timeout=10).strip()
        if platform.system() != 'Darwin' and endpoint != b'unix:///var/run/docker.sock':
            raise Problem('Select the local default Docker context, not a remote daemon.')
        if platform.system() == 'Darwin' and not endpoint.startswith(b'unix://'):
            raise Problem('Select the local default Docker context, not a remote daemon.')
        info = sp.check_output(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'],
                               text=True, stderr=sp.DEVNULL, timeout=10).strip().split('/')
        if len(info) != 2 or info[0] != 'linux' or core.ARCHES.get(info[1]) != core.ARCHES[platform.machine()]:
            raise Problem('Select a native Linux Docker daemon for this CPU.')
    except (OSError, sp.SubprocessError):
        raise Problem('Docker unavailable. Start the local daemon and verify docker info works as this user.') from None
    print('Docker: local Linux daemon accessible.')


def image(target, name=None):
    import re
    tag = name or f'dot-sandbox:071-{target}'
    if target not in ('base', 'python', 'javascript') or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9./:_-]*', tag):
        raise Problem('Use a local Docker image name or sha256 ID.')

    def inspect():
        return sp.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag],
                      text=True, capture_output=True, timeout=10)

    found = inspect()
    if found.returncode:
        if name:
            raise Problem('Selected image is not installed. Load a verified local image first.')
        consent(f'Build only {tag} from the distribution Dockerfile (downloads build dependencies)?')
        sp.run(['docker', 'build', '--target', target, '-t', tag, str(ROOT)], check=True)
        found = inspect()
    identity = found.stdout.strip()
    if found.returncode or not re.fullmatch('sha256:[0-9a-f]{64}', identity):
        raise Problem('Could not pin the local image. Check docker image inspect.')
    return identity


def checked(function, *args):
    try:
        return function(*args)
    except Problem as exc:
        print(str(exc), file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print('Interrupted. Inspect status before continuing.', file=sys.stderr)
        return 130
    except SystemExit as exc:
        return exc.code if type(exc.code) is int else 1
    except Exception as exc:
        # Never echo HTTP errors, external programs, untrusted inputs or credentials.
        print(f'{type(exc).__name__}: check the last step and private paths before retrying.', file=sys.stderr)
    return 1
