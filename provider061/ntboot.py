"""Windows stand-ins loaded before POSIX imports. Linux callers see the original primitives."""
import os
from pathlib import Path
import signal
import subprocess
import sys


def boot():
    if sys.platform != 'win32':
        return
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from windows.posix_compat import install
    install()
    if not hasattr(signal, 'SIGHUP'):
        # Console Ctrl+Break. Windows has no POSIX hangup signal.
        signal.SIGHUP = signal.SIGBREAK


def private_dir(path):
    path = Path(path)
    if os.name != 'nt':
        path.mkdir(mode=0o700, exist_ok=True)
        return path
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from windows.win_os import ensure_private_dir
    return ensure_private_dir(path)


def user_home():
    if os.name != 'nt':
        return Path.home()
    value = os.environ.get('USERPROFILE') or os.environ.get('HOME')
    if not value:
        raise RuntimeError('Could not determine home directory.')
    return Path(value)


def stop_tree(pid):
    """Stop one process tree this provider started. Not a name or substring search."""
    import ctypes
    directory = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory))
    if not 0 < size < len(directory) or int(pid) <= 0:
        raise OSError('Invalid system directory or PID')
    completed = subprocess.run(
        [str(Path(directory.value) / 'taskkill.exe'), '/F', '/T', '/PID', str(int(pid))],
        capture_output=True,
    )
    if completed.returncode != 0:
        raise ProcessLookupError(completed.returncode, 'taskkill')


def launch_browser():
    """Playwright kwargs. Linux keeps channel=chrome. Windows uses the dedicated test Chrome when set."""
    if sys.platform != 'win32':
        return {'channel': 'chrome'}
    exe = os.environ.get('DOT_WIN_CHROME')
    if exe and os.path.isfile(exe):
        return {'executable_path': exe}
    return {'channel': 'chrome'}
