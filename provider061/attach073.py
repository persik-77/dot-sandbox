"""Explicit Linux attach to one user-owned, dedicated Chrome. No discovery scan."""
import sys
if sys.platform == 'win32':
    from pathlib import Path as _BootPath
    sys.path.insert(0,str(_BootPath(__file__).resolve().parent))
    from ntboot import boot as _ntboot
    _ntboot()
import asyncio
import fcntl
import os
import sys
from pathlib import Path
import re
import stat


def require(ok):
    if not ok:
        raise ValueError('Need a private, dedicated Chrome with a local ephemeral debugging listener')


class Lease:
    def __new__(cls, path):
        if sys.platform == 'win32':
            from windows.attach import Lease as WindowsLease
            return WindowsLease(path)
        return super().__new__(cls)

    def __init__(self, path):
        path = Path(path)
        if sys.platform == 'darwin':
            from darwin074.paths import canonical
            path = canonical(path, must_exist=True)
            require(not path.is_symlink())
            self.profile, self.identity = path, None
        else:
            require(path.is_absolute() and path.resolve(strict=True) == path)
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            info = os.fstat(fd)
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.port,self.route=self._port(fd)
            self.profile=path
            self.binary=None
            self.fd, self.owner = fd, None
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _port(fd):
        with os.fdopen(os.open('DevToolsActivePort', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=fd), 'rb') as f:
            info = os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
            match = re.fullmatch(rb'([1-9][0-9]{0,4})\n(/devtools/browser/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\n?', f.read(256))
            if not match or int(match[1]) > 65535:
                raise ValueError('Invalid Chrome endpoint')
            return int(match[1]), match[2].decode('ascii')

    def _binary(self):
        # Only the original dedicated executable and directory may reclaim the lease.
        info=os.fstat(self.fd)
        require(os.path.samestat(info,self.profile.lstat()) and not info.st_mode & 0o077
                and info.st_uid==os.getuid() and self.profile.resolve(strict=True)==self.profile)
        for p in Path('/proc').glob('[0-9]*'):
            try:
                if p.stat().st_uid!=os.getuid():continue
                args=(p/'cmdline').read_bytes().split(b'\0')
                if b'--user-data-dir='+os.fsencode(self.profile) not in args:continue
                if any(os.readlink(f)==f'socket:[{self.owner}]' for f in (p/'fd').iterdir()):
                    flags=[arg for arg in args if arg.startswith(b'--profile-directory')]
                    require(flags in ([],[b'--profile-directory=Default']))
                    # Only single-profile roots are eligible: never infer a user from a URL.
                    profiles=[item for item in self.profile.iterdir() if item.name=='Default' or item.name.startswith('Profile ') or (item/'Preferences').is_file()]
                    require(profiles==[self.profile/'Default'] and not profiles[0].is_symlink())
                    profile=profiles[0].stat()
                    require(profile.st_uid==os.getuid())
                    exe=(p/'exe').stat()
                    return exe.st_dev,exe.st_ino,profile.st_dev,profile.st_ino
            except OSError:continue
        raise ValueError('Chrome listener is not owned by the selected profile')

    def refresh(self):
        port,route=self._port(self.fd)
        if (port,route)==(self.port,self.route):return
        old=self.port,self.route,self.owner
        self.port,self.route,self.owner=port,route,None
        try:
            self.endpoint()
            require(self._binary()==self.binary)
        except Exception:
            self.port,self.route,self.owner=old
            raise

    def endpoint(self):
        if sys.platform == 'darwin':
            from darwin074 import proc
            from darwin074.chrome import executable
            item = proc.unique_loopback(self.port)
            require(item is not None)
            path = proc.pid_path(item['pid'])
            installed = executable()
            if path != installed:
                import hashlib
                require(path is not None and path.name == 'Google Chrome' and
                        'com.google.Chrome.code_sign_clone' in path.parts and path.stat().st_uid == os.getuid())
                def digest(binary):
                    with binary.open('rb') as stream:
                        return hashlib.file_digest(stream, 'sha256').digest()
                require(digest(path) == digest(installed))
            require(proc.holds_under(item['pid'], self.profile))
            # Profile files live under the profile directory; the browser holds them open.
            require(proc.identity(item['pid']) == item['start'])
            identity = (item['pid'], item['start'], item['uid'], str(self.profile), self.port)
            require(self.identity in (None, identity))
            self.identity = identity
            require(self.endpoint_route())
            return f'ws://127.0.0.1:{self.port}{self.route}'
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

    def endpoint_route(self):
        return isinstance(self.route, str) and self.route.startswith('/devtools/browser/')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


async def connect(driver, state, binding, *, recovery_perf=None):
    # No navigation, viewer or login. No fallback to a different target.
    lease=driver.lease
    renew=sys.platform=='linux' and os.getenv('DOT_REATTACH_PROFILE')=='1'
    if renew and lease.binary is not None:
        require(binding.saved(state)[0]==driver.url and driver.url)
        lease.refresh()
    endpoint = lease.endpoint()
    if renew:
        identity=lease._binary()
        require(lease.binary in (None,identity))
        lease.binary=identity
    try:
        peer = await driver.driver.chromium.connect_over_cdp(endpoint, timeout=4000)
    except Exception:
        raise RuntimeError('Cannot attach to the selected Chrome') from None
    try:
        await _bind(driver,state,binding,recovery_perf,peer,endpoint,renew)
    except BaseException:
        # Playwright CDP peer.close disconnects this client, not the external Chrome.
        await peer.close()
        raise


async def _bind(driver,state,binding,recovery_perf,peer,endpoint,renew):
    lease=driver.lease
    require(lease.endpoint() == endpoint and len(peer.contexts) == 1)
    if renew:require(lease._binary()==lease.binary)
    require(binding.unique(peer.contexts[0]) is not None)
    # Keep a recovering page private until every binding check succeeds.
    import copy
    probe=driver
    if recovery_perf is not None:
        probe=copy.copy(driver)
        probe._performance070=recovery_perf.Stats()
    probe.context=peer.contexts[0]
    probe.bound_page=None
    probe.peer=peer
    await binding.discover(probe,state,timeout=5)
    require(peer.is_connected() and lease.endpoint()==endpoint)
    if renew:require(lease._binary()==lease.binary)
    if recovery_perf is not None:
        stats=recovery_perf.stats(driver)
        require(not (driver.closing or stats.busy or stats.pending or stats.mismatch
                     or os.path.lexists(state/'verify-delivery')))
        require(probe.url==driver.url and probe.available())
        for field in ('peer','context','page','bound_page','binding_root','boundary'):
            if hasattr(probe,field):setattr(driver,field,getattr(probe,field))
        for field in ('ready','authorized','browser','error'):
            setattr(stats,field,getattr(recovery_perf.stats(probe),field))
    peer.once('disconnected', driver.lost_peer)


async def recover(driver, state, binding, perf):
    # Reconnect only to the same running Chrome and pinned chat, never retry a turn.
    for delay in ((1,3,6,10,15) if os.getenv('DOT_REATTACH_PROFILE')=='1' else (1,3,10)):
        await asyncio.sleep(delay)
        stats = perf.stats(driver)
        if stats.busy or stats.pending or stats.mismatch or (state/'verify-delivery').exists():
            return
        if driver.peer.is_connected():
            return
        try:
            await connect(driver, state, binding, recovery_perf=perf)
            return
        except Exception:
            if driver.peer.is_connected():
                return