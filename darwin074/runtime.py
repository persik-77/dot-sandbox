"""Darwin replacements for Provider process, socket and autostart checks."""
import contextlib
import fcntl
import stat
import struct
import tempfile
import os
from pathlib import Path
import sys

from darwin074 import launchd, proc
from host_setup.common import Problem, atomic, consent, private_bytes


def identity(pid):
    return proc.identity(pid)


def same_python(pid):
    """Framework builds, such as Homebrew, run another file than sys.executable names."""
    return proc.pid_path(pid) in (Path(sys.executable).resolve(strict=True), proc.pid_path(os.getpid()))


def process(pid, start, script, verb):
    if not start or identity(pid) != start or not same_python(pid):
        return False
    args = proc.argv(pid)
    if not args or len(args) < 4:
        return False
    return args[1] == b'-IB' and args[2] == os.fsencode(script) and args[3] == os.fsencode(verb)


def _lock_file(path):
    path = Path(path)
    return path / 'serve.pidlock' if path.is_dir() else path.with_name(path.name + '.pidlock')


def _check_lock(fd):
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        raise ValueError('Unsafe process lock')


@contextlib.contextmanager
def ownership(path):
    # Separate POSIX record lock: Darwin F_GETLK returns its owning PID.
    # Keep the original application flock for mutual exclusion as well.
    fd = os.open(_lock_file(path), os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR | os.O_NONBLOCK, 0o600)
    try:
        _check_lock(fd)
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def holder(path):
    try:
        fd = os.open(_lock_file(path), os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
        try:
            _check_lock(fd)
            if sys.platform == 'darwin':
                # Darwin struct flock: start, length, owner, type, whence.
                layout = struct.Struct('@qqihh')
                request = layout.pack(0, 0, 0, fcntl.F_RDLCK, os.SEEK_SET)
                _, _, pid, kind, _ = layout.unpack(fcntl.fcntl(fd, fcntl.F_GETLK, request))
            elif sys.platform == 'linux' and struct.calcsize('P') == 8:
                layout = struct.Struct('@hhqqi4x')
                request = layout.pack(fcntl.F_RDLCK, os.SEEK_SET, 0, 0, 0)
                kind, _, _, _, pid = layout.unpack(fcntl.fcntl(fd, fcntl.F_GETLK, request))
            else:
                return None
            return pid if kind == fcntl.F_WRLCK and pid > 1 else None
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None


def holds(path, pid):
    return holder(path) == pid and identity(pid) is not None


def owner(home, port, peer=0):
    item = proc.unique_loopback(port)
    if item is None:
        return None
    pid = item['pid']
    start = identity(pid)
    from provider061 import setup071_runtime as runtime
    if not start or not process(pid, start, runtime.SERVE, 'serve') or not holds(home, pid):
        # The supervisor is a different process. The listener must be serve.
        return None
    if peer:
        again = proc.unique_loopback(port, peer)
        if again is None or again['pid'] != pid or again['start'] != start:
            return None
    return pid


def stop_foreground(home, port):
    """Stop only the serve process that holds this home's Darwin record lock.

    The PID comes from F_GETLK on that lock, then the start identity and the
    serve argv are checked again. A different holder is left alone. Chrome is
    not selected by name; the serve process closes only the browser it started.
    """
    import signal
    import time
    pid = holder(home)
    if pid is None:
        return False
    start = identity(pid)
    args = proc.argv(pid) if start else None
    script = Path(os.fsdecode(args[2])).name if args and len(args) >= 4 else ''
    # Foreground serve may be launched with a relative manage.py path.
    # The lock holder must still be this user's serve, with this home open.
    owned = (start and same_python(pid)
             and args and args[1] == b'-IB' and args[-1] == b'serve' and script == 'manage.py'
             and holds(home, pid) and proc.holds_path(pid, home))
    if not owned:
        raise Problem('Foreground Provider identity unconfirmed')
    listener = proc.unique_loopback(port)
    if listener is not None and listener.get('pid') != pid:
        raise Problem('Foreground Provider identity unconfirmed')
    os.kill(pid, signal.SIGTERM)
    for _ in range(80):
        if identity(pid) != start and holder(home) != pid:
            _close_owned_chrome(home)
            return True
        time.sleep(.25)
    if identity(pid) == start and holder(home) == pid:
        os.kill(pid, signal.SIGKILL)
        time.sleep(.25)
    if identity(pid) == start and holder(home) == pid:
        raise Problem('Stop timed out; inspect provider status.')
    _close_owned_chrome(home)
    return True


def _close_owned_chrome(home):
    """Close only Chrome started with this home's browser profile."""
    import signal
    import time
    profile = str(Path(home).resolve() / 'browser')
    flag = '--user-data-dir=' + profile
    found = []
    for child in proc.uid_pids():
        args = proc.argv(child) or []
        if any(os.fsdecode(arg) == flag for arg in args) and proc.pid_path(child) and proc.pid_path(child).name == 'Google Chrome':
            found.append(child)
    for child in found:
        try:
            os.kill(child, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and any(proc.identity(child) for child in found):
        time.sleep(.1)


def desktop(home, port, enable=None):
    from provider061 import setup071_runtime as runtime
    data = launchd.plist_bytes(home, port, sys.executable, runtime.ENTRY)
    agents = launchd.agents_dir()
    path = agents / (launchd.label(home) + '.plist')
    if agents.is_symlink() or path.is_symlink():
        raise Problem('Refusing symlinked LaunchAgent')
    if enable is False:
        if path.exists():
            if path.read_bytes() != data and private_bytes(path) != data:
                raise Problem('LaunchAgent differs from this installation. Inspect it manually.')
            path.unlink()
        return False
    if enable:
        consent('Install a per-user LaunchAgent plist (no model request, RunAtLoad off until you load it)?')
        with tempfile.TemporaryDirectory() as tmp:
            launchd.validate(data, tmp)
        agents.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != data:
            raise Problem('LaunchAgent entry differs from this installation. Inspect it manually.')
        atomic(path, data)
        return True
    return path.is_file()
