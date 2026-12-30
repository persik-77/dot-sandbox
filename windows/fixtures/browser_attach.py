"""Explicit Linux attach to one user-owned, dedicated Chrome. No discovery scan."""
import asyncio
import fcntl
import os
from pathlib import Path
import re
import stat


def require(ok):
    if not ok:
        raise ValueError('Need a private, dedicated Chrome with a local ephemeral debugging listener')


class Lease:
    def __init__(self, path):
        path = Path(path)
        require(path.is_absolute() and path.resolve(strict=True) == path)
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            info = os.fstat(fd)
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with os.fdopen(os.open('DevToolsActivePort', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                   dir_fd=fd), 'rb') as f:
                info = os.fstat(f.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
                match = re.fullmatch(rb'([1-9][0-9]{0,4})\n(/devtools/browser/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\n?', f.read(256))
                if not match or int(match[1]) > 65535:
                    raise ValueError('Invalid Chrome endpoint')
                self.port, self.route = int(match[1]), match[2].decode('ascii')
            self.fd, self.owner = fd, None
        except BaseException:
            os.close(fd)
            raise

    def endpoint(self):
        listeners = []
        for name in ('tcp', 'tcp6'):
            table = Path('/proc/net') / name
            if not table.exists():
                continue
            for row in table.read_text().splitlines()[1:]:
                fields = row.split()
                if fields[3] == '0A' and fields[1].endswith(f':{self.port:04X}'):
                    require(fields[1].startswith('0100007F:') and int(fields[7]) == os.getuid())
                    listeners.append(fields[9])
        require(len(listeners) == 1 and self.owner in (None, listeners[0]))
        self.owner = listeners[0]
        return f'ws://127.0.0.1:{self.port}{self.route}'

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


async def connect(driver, state, binding):
    # No navigation, viewer or login. No fallback to a different target.
    endpoint = driver.lease.endpoint()
    try:
        peer = await driver.driver.chromium.connect_over_cdp(endpoint, timeout=4000)
    except Exception:
        raise RuntimeError('Cannot attach to the selected Chrome') from None
    driver.peer = peer
    require(driver.lease.endpoint() == endpoint and len(peer.contexts) == 1)
    driver.context = peer.contexts[0]
    require(binding.unique(driver.context) is not None)
    driver.bound_page = None
    await binding.discover(driver, state, timeout=5)
    peer.once('disconnected', driver.lost_peer)


async def recover(driver, state, binding, perf):
    # Reconnect only to the same running Chrome and pinned chat, never retry a turn.
    for delay in (1, 3, 10):
        await asyncio.sleep(delay)
        stats = perf.stats(driver)
        if stats.busy or stats.pending or stats.mismatch or (state/'verify-delivery').exists():
            return
        if driver.peer.is_connected():
            return
        try:
            await connect(driver, state, binding)
            return
        except Exception:
            if driver.peer.is_connected():
                return
