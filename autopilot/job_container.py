"""One disposable container per executor or protected command. No writable binds."""
import json
import math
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
if job.get('merge'):
    os.dup2(1,2)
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
_LABEL = 'dot.trusted.job'
LIMITS = dict(memory_bytes=512 * 1024 * 1024, cpus=1, processes=128, tmp_bytes=128 * 1024 * 1024,
              output_bytes=MAX_BYTES, network='none')

# Runs inside the container before any project code. It checks effective kernel state, not Docker flags.
_PROBE = '''
import os, sys
from pathlib import Path as P
status=dict(line.split(':\\t',1) for line in P('/proc/self/status').read_text().splitlines() if ':\\t' in line)
cgroup=P('/sys/fs/cgroup')
quota,period=(cgroup/'cpu.max').read_text().split()
ok=(os.getuid()==os.getgid()==65532 and os.listdir('/sys/class/net')==['lo'] and int(status['CapEff'],16)==0
    and int(status['CapBnd'],16)==0 and status['NoNewPrivs']=='1' and status['Seccomp']=='2'
    and (cgroup/'memory.max').read_text()=='536870912\\n' and (cgroup/'memory.swap.max').read_text()=='0\\n'
    and (cgroup/'pids.max').read_text()=='128\\n' and int(quota)==int(period)
    and not any(P(p).exists() for p in ('/var/run/docker.sock','/run/docker.sock')))
for path in ('/workspace/x','/x','/usr/x'):
    try: P(path).write_text('x'); ok=False
    except OSError: pass
print('isolated' if ok else 'not isolated')
'''
UNITTEST = re.compile(r'^Ran (\d+) tests? in .*?\n\n(OK|FAILED|NO TESTS RAN)(?: \((.*)\))?\s*\Z', re.M | re.S)


def _unittest(text):
    found = UNITTEST.search(text)
    if not found:
        return None
    counts = dict(re.findall(r'(\w+)=(\d+)', found[3] or ''))
    return int(found[1]), int(counts.get('skipped', 0)), found[2] == 'OK'


def _pytest(text):
    lines = text.strip().splitlines()
    counts = {}
    for number, word in re.findall(r'(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)', lines[-1] if lines else ''):
        counts[word] = int(number)
    if not counts:
        return None
    skipped = counts.get('skipped', 0) + counts.get('xfailed', 0)
    return sum(counts.values()), skipped, not {'failed', 'error', 'errors'} & counts.keys()


def _node(text):
    counts = {k: int(v) for k, v in re.findall(r'^# (tests|fail|cancelled|skipped|todo) (\d+)$', text, re.M)}
    if not {'tests', 'fail', 'cancelled', 'skipped', 'todo'} <= counts.keys():
        return None
    return counts['tests'], counts['skipped'] + counts['todo'], not counts['fail'] + counts['cancelled']


# Each profile needs its runner in the image. Add a language only with a real test of it.
PROFILES = {
    'python-unittest': (['python', '-B', '-m', 'unittest', 'discover', '-s', 'tests'], _unittest),
    'python-pytest': (['python', '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'tests'], _pytest),
    'node-test': (['node', '--test', '--test-reporter=tap'], _node),
}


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


def inspect_host(deadline=None):
    """Docker drops unsupported limits with a warning, so check support before trusting them."""
    info = json.loads(sp.check_output(['docker', 'info', '--format', '{{json .}}'], env=_ENV,
                                      stderr=sp.DEVNULL, timeout=time_left(deadline)))
    require(all(info.get(key) is True for key in ('MemoryLimit', 'SwapLimit', 'PidsLimit', 'CpuCfsQuota')))
    require(any(option.startswith('name=seccomp') for option in info['SecurityOptions']))


def _attest(cid, plan, source):
    item, = json.loads(sp.check_output(['docker', 'inspect', '--type=container', cid], env=_ENV,
                                       stderr=sp.DEVNULL, timeout=5))
    host = item['HostConfig']
    mount, = item['Mounts']
    require(item['Id'] == cid and item['Image'] == plan['image'] and item['State']['Status'] == 'created'
            and item['Config']['User'] == '65532:65532' and not host['Privileged']
            and host['ReadonlyRootfs'] and host['NetworkMode'] == 'none' and host['IpcMode'] == 'private'
            and host['PidMode'] != 'host' and host['CapDrop'] == ['ALL'] and not host['CapAdd']
            and host['SecurityOpt'] == ['no-new-privileges'] and host['PidsLimit'] == LIMITS['processes']
            and host['Memory'] == host['MemorySwap'] == LIMITS['memory_bytes']
            and host['NanoCpus'] == LIMITS['cpus'] * 10**9 and host['LogConfig']['Type'] == 'none'
            and not host.get('Binds') and not host.get('Devices') and list(host['Tmpfs']) == ['/tmp']
            and 'size=128m' in host['Tmpfs']['/tmp'].split(',')
            and mount['Type'] == 'bind' and not mount['RW']
            and (mount['Source'], mount['Destination']) == (str(source), '/workspace'))


def _remove(cid):
    require(re.fullmatch('[a-f0-9]{64}', cid))
    sp.run(['docker', 'rm', '-f', '-v', cid], env=_ENV, timeout=10, stdin=sp.DEVNULL,
           stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    left = sp.check_output(['docker', 'ps', '-aq', '--no-trunc', '--filter', 'id='+cid], env=_ENV,
                           stderr=sp.DEVNULL, timeout=5)
    require(not left.strip())


def sweep(tid):
    """Remove containers left by a runner that died during a Trusted task."""
    require(re.fullmatch('[a-f0-9]{32}', tid))
    for cid in sp.check_output(['docker', 'ps', '-aq', '--no-trunc', '--filter', 'label='+_LABEL+'='+tid],
                               env=_ENV, stderr=sp.DEVNULL, timeout=5).decode().split():
        _remove(cid)


def reachable():
    """Ask the daemon, not only the client. A missing client or refused socket is not reachable."""
    try:
        return sp.run(['docker', 'version', '--format', '{{.Server.Version}}'], env=_ENV, timeout=5,
                      stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL).returncode == 0
    except (OSError, sp.SubprocessError):
        return False


def probe(image, deadline, guard, tid):
    """Refuse unless a real container shows the isolation and limits that Trusted relies on."""
    require(run(dict(image=image, prepare=[], build=[]), (('probe.txt', b'probe\n', False),), deadline,
                check=dict(argv=['python', '-ISB', '-c', _PROBE], stdout='isolated\n'), guard=guard, tid=tid))


def _guarded(args, plan, source, data, output, deadline, guard, tid, detail):
    """Verify the created container before it starts, then stop it when the guard refuses."""
    guard()
    cid = sp.check_output(['docker', 'create', '--label', _LABEL+'='+tid, *args], env=_ENV,
                          stdin=sp.DEVNULL, stderr=sp.DEVNULL, timeout=10).decode().strip()
    try:
        _attest(cid, plan, source)
        with tempfile.TemporaryFile() as stdin:
            stdin.write(data)
            stdin.seek(0)
            guard()
            with sp.Popen(['docker', 'start', '-ai', cid], env=_ENV, stdin=stdin, stdout=output,
                          stderr=sp.DEVNULL, preexec_fn=_limit) as proc:
                try:
                    while True:
                        guard()
                        left = deadline - time.monotonic()
                        require(left > 0)
                        try:
                            return proc.wait(timeout=min(.5, left))
                        except sp.TimeoutExpired:
                            pass
                finally:
                    if proc.poll() is None:
                        proc.kill()
    finally:
        state = sp.run(['docker', 'inspect', '--type=container', '--format', '{{.State.OOMKilled}}', cid], env=_ENV,
                       capture_output=True, timeout=5)
        detail['oom'] = state.stdout.strip() == b'true'
        _remove(cid)


def run(plan, tree, deadline, *, request=None, check=None, guard=None, tid=None, detail=None):
    """Return edited files or a check result. detail receives raw output and test counts."""
    editing = request is not None
    detail = {} if detail is None else detail
    if check is None:
        require(editing)
        check = {}
    profile = check.get('profile')
    command, parse = PROFILES[profile] if profile else (check.get('argv'), None)
    job = dict(edit=editing, steps=plan['prepare'] + ([] if editing else plan['build']),
               argv=plan['executor'] if editing else command, request=request, merge=bool(profile))
    with tempfile.TemporaryDirectory(prefix='dot061-') as name, tempfile.TemporaryFile() as output:
        root = Path(name)
        source, cid = root/'files', root/'cid'
        require(not any(c in str(source) for c in ',"\r\n'))
        materialize(source, tree)
        remaining = deadline - time.monotonic()
        require(remaining > 0)
        args = ['--pull=never', '-i', '--network=none', '--ipc=private', '--read-only', '--cap-drop=ALL',
                '--security-opt=no-new-privileges', '--user=65532:65532', '--log-driver=none',
                '--memory=512m', '--memory-swap=512m', '--pids-limit=128', '--cpus=1',
                '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=128m', '--workdir=/workspace',
                '--mount', f'type=bind,src={source},dst=/workspace,readonly',
                '--env=HOME=/tmp', '--env=PYTHONDONTWRITEBYTECODE=1', '--entrypoint=/usr/bin/timeout',
                plan['image'], '-k', '1', str(math.ceil(remaining)), 'python', '-ISB', '-c', _BOOT]
        data = json.dumps(job).encode()
        try:
            if guard is None:
                status = sp.run(['docker', 'run', '--rm', '--cidfile', str(cid), *args], env=_ENV, input=data,
                                timeout=remaining, stdout=output, stderr=sp.DEVNULL, preexec_fn=_limit).returncode
            else:
                status = _guarded(args, plan, source, data, output, deadline, guard, tid, detail)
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
        if parse:
            # Exit 120 is a failed prepare or build step. Test runners use 0 to 5.
            require(status in (0, 1, 2, 3, 4, 5, 120))
            counts = parse(data.decode(errors='replace')) if status != 120 else None
            total, skipped, passed = counts or (0, 0, False)
            detail.update(output=data or b'The prepare or build step failed.', run=total, skipped=skipped)
            if status == 0 and total <= skipped:
                detail['output'] += b'\nNo test ran. This does not count as a pass.'
            return status == 0 and passed and total > skipped
        if not editing:
            detail['output'] = data
            # Exit 1 is an assertion failure only with an operator-pinned negative witness.
            if status == 1 and 'failure' in check and data == check['failure'].encode():
                return False
            require(status == 0)
            return data == check['stdout'].encode()
        require(status == 0)
        result: dict = json.loads(data)
        require(type(result) is dict and len(result) <= 256)
        return {key: (text.encode(), mode) for key, (text, mode) in result.items()}