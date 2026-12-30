"""Use Security.framework prompts, never a secret in argv or an ephemeral password."""
import ctypes as c
import os
from pathlib import Path


def login_path(home=None):
    root = Path(home) if home is not None else Path.home()
    return root / 'Library' / 'Keychains' / 'login.keychain-db'



def ensure_login(home=None):
    path = login_path(home)
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError('Refusing a symlinked login keychain')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    security = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
    core = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    ref = c.c_void_p()
    name = os.fsencode(path)
    try:
        # Do not change the default keychain or search list. Password entry is
        # handled by macOS, including on subsequent launches after a lock.
        if path.exists():
            status = security.SecKeychainOpen(name, c.byref(ref))
        else:
            status = security.SecKeychainCreate(name, 0, None, 1, None, c.byref(ref))
        if status or not ref.value:
            raise RuntimeError('Open or create the login keychain in the graphical session')
        flags = c.c_uint32()
        if security.SecKeychainGetStatus(ref, c.byref(flags)):
            raise RuntimeError('Cannot read login keychain status')
        if not flags.value & 1 and security.SecKeychainUnlock(ref, 0, None, 0):
            raise RuntimeError('Unlock login keychain in the graphical session')
        if security.SecKeychainGetStatus(ref, c.byref(flags)) or not flags.value & 1:
            raise RuntimeError('Login keychain is locked')
        return path
    finally:
        if ref.value:
            core.CFRelease(ref)
