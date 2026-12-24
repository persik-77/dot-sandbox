"""Run the Windows suite with files owned by the current user, as in a normal session.

An elevated administrator creates files owned by the Administrators group, and the
private-directory check refuses those. CI runners are always elevated.
"""
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from windows.win_os import advapi32, current_user_sid, kernel32

TOKEN_ADJUST_DEFAULT = 0x0080
TokenOwner = 4


def own_new_files():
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


if __name__ == '__main__':
    own_new_files()
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
