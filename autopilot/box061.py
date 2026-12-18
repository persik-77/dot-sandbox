"""One disposable container per executor or protected command. No writable binds."""
import json
import math
import os
from pathlib import Path
import re
import resource
import subprocess as sp
import tempfile
import time

import core

# The program and its results are untrusted. Only the host chooses grants,
# evaluates exact output, and creates a patch from the checked inventory.
_BOOT = '''
import json, os, shutil, stat, subprocess, sys
from pathlib import Path
job=json.load(sys.stdin)
work=Path('/workspace')
if job['edit']:
    work=Path('/tmp/project')
    shutil.copytree('/workspace',work)
    for p in (work,*work.rglob('*')):
        p.chmod(p.stat().st_mode | 0o200)
os.chdir(work)
for argv in job['steps']:
    if subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL).returncode:
        sys.exit(120)
if not job['edit']:
    os.execvp(job['argv'][0],job['argv'])
if subprocess.run(job['argv'], input=json.dumps(job['request']).encode(),stdout=subprocess.DEVNULL).returncode:
    sys.exit(121)
files={}
for p in work.rglob('*'):
    info=p.lstat()
    if stat.S_ISDIR(info.st_mode): continue
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1: sys.exit(122)
    files[str(p.relative_to(work))]=[p.read_bytes().decode(),bool(info.st_mode&0o111)]
print(json.dumps(files,ensure_ascii=False))
'''
_ENV = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/nonexistent',
        'DOCKER_HOST': 'unix:///var/run/docker.sock'}
MAX_BYTES = 4 * 1024 * 1024


def require(value):
    if not value:
        raise ValueError('Unsafe or unavailable project operation')


def time_left(deadline):
    if deadline is None:
        return 5
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('project deadline exceeded')
    return min(5, left)


def inspect_image(image, deadline=None):
    require(re.fullmatch('sha256:[a-f0-9]{64}', image))
    info, = json.loads(sp.check_output(['docker', 'image', 'inspect', image], env=_ENV,
                                       stderr=sp.DEVNULL, timeout=time_left(deadline)))
    require(info['Id'] == image and not info['Config'].get('Volumes'))


def materialize(root, tree):
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    for path, data, executable in tree:
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if executable else 0o644)
    for p in root.rglob('*'):
        if p.is_dir():
            p.chmod(0o755)


def _limit():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES + 1, MAX_BYTES + 1))


def run(plan, tree, deadline, *, request=None, check=None):
    editing = request is not None
    if check is None:
        require(editing)
        check = {}
    job = dict(edit=editing, steps=plan['prepare'] + ([] if editing else plan['build']),
               argv=plan['executor'] if editing else check['argv'], request=request)
    with tempfile.TemporaryDirectory(prefix='dot061-') as name, tempfile.TemporaryFile() as output:
        root = Path(name)
        source, cid = root/'files', root/'cid'
        require(not any(c in str(source) for c in ',"\r\n'))
        materialize(source, tree)
        remaining = deadline - time.monotonic()
        require(remaining > 0)
        args = ['docker', 'run', '--rm', '--pull=never', '-i', '--cidfile', str(cid),
                '--network=none', '--ipc=private', '--read-only', '--cap-drop=ALL',
                '--security-opt=no-new-privileges', '--user=65532:65532', '--log-driver=none',
                '--memory=512m', '--memory-swap=512m', '--pids-limit=128', '--cpus=1',
                '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=128m', '--workdir=/workspace',
                '--mount', f'type=bind,src={source},dst=/workspace,readonly',
                '--env=HOME=/tmp', '--env=PYTHONDONTWRITEBYTECODE=1', '--entrypoint=/usr/bin/timeout',
                plan['image'], '-k', '1', str(math.ceil(remaining)), 'python', '-ISB', '-c', _BOOT]
        try:
            proc = sp.run(args, env=_ENV, input=json.dumps(job).encode(), timeout=remaining,
                          stdout=output, stderr=sp.DEVNULL, preexec_fn=_limit)
        except BaseException:
            if cid.exists():
                ident = core.bounded_read(cid, 128).decode().strip()
                if re.fullmatch('[a-f0-9]{64}', ident):
                    sp.run(['docker', 'stop', '-t', '1', ident], env=_ENV, timeout=8,
                           stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            raise
        require(time.monotonic() <= deadline and output.tell() <= MAX_BYTES)
        output.seek(0)
        data = output.read()
        if not editing:
            # Exit 1 is an assertion failure only with an operator-pinned negative witness.
            if proc.returncode == 1 and 'failure' in check and data == check['failure'].encode():
                return False
            require(proc.returncode == 0)
            return data == check['stdout'].encode()
        require(proc.returncode == 0)
        result: dict = json.loads(data)
        require(type(result) is dict and len(result) <= 256)
        return {key: (text.encode(), mode) for key, (text, mode) in result.items()}