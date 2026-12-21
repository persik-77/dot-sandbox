"""Windows stand-ins for POSIX primitives used by the original Linux modules.

Linux imports stay unchanged. This module is loaded only on win32.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import stat
import sys
import types

if sys.platform != "win32":
    raise RuntimeError("posix_compat is Windows-only")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
kernel32.GetFileAttributesW.restype = wintypes.DWORD
kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
kernel32.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
kernel32.LockFileEx.restype = wintypes.BOOL
kernel32.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
kernel32.UnlockFileEx.restype = wintypes.BOOL
LOCKFILE_EXCLUSIVE_LOCK = 0x2
LOCKFILE_FAIL_IMMEDIATELY = 0x1
LOCKFILE_SHARED_LOCK = 0x0

# Fake but stable uid/gid so original owner checks can run after ACL setup.
WIN_UID = 1000
WIN_GID = 1000


class _Fcntl(types.ModuleType):
    LOCK_SH = 1
    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def flock(self, fd, operation):
        handle = msvcrt_handle(fd)
        overlapped = _OVERLAPPED()
        if operation & self.LOCK_UN:
            kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped))
            return
        flags = LOCKFILE_EXCLUSIVE_LOCK if operation & self.LOCK_EX else LOCKFILE_SHARED_LOCK
        if operation & self.LOCK_NB:
            flags |= LOCKFILE_FAIL_IMMEDIATELY
        if not kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(overlapped)):
            err = ctypes.get_last_error()
            raise BlockingIOError(err, "LockFileEx")


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


def _open_directory(path, *, directory=True):
    import msvcrt
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT
    handle = kernel32.CreateFileW(str(path), 0x80000000, 7, None, 3, flags, None)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        raise OSError(ctypes.get_last_error(), "CreateFileW", str(path))
    try:
        tag = (wintypes.DWORD * 2)()
        if not kernel32.GetFileInformationByHandleEx(wintypes.HANDLE(handle), 9, ctypes.byref(tag), ctypes.sizeof(tag)):
            raise OSError('cannot check open file')
        if tag[0] & 0x400 or bool(tag[0] & 0x10) != directory:
            raise OSError('wrong type or reparse point')
        buf = ctypes.create_unicode_buffer(32768)
        size = kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        actual = buf.value.removeprefix('\\\\?\\')
        if not 0 < size < len(buf) or Path(actual) != Path(os.path.abspath(path)):
            raise OSError('unexpected file target')
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise


def _open_nofollow(path, flags, mode):
    """Open without following a reparse point. Writes stay no-follow."""
    import msvcrt
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    access = 0
    if flags & os.O_RDWR:
        access = 0x80000000 | 0x40000000
    elif flags & os.O_WRONLY:
        access = 0x40000000
    else:
        access = 0x80000000
    if flags & getattr(os, "O_APPEND", 0):
        access = (access & ~0x40000000) | 0x0004  # FILE_APPEND_DATA
    if flags & os.O_CREAT and flags & os.O_EXCL:
        disposition = 1  # CREATE_NEW
    else:
        raise PermissionError("no-follow writes require exclusive creation")
    handle = kernel32.CreateFileW(str(path), access, 7, None, disposition, 0x00200000 | 0x80, None)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        err = ctypes.get_last_error()
        raise OSError(err, "CreateFileW", str(path))
    try:
        tag = (wintypes.DWORD * 2)()
        kernel32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
        if not kernel32.GetFileInformationByHandleEx(wintypes.HANDLE(handle), 9, ctypes.byref(tag), ctypes.sizeof(tag)):
            raise OSError("cannot check open file")
        if tag[0] & 0x400 or tag[0] & 0x10:
            raise OSError(40, "reparse point refused", str(path))
        buf = ctypes.create_unicode_buffer(32768)
        size = kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        actual = buf.value.removeprefix("\\\\?\\")
        if not 0 < size < len(buf) or Path(actual) != Path(os.path.abspath(path)):
            raise OSError("unexpected file target")
        osf = os.O_BINARY
        if flags & os.O_RDWR:
            osf |= os.O_RDWR
        elif flags & os.O_WRONLY:
            osf |= os.O_WRONLY
        else:
            osf |= os.O_RDONLY
        if flags & getattr(os, "O_APPEND", 0):
            osf |= os.O_APPEND
        return msvcrt.open_osfhandle(handle, osf)
    except BaseException:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise


def msvcrt_handle(fd):
    import msvcrt
    return msvcrt.get_osfhandle(fd if isinstance(fd, int) else fd.fileno())


def _is_reparse(path):
    attrs = kernel32.GetFileAttributesW(str(path))
    return attrs != 0xFFFFFFFF and bool(attrs & 0x400)


_installed = False
_orig_open = os.open
_orig_stat = os.stat
_orig_lstat = os.lstat
_orig_fstat = os.fstat


def _wrap_stat_result(info, path=None):
    # Present owner-only mode bits so original POSIX checks can run after ACL setup.
    mode = info.st_mode
    if stat.S_ISDIR(mode):
        mode = (mode & ~0o777) | 0o700
    elif stat.S_ISREG(mode):
        mode = (mode & ~0o777) | 0o600
    values = list(info)
    values[0] = mode
    values[4] = WIN_UID
    values[5] = WIN_GID
    return os.stat_result(values)


def install():
    global _installed
    if _installed:
        return
    if not hasattr(os, "getuid"):
        os.getuid = lambda: WIN_UID  # type: ignore[attr-defined]
    if not hasattr(os, "geteuid"):
        os.geteuid = lambda: WIN_UID  # type: ignore[attr-defined]
    if not hasattr(os, "getgid"):
        os.getgid = lambda: WIN_GID  # type: ignore[attr-defined]
    if not hasattr(os, "O_NOFOLLOW"):
        os.O_NOFOLLOW = 0x10000000  # private marker, stripped before CRT open
    if not hasattr(os, "O_DIRECTORY"):
        os.O_DIRECTORY = 0x20000000
    if not hasattr(os, "O_NONBLOCK"):
        os.O_NONBLOCK = 0

    def open_compat(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            if Path(path).anchor or '..' in Path(path).parts:
                raise OSError('invalid relative path')
            buf = ctypes.create_unicode_buffer(32768)
            size = kernel32.GetFinalPathNameByHandleW(msvcrt_handle(dir_fd), buf, len(buf), 0)
            if not 0 < size < len(buf):
                raise OSError('invalid directory handle')
            path = str(Path(buf.value.removeprefix('\\\\?\\')) / path)
        if flags & os.O_NOFOLLOW:
            p = Path(os.path.abspath(path))
            if any(_is_reparse(x) for x in p.parents):
                raise OSError(40, 'reparse point refused', str(path))
            if p.exists() and _is_reparse(p):
                raise OSError(40, 'reparse point refused', str(path))
            if flags & os.O_DIRECTORY:
                return _open_directory(p, directory=True)
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                return _open_nofollow(p, flags, mode)
            return _open_directory(p, directory=False)
        if flags & getattr(os, "O_DIRECTORY", 0):
            return _open_directory(path)
        # Drop POSIX-only flags Windows open does not understand.
        clean = flags
        for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK", "O_CLOEXEC"):
            bit = getattr(os, name, 0)
            if bit:
                clean &= ~bit
        if clean & os.O_CREAT:
            return _orig_open(path, clean, mode)
        return _orig_open(path, clean)

    def stat_compat(path, *args, **kwargs):
        return _wrap_stat_result(_orig_stat(path, *args, **kwargs), path)

    def lstat_compat(path, *args, **kwargs):
        return _wrap_stat_result(_orig_lstat(path, *args, **kwargs), path)

    def fstat_compat(fd):
        return _wrap_stat_result(_orig_fstat(fd))

    os.open = open_compat  # type: ignore[assignment]
    if not hasattr(os, "fchmod"):
        def fchmod_compat(fd, mode):
            # Windows ACLs are applied on the containing private directory.
            return None
        os.fchmod = fchmod_compat  # type: ignore[attr-defined]
    sys.modules["fcntl"] = _Fcntl("fcntl")
    _installed = True
