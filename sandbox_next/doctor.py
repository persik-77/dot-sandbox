"""Owner diagnostics. A pass is not a grant: each Trusted task repeats the runtime probe itself."""
import os
from pathlib import Path
import subprocess
import tempfile
import time

from .audit import ActivityLog
from .registry import Registry, _directory


def journal(directory):
    with _directory(directory, state=True) as parent:
        with tempfile.TemporaryDirectory(dir='/proc/self/fd/%s' % parent) as name:
            fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
            try:
                log = ActivityLog(fd)
                now = int(time.time())
                usage = dict(wall_ms=0, cpu_ms=0, peak_rss_bytes=0, read_bytes=0, written_bytes=0)
                log.record(now=now, task_ref=1, operation='check', outcome='complete', usage=usage)
                return len(log.events(now=now)) == 1
            finally:
                os.close(fd)


def namespaces():
    # No project input or worker code. Do not mount anything or change the caller.
    ids = [str(os.stat('/proc/self/ns/'+name).st_ino) for name in ('mnt','net')]
    result = subprocess.run(['/usr/bin/unshare','--user','--map-root-user','--mount','--net',
                             '/usr/bin/python3','-IBS','-c',
                             'import os,sys,socket; sys.exit(not (all(str(os.stat("/proc/self/ns/"+n).st_ino)!=v '
                             'for n,v in zip(("mnt","net"),sys.argv[1:])) and '
                             'all(n=="lo" for _,n in socket.if_nameindex())))', *ids],
                            timeout=4, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, cwd='/', env={})
    return result.returncode == 0


def trusted_runtime(image):
    """Start real probe containers with the Trusted settings, then prove that a stop removes one."""
    from autopilot import job_container
    from autopilot.contracts import new_id
    tid, deadline = new_id(), time.monotonic() + 60
    job_container.inspect_image(image, deadline)
    job_container.inspect_host(deadline)
    job_container.probe(image, deadline, lambda: None, tid)
    until = time.monotonic() + 2

    def stop():
        if time.monotonic() > until:
            raise InterruptedError
    try:
        job_container.run(dict(prepare=[], build=[], image=image), (('probe.txt', b'probe\n', False),), deadline,
                          check=dict(argv=['python', '-ISB', '-c', 'import time; time.sleep(30)'], stdout='x'),
                          guard=stop, tid=tid)
    except InterruptedError:
        return True
    return False


def report(directory, owner, ports, image=None):
    checks = {}
    def probe(name, test, passed, missing, action):
        try:
            ok = test() is True
        except Exception:
            ok = False
        checks[name] = dict(ok=ok, status='pass' if ok else 'fail', reason=passed if ok else missing,
                            action='No change needed for this probe.' if ok else action)

    def registry():
        book = Registry(directory, owner, **ports)
        for alias in book.list_projects():
            book.manifest(alias)
        return True

    probe('registry', registry, 'Registry and selected revisions readable.',
          'State or revision not verified.', 'Check mode 0700, ownership and enrolled files.')
    probe('journal_probe', lambda: journal(directory), 'Disposable event written and read back.',
          'Journal round trip unavailable.', 'Check state permissions, free space and procfs.')
    probe('namespace_probe', namespaces, 'Probe received distinct mount and loopback-only network namespaces.',
          'Namespace probe unavailable.', 'Check host namespace support; do not weaken host policy.')
    probe('controllers', lambda: {'cpu','memory','pids'} <= set(
        Path('/sys/fs/cgroup/cgroup.controllers').read_text().split()),
        'cgroup v2 controllers visible, not evidence of enforcement.',
        'Required controllers not visible.', 'Use a supported cgroup v2 host.')
    if image is None:
        checks['runtime'] = dict(ok=False, status='unknown', reason='The Trusted container was not checked.',
                                 action='Run doctor with the local image ID that the task will use.')
    else:
        probe('runtime', lambda: trusted_runtime(image),
              'A container had no network, no privileges, a read-only root and enforced limits. A stop removed it.',
              'The container did not prove its isolation, limits or stop control. Trusted tasks will refuse to run.',
              'Check the local image ID, Docker access, seccomp and cgroup v2 memory, swap, CPU and process limits.')
    # Trusted uses Docker namespaces, so the unprivileged unshare probe is advisory.
    needed = ('registry', 'journal_probe', 'controllers', 'runtime')
    return dict(execution_authorized=False, trusted_ready=all(checks[name]['ok'] for name in needed), checks=checks)
