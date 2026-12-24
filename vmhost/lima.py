"""Lima backend: one dedicated VM with no shared host folders."""
import json
import os
import subprocess as sp

from . import VMError

NAME = 'dot-sandbox'
PATHS = ('/opt/homebrew/bin/limactl', '/usr/local/bin/limactl', '/opt/local/bin/limactl')


class Backend:
    name = NAME
    create_failed = (f'Lima could not start the new VM, so it is unusable. Its logs are in ~/.lima/{NAME}. Lima needs '
                     f'hardware virtualization: "sysctl kern.hv_support" should print 1. To try again, run: '
                     f'limactl delete -f {NAME}, then: dot-sandbox vm setup --yes')

    def __init__(self):
        # Fixed locations: a limactl from the current folder or PATH must never win.
        self.exe = next((p for p in PATHS if os.access(p, os.X_OK)), PATHS[0])
        self.help = ('Lima is not ready. Run: dot-sandbox vm setup' if os.path.exists(self.exe)
                     else 'Lima is not installed. Run: brew install lima, then: dot-sandbox vm setup')

    def info(self):
        try:
            result = sp.run([self.exe, 'list', '--json'], stdin=sp.DEVNULL, capture_output=True, timeout=60)
            rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        except (OSError, ValueError, sp.TimeoutExpired):
            raise VMError('missing_vm', self.help) from None
        return next((row for row in rows if row.get('name') == NAME), None)

    def version(self):
        return None if self.info() is None else 1

    def check(self):
        info = self.info()
        if info is None:
            raise VMError('missing_vm', self.help)
        config = info.get('config')
        if type(config) is not dict or config.get('mounts'):
            raise VMError('mounts', f'The {NAME} VM shares host folders or cannot be checked. '
                                    f'Remove its mounts with: limactl edit {NAME} --mount-none')
        if info.get('status') != 'Running':
            raise VMError('stopped', f'The VM is stopped. Run: limactl start {NAME}')

    def argv(self, command, *, root=False, tty=False):
        return [self.exe, 'shell', '--workdir', '/', NAME, *(['sudo', '-n'] if root else []), *command]

    def create(self):
        return [[self.exe, 'start', '--name', NAME, '--tty=false', '--mount-none', '--containerd', 'none',
                 'template://ubuntu-24.04']]

    def restart(self):
        return [[self.exe, 'stop', NAME], [self.exe, 'start', '--tty=false', NAME]]
