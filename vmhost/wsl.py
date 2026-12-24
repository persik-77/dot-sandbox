"""WSL2 backend: one dedicated distribution, never the owner's everyday one."""
import os
from pathlib import Path
import subprocess as sp

from . import VMError

NAME = 'DotSandbox'
BASE = 'Ubuntu-24.04'


def decode(data):
    """wsl.exe management output is UTF-16LE unless WSL_UTF8 is honoured."""
    return data.decode('utf-16-le' if b'\0' in data else 'utf-8', 'replace').lstrip('\ufeff')


class Backend:
    help = 'WSL2 is not ready. Run: dot-sandbox vm setup'

    def __init__(self):
        # An absolute path: a wsl.exe in the current folder must never win.
        self.exe = str(Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32' / 'wsl.exe')

    def manage(self, *args, timeout=60):
        try:
            result = sp.run([self.exe, *args], stdin=sp.DEVNULL, capture_output=True, timeout=timeout,
                            env={**os.environ, 'WSL_UTF8': '1'})
        except (OSError, sp.TimeoutExpired):
            raise VMError('missing_vm', self.help) from None
        return result.returncode, decode(result.stdout + result.stderr).strip()

    def version(self):
        """Return 1 or 2 for our distribution, or None when it is not installed."""
        code, text = self.manage('--list', '--verbose')
        for line in text.splitlines() if code == 0 else ():
            fields = line.replace('*', ' ').split()
            if len(fields) == 3 and fields[0] == NAME:
                return int(fields[2]) if fields[2].isdigit() else None
        return None

    def check(self):
        version = self.version()
        if version is None:
            raise VMError('missing_vm', self.help)
        if version != 2:
            raise VMError('wsl1', f'{NAME} uses WSL1, which cannot isolate tasks. '
                                  f'Run: wsl --set-version {NAME} 2')

    def argv(self, command, *, root=False, tty=False):
        return [self.exe, '-d', NAME, *(['-u', 'root'] if root else []), '--cd', '/', '--exec', *command]

    def create(self):
        """Commands that create the VM, shown to the owner before they run."""
        return [[self.exe, '--install', '--distribution', BASE, '--name', NAME, '--no-launch', '--version', '2']]

    def restart(self):
        return [[self.exe, '--terminate', NAME]]
