"""Opt-in systemd user boot. No interactive setup or model call in ExecStart."""
import hashlib
import os
from pathlib import Path
import re
import subprocess as sp

from setup071_common import Problem, atomic, consent, private_bytes
from provider061 import binding071, setup071_runtime as runtime


def paths(home):
    from ntboot import user_home
    tag = hashlib.sha256(os.fsencode(home)).hexdigest()[:20]
    path = user_home()/'.config/systemd/user'/f'dot-provider-{tag}.service'
    return path, path.parent/'default.target.wants'/path.name


def unit(home, port, python):
    patterns = [r'/[A-Za-z0-9._/+\-]+']
    if os.name == 'nt':
        patterns.append(r'[A-Za-z]:[\\/][A-Za-z0-9._\\/+-]+')
    if (not all(any(re.fullmatch(p, str(x)) for p in patterns) for x in (home, python, runtime.ENTRY))
            or type(port) is not int or not 1 <= port <= 65535):
        raise Problem('VPS autostart requires absolute paths without spaces or shell punctuation.')
    return f'''[Unit]
Description=Dot Provider (restore private Chrome session)
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
UMask=0077
Environment=DOT_HOME={home}
Environment=DOT_PORT={port}
Environment=DOT071_PRIVATE_VIEW=boot
ExecStart={python} -IB {runtime.ENTRY} --watch
StandardInput=null
StandardOutput=null
StandardError=null
KillMode=mixed
TimeoutStopSec=30
Restart=on-abnormal
RestartSec=10

[Install]
WantedBy=default.target
'''.encode('ascii')


def run(*args):
    try:
        result = sp.run(args, stdin=sp.DEVNULL, capture_output=True, timeout=40, check=True)
        return result.stdout.decode('utf8').strip()
    except (OSError, sp.SubprocessError, UnicodeError):
        raise Problem('User service unavailable. Check systemd --user and loginctl linger permissions.') from None


def system(*args):
    return run('/usr/bin/systemctl', '--user', *args)


def linger():
    return run('/usr/bin/loginctl', 'show-user', str(os.getuid()), '-p', 'Linger', '--value')


def verify(path):
    if (system('show', path.name, '-p', 'FragmentPath', '--value') != str(path)
            or system('show', path.name, '-p', 'DropInPaths', '--value')):
        raise Problem('Conflicting systemd unit or overrides. Inspect this user service manually.')


def stop(home, port, python):
    # Catch a unit still starting Xvfb (before instance.json) or queued for
    # restart. A manually started supervisor is stopped by runtime.stop.
    if configure(home, port, python):
        path, _ = paths(home)
        verify(path)
        system('stop', path.name)


def configure(home, port, python, enable=None):
    path, link = paths(home)
    existing, linked = os.path.lexists(path), os.path.lexists(link)
    if not enable and not existing and not linked:
        return False
    data = unit(home, port, python)
    if (not path.is_absolute() or path.parent.resolve() != path.parent or link.parent.resolve() != link.parent
            or (existing and (path.is_symlink() or private_bytes(path) != data))
            or (linked and (not existing or not link.is_symlink() or link.resolve() != path))):
        raise Problem('VPS autostart entry conflicts with this installation. Inspect it manually.')
    if enable is None:
        return linked
    if not enable:
        verify(path)
        system('stop', path.name)
        if linked:
            link.unlink()
        path.unlink()
        system('daemon-reload')
        return False

    if not binding071.saved(home)[0]:
        raise Problem('Pair a dedicated Dot with provider up before enabling VPS autostart.')
    from ntboot import user_home
    if os.environ.get('XDG_CONFIG_HOME') not in (None, '', str(user_home()/'.config')):
        raise Problem('VPS boot requires the default systemd user configuration directory.')
    if runtime.desktop(home, port):
        raise Problem('Desktop autostart already configured. Run provider autostart off first.')
    consent(f'Enable {path} at VPS boot, with private Xvfb, no viewer and no test request?')
    before = linger()
    if before not in ('yes','no'):
        raise Problem('Cannot verify user linger.')
    if before == 'no':
        consent('Enable loginctl linger for this user? This also allows other user services to run after logout. '
                'Disabling Dot will leave this shared setting unchanged.')
    link.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    for directory in (path.parent, link.parent):
        if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o022:
            raise Problem('Unsafe user service directory.')
    if not existing:
        atomic(path, data)
    created = False
    try:
        system('daemon-reload')
        verify(path)
        if not linked:
            link.symlink_to(path)
            created = True
            system('daemon-reload')
        if system('is-enabled', path.name) != 'enabled' or not configure(home, port, python):
            raise Problem('The VPS boot registration could not be verified.')
        if before == 'no':
            run('/usr/bin/loginctl','enable-linger',str(os.getuid()))
            if linger() != 'yes':
                raise Problem('User linger was not enabled.')
    except BaseException:
        if created and link.is_symlink() and link.resolve() == path:
            link.unlink()
        if not existing and private_bytes(path) == data:
            path.unlink()
        system('daemon-reload')
        raise
    return True
