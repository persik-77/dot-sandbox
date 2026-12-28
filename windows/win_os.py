"""Windows host primitives: ACL, locks, atomic replace, process and loopback identity.

No fcntl, no /proc, no POSIX mode bits as a security boundary.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

if sys.platform != "win32":
    raise RuntimeError("windows.win_os is only for Windows")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_NONE = 0
OPEN_ALWAYS = 4
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
LOCKFILE_EXCLUSIVE_LOCK = 0x2
LOCKFILE_FAIL_IMMEDIATELY = 0x1
ERROR_LOCK_VIOLATION = 33
ERROR_SHARING_VIOLATION = 32
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
AF_INET = 2
TCP_TABLE_OWNER_PID_LISTENER = 3
MIB_TCP_STATE_LISTEN = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ADJUST_DEFAULT = 0x0080
TokenOwner = 4
TokenUser = 1

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.LockFileEx.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.DWORD, wintypes.LPVOID,
]
kernel32.LockFileEx.restype = wintypes.BOOL
kernel32.UnlockFileEx.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
]
kernel32.UnlockFileEx.restype = wintypes.BOOL
kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
kernel32.FlushFileBuffers.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.GetProcessTimes.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
]
kernel32.GetProcessTimes.restype = wintypes.BOOL
kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
kernel32.GetFileAttributesW.restype = wintypes.DWORD
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
kernel32.LocalFree.restype = wintypes.HLOCAL
advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
advapi32.OpenProcessToken.restype = wintypes.BOOL
advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
advapi32.GetTokenInformation.restype = wintypes.BOOL
advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
iphlpapi.GetExtendedTcpTable.argtypes = [
    wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
    wintypes.ULONG, ctypes.c_int, wintypes.ULONG,
]
iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class TOKEN_USER(ctypes.Structure):
    _fields_ = [("User", SID_AND_ATTRIBUTES)]


def current_user_sid():
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken")
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(needed))
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, TokenUser, buf, needed, ctypes.byref(needed)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation")
        user = ctypes.cast(buf, ctypes.POINTER(TOKEN_USER)).contents
        sid_str = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(user.User.Sid, ctypes.byref(sid_str)):
            raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW")
        try:
            return sid_str.value
        finally:
            kernel32.LocalFree(sid_str)
    finally:
        kernel32.CloseHandle(token)


def own_new_files():
    """Make files of this process belong to the user, as in a normal session.

    An elevated process gives them to the Administrators group, and private_ok refuses that owner.
    Only the default owner in this process token changes. Permissions and existing files do not.
    """
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    advapi32.SetTokenInformation.restype = wintypes.BOOL
    sid = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW(current_user_sid(), ctypes.byref(sid)):
        raise ctypes.WinError(ctypes.get_last_error())
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_ADJUST_DEFAULT, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_OWNER is a single SID pointer.
        if not advapi32.SetTokenInformation(token, TokenOwner, ctypes.byref(sid), ctypes.sizeof(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.LocalFree(sid)


def is_reparse(path):
    path = Path(path)
    if not os.path.lexists(path):
        return False
    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF:
        raise OSError(ctypes.get_last_error(), "GetFileAttributesW")
    return bool(attrs & 0x400)


def reject_reparse(path):
    path = Path(path)
    if is_reparse(path):
        raise ValueError("reparse point refused: " + str(path))
    return path


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [('nLength', wintypes.DWORD), ('lpSecurityDescriptor', wintypes.LPVOID),
                ('bInheritHandle', wintypes.BOOL)]


kernel32.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_SecurityAttributes)]
kernel32.CreateDirectoryW.restype = wintypes.BOOL


def ensure_private_dir(path):
    path = Path(path)
    if not path.is_absolute() or path.parent == path or '..' in path.parts:
        raise ValueError('Expected absolute non-root directory')
    for component in (*reversed(path.parents), path):
        if os.path.lexists(component):
            reject_reparse(component)
    if path.exists():
        if not path.is_dir() or not private_ok(path):
            raise ValueError('Refusing to modify existing directory ACL')
        return path
    # Create with a protected user-only DACL. Removing inheritance later
    # cannot undo explicit grants supplied by the creating environment.
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    for component in path.parents:
        reject_reparse(component)
    sid = current_user_sid()
    descriptor = ctypes.c_void_p()
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.DWORD)]
    convert.restype = wintypes.BOOL
    if not convert(f'O:{sid}D:P(A;OICI;FA;;;{sid})', 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        if not kernel32.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.LocalFree(descriptor)
    reject_reparse(path)
    if not private_ok(path):raise ValueError('Private directory creation failed')
    return path


def acl_sids(path):
    result = subprocess.run(["icacls", str(path)], capture_output=True, text=True)
    if result.returncode != 0:
        raise OSError(result.stderr or result.stdout)
    return result.stdout


def private_ok(path):
    # Compare SIDs rather than substring-matching localized icacls display names.
    reject_reparse(path)
    script = r"""
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $env:DOT_ACL_CHECK
$sid = [Security.Principal.SecurityIdentifier]
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
if ($acl.GetOwner($sid).Value -ne $me) { exit 1 }
$valid = $false
foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
    if ($rule.AccessControlType -ne 'Allow') { continue }
    if ($rule.IdentityReference.Value -eq $me) { $valid = $true }
    elseif ($rule.IdentityReference.Value -notin @('S-1-5-18','S-1-5-32-544')) { exit 1 }
}
if (-not $valid) { exit 1 }
"""
    shell = _powershell()
    # PowerShell 7 exports a module path that stops Windows PowerShell from loading Get-Acl.
    child = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    child.setdefault('SystemRoot', r'C:\Windows')
    child['DOT_ACL_CHECK'] = str(Path(path).absolute())
    result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', script],
                            env=child,
                            capture_output=True, timeout=10)
    return result.returncode == 0


class ExclusiveLock:
    def __init__(self, path):
        self.path = Path(path)
        self.handle = None

    def acquire(self, wait=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = kernel32.CreateFileW(
            str(self.path), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_NONE,
            None, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            err = ctypes.get_last_error()
            if err in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
                raise BlockingIOError("lock busy")
            raise OSError(err, "CreateFileW lock")
        overlapped = OVERLAPPED()
        flags = LOCKFILE_EXCLUSIVE_LOCK
        if not wait:
            flags |= LOCKFILE_FAIL_IMMEDIATELY
        if not kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(overlapped)):
            err = ctypes.get_last_error()
            kernel32.CloseHandle(handle)
            if err in (ERROR_LOCK_VIOLATION, ERROR_SHARING_VIOLATION):
                raise BlockingIOError("lock busy")
            raise OSError(err, "LockFileEx")
        self.handle = handle
        return self

    def release(self):
        if self.handle:
            overlapped = OVERLAPPED()
            kernel32.UnlockFileEx(self.handle, 0, 1, 0, ctypes.byref(overlapped))
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self.acquire(wait=False)

    def __exit__(self, *exc):
        self.release()


def flush_directory(path):
    handle = kernel32.CreateFileW(
        str(path), GENERIC_READ, 0x1 | 0x2 | 0x4, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if handle == INVALID_HANDLE_VALUE or handle is None:
        return False
    try:
        return bool(kernel32.FlushFileBuffers(handle))
    finally:
        kernel32.CloseHandle(handle)


def atomic_write(path, data, encoding=None):
    """Write bytes or text via a closed temp file, then replace. Retries WinError 32."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        payload = data.encode(encoding or "utf-8")
    else:
        payload = data
    tmp = path.with_name(path.name + ".tmp-" + os.urandom(8).hex())
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(tmp), flags)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    last = None
    for delay in (0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.2):
        if delay:
            time.sleep(delay)
        try:
            os.replace(str(tmp), str(path))
            flush_directory(path.parent)
            return path
        except OSError as exc:
            last = exc
            # 32 = sharing violation, 5 = access denied while the destination is still open.
            if getattr(exc, "winerror", None) not in (5, 32):
                tmp.unlink(missing_ok=True)
                raise
    tmp.unlink(missing_ok=True)
    raise last


def process_image(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def process_start_token(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user_t = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel_t), ctypes.byref(user_t)):
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def process_alive(pid):
    return process_image(pid) is not None


def process_exit_code(pid):
    """Exit code of this PID, or None when it cannot be opened.

    259 is STILL_ACTIVE. An exited process can keep its creation token while
    the last handle remains open, so callers must not treat a matching token
    as proof that the process is still running.
    """
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return int(code.value)
    finally:
        kernel32.CloseHandle(handle)


def same_process_exited(pid, start):
    token = process_start_token(pid)
    if token is None:
        return not process_alive(pid)
    if token != start:
        return False
    code = process_exit_code(pid)
    return code is not None and code != 259


def terminate_pid(pid):
    """Stop one process this port started. Does not walk unrelated trees."""
    handle = kernel32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def _powershell():
    directory = ctypes.create_unicode_buffer(32768)
    size = kernel32.GetSystemDirectoryW(directory, len(directory))
    if not 0 < size < len(directory):
        raise OSError('System directory unavailable')
    return str(Path(directory.value) / 'WindowsPowerShell/v1.0/powershell.exe')


def process_command_line(pid):
    result = subprocess.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-Command",
         f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\").CommandLine"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    line = (result.stdout or "").strip()
    return line or None


def _ntohs_port(value):
    return socket.ntohs(value & 0xFFFF)


def loopback_listeners(port, *, peer=None):
    table = TCP_TABLE_OWNER_PID_LISTENER if peer is None else 4  # OWNER_PID_CONNECTIONS
    size = wintypes.DWORD(0)
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), True, AF_INET, table, 0)
    buf = ctypes.create_string_buffer(size.value)
    ret = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), True, AF_INET, table, 0)
    if ret != 0:
        raise OSError(ret, "GetExtendedTcpTable")
    count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
    rows = []
    offset = ctypes.sizeof(wintypes.DWORD)
    row_size = ctypes.sizeof(MIB_TCPROW_OWNER_PID)
    want = int(port)
    for i in range(count):
        row = MIB_TCPROW_OWNER_PID.from_buffer_copy(buf[offset + i * row_size: offset + (i + 1) * row_size])
        local_port = _ntohs_port(row.dwLocalPort)
        if peer is not None and (_ntohs_port(row.dwRemotePort) != peer or
                                 socket.inet_ntoa(row.dwRemoteAddr.to_bytes(4, 'little')) != '127.0.0.1'):
            continue
        if row.dwState != (MIB_TCP_STATE_LISTEN if peer is None else 5) or local_port != want:
            continue
        addr = socket.inet_ntoa(row.dwLocalAddr.to_bytes(4, "little"))
        rows.append({"addr": addr, "port": local_port, "pid": int(row.dwOwningPid)})
    return rows


def require_peer(inst, port, peer):
    pid = int(inst['pid'])
    if not inst.get('start') or inst['start'] != process_start_token(pid):
        raise ConnectionError('Provider identity changed')
    require_unique_loopback(port, pid=pid)
    rows = loopback_listeners(port, peer=peer)
    if len(rows) != 1 or rows[0]['pid'] != pid or rows[0]['addr'] != '127.0.0.1' or process_start_token(pid) != inst['start']:
        raise ConnectionError('Unverified Provider connection')


def require_unique_loopback(port, pid=None, image=None):
    rows = loopback_listeners(port)
    loop = [r for r in rows if r["addr"] == "127.0.0.1"]
    others = [r for r in rows if r["addr"] != "127.0.0.1"]
    if others:
        raise ValueError("listener is not Windows-local loopback only")
    if len(loop) != 1:
        raise ValueError("need exactly one loopback listener")
    row = loop[0]
    if pid is not None and row["pid"] != int(pid):
        raise ValueError("listener PID mismatch")
    if image is not None:
        actual = process_image(row["pid"])
        if not actual or Path(actual).resolve() != Path(image).resolve():
            raise ValueError("listener image mismatch")
    return row
