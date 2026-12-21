"""Local Docker socket discovery. Does not install or start Docker."""
import os
from pathlib import Path
import stat


def candidates(home=None):
    home = Path(home) if home is not None else Path.home()
    return [
        ('default', Path('/var/run/docker.sock')),
        ('desktop-linux-user', home / '.docker/run/docker.sock'),
        ('desktop-legacy', home / '.docker/desktop/docker.sock'),
    ]


def inspect(home=None):
    rows = []
    for name, path in candidates(home):
        row = {'name': name, 'path': str(path), 'present': False, 'unix': False, 'owner': None}
        try:
            info = path.lstat()
        except FileNotFoundError:
            rows.append(row)
            continue
        row['present'] = True
        row['unix'] = stat.S_ISSOCK(info.st_mode)
        row['owner'] = info.st_uid
        rows.append(row)
    return rows


def selected(home=None):
    """Prefer an existing local unix socket. Remote DOCKER_HOST is rejected."""
    host = os.environ.get('DOCKER_HOST', '')
    if host and not host.startswith('unix://'):
        raise ValueError('Remote Docker endpoints are not supported')
    if host.startswith('unix://'):
        path = Path(host[len('unix://'):])
        if not path.is_absolute() or path.is_symlink():
            raise ValueError('Docker socket must be an absolute local unix socket')
        return path
    for row in inspect(home):
        if row['present'] and row['unix'] and row['owner'] in (0, os.getuid()):
            return Path(row['path'])
    return None
