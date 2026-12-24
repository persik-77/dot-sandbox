"""Create and provision the VM after the owner has seen and accepted the plan."""
import subprocess as sp

from . import VMError
from .guest import STATE

USER = 'dot'
PYTHON = '/opt/dot-sandbox-vm/bin/python'
BASE_IMAGE = ('docker.io/library/python:3.12-slim-bookworm@sha256:'
              '44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64')
# Host drives are not mounted and Windows programs do not start. This is not a barrier against root in the VM:
# WSL2 always lets root mount Windows drives.
WSL_CONF = f'''[boot]
systemd=true
[automount]
enabled=false
mountFsTab=false
[interop]
enabled=false
appendWindowsPath=false
[user]
default={USER}
'''
PACKAGES = ['docker.io', 'docker-buildx', 'git', 'python3', 'python3-venv', 'ffmpeg', 'libseccomp2',
            'util-linux', 'tesseract-ocr', 'tesseract-ocr-eng', 'tesseract-ocr-rus']
PLAN = '''This will:
  1. Create a dedicated Linux VM named {name} (Ubuntu 24.04, several GB of disk).
  2. Share none of your folders with the VM.{warning}
  3. Install in the VM only: {packages}.
  4. Build the dot-sandbox:local image in the VM. This needs network access.
Your other Linux VMs and distributions are not changed.
'''


def show(command):
    print('+', sp.list2cmdline(command), flush=True)
    if sp.call(command):
        raise VMError('setup', 'Setup stopped: the command above failed. On Windows, WSL may need '
                               'virtualization, an administrator or a restart. Then run setup again.')


def provision(guest, *, wsl):
    env = {'DEBIAN_FRONTEND': 'noninteractive'}

    def step(command, data=b''):
        guest.run(command, data=data, root=True, env=env, timeout=1800)
    if wsl:
        step(['sh', '-c', f'id {USER} >/dev/null 2>&1 || useradd --create-home --shell /bin/bash {USER}'])
        step(['tee', '/etc/wsl.conf'], WSL_CONF.encode())
        for command in guest.backend.restart():
            show(command)
    print('Installing packages in the VM...', flush=True)
    step(['apt-get', 'update', '-q'])
    step(['apt-get', 'install', '-y', '-q', '--no-install-recommends', *PACKAGES])
    user = guest.run(['id', '-un']).stdout.decode().strip()
    step(['usermod', '-aG', 'docker', user])
    step(['systemctl', 'enable', '--now', 'docker'])
    source = guest.install()
    step(['python3', '-m', 'venv', '/opt/dot-sandbox-vm'])
    step(['sh', '-c', f'grep -iE "^(pillow|pypdfium2)==" {source}/provider061/requirements.txt '
                      f'| {PYTHON} -m pip install -q --only-binary=:all: -r /dev/stdin'])
    print('Building the sandbox image in the VM...', flush=True)
    step(['docker', 'build', '-q', '--build-arg', 'DOT_BASE_IMAGE=' + BASE_IMAGE, '-t', 'dot-sandbox:local', source])
    for command in guest.backend.restart():  # The new docker group applies to new sessions only.
        show(command)


def run(guest, *, yes, wsl):
    from .wsl import NAME
    warning = (' WSL2 still lets an administrator inside the VM\n     open your Windows drives, so do not run untrusted '
               'programs in the VM yourself.') if wsl else ''
    print(PLAN.format(warning=warning, name=NAME if wsl else guest.backend.name, packages=', '.join(PACKAGES)))
    if not yes:
        print('Nothing was changed. Run again with --yes to continue.')
        return 2
    if guest.backend.version() is None:
        try:
            for command in guest.backend.create():
                show(command)
        except VMError:
            hint = getattr(guest.backend, 'create_failed', None)
            if hint and guest.backend.version() is not None:
                raise VMError('setup', hint) from None
            raise
    guest.backend.check()
    provision(guest, wsl=wsl)
    facts = guest.probe()
    if not facts['ready']:
        raise VMError('not_ready', 'Setup finished, but the VM is not ready: ' + '; '.join(facts['problems']))
    print('The VM is ready. Files are kept in', STATE, 'inside it.')
    return 0
