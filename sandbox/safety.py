"""Shared filters for data that may leave the machine or be stored: secrets, private URLs and patches."""
import os
import re
import stat
import subprocess
from pathlib import Path

SECRET_PATTERNS = [
    re.compile(p, re.I) for p in (
        r'\bsk-[A-Za-z0-9_-]{16,}', r'\bgh[pousr]_[A-Za-z0-9]{20,}', r'\bgithub_pat_[A-Za-z0-9_]{20,}',
        r'\bAKIA[0-9A-Z]{16}\b', r'\bxox[abprs]-[A-Za-z0-9-]{10,}', r'\bya29\.[A-Za-z0-9_-]{20,}',
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----', r'\bBearer\s+[A-Za-z0-9._~+/=-]{16,}',
        r'\b(?:password|passwd|secret|token|api[_-]?key|cookie|session[_-]?id)\s*[:=]\s*\S{6,}',
        r'\b__Secure-[A-Za-z0-9_.-]+=', r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.',
        r'[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@', r'https?://[^\s]*[?&](?:token|key|sig|signature|auth|code)=[^\s&]+',
    )
]
PATCH_PATTERN = re.compile(r'^(?:diff --git |--- a/|\+\+\+ b/|@@ -\d)', re.M)
_PRIVATE_DIR_CACHE = {}
_WINDOWS_PRIVATE_ERROR = 'directory must be private to the current user (owner-only ACL)'
_WINDOWS_ACL_CHECK_ERROR = 'could not check the directory ACL (Windows PowerShell missing or timed out): '
_WINDOWS = os.name == 'nt'


def _is_windows():
    return _WINDOWS


class Unsafe(ValueError):
    """Text that must not be stored or sent."""


def _powershell():
    return Path(os.environ.get('SystemRoot') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'


def _powershell_env(path=None):
    child = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
    child.setdefault('SystemRoot', r'C:\Windows')
    if path is not None:
        child['DOT_ACL_CHECK'] = str(Path(path).resolve())
    return child


def _windows_user_sid():
    script = r"""
$ErrorActionPreference = 'Stop'
[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
"""
    result = subprocess.run([str(_powershell()), '-NoProfile', '-NonInteractive', '-Command', script],
                            env=_powershell_env(), capture_output=True, text=True, timeout=30)
    sid = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch(r'S-\d-\d+(?:-\d+)+', sid):
        raise OSError('could not determine the current user SID')
    return sid


def _windows_private_acl(path):
    script = r"""
$ErrorActionPreference = 'Stop'
$acl = Get-Acl -LiteralPath $env:DOT_ACL_CHECK
$sid = [Security.Principal.SecurityIdentifier]
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$owner = $acl.GetOwner($sid).Value
if ($owner -ne $me -and $owner -ne 'S-1-5-32-544') { exit 1 }
$valid = $false
# OWNER RIGHTS maps to the owner (current user or Administrators); Python 3.13 mkdir(mode=0o700) grants only OWNER RIGHTS, SYSTEM and Administrators.
$allowed = @($me, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4')
foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
    if ($rule.AccessControlType -ne 'Allow') { continue }
    if ($rule.IdentityReference.Value -in @($me, 'S-1-3-4')) { $valid = $true }
    elseif ($rule.IdentityReference.Value -notin $allowed) { exit 1 }
}
if (-not $valid) { exit 1 }
"""
    result = subprocess.run([str(_powershell()), '-NoProfile', '-NonInteractive', '-Command', script],
                            env=_powershell_env(path), capture_output=True, timeout=30)
    return result.returncode == 0


def secret_reason(text):
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return 'credential-like or private URL content'
    return None


def check_text(text, *, allow_patch=False):
    if not isinstance(text, str):
        raise Unsafe('text required')
    if '\x00' in text:
        raise Unsafe('NUL byte')
    reason = secret_reason(text)
    if reason:
        raise Unsafe(reason)
    if re.search(r'(?i)\b(?:https?|ssh|file)://|\b(?:cookie|authorization|password|token)\s*[:=]',text):
        raise Unsafe('do not store links or credentials')
    if not allow_patch and PATCH_PATTERN.search(text):
        raise Unsafe('patch content; store a digest reference instead')
    return text


def private_dir(path, *, create=False):
    """Return an absolute private directory owned by the current user, refusing symlinks."""
    path = Path(path)
    if not path.is_absolute():
        raise Unsafe('use an absolute directory')
    if path.resolve(strict=False) != path.absolute() and not _is_windows():
        raise Unsafe('symlink in private directory path')
    created = create and not os.path.lexists(path)
    if created:
        path.mkdir(mode=0o700, parents=False)
    if _is_windows():
        try:
            if created:
                try:
                    sid = _windows_user_sid()
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise Unsafe(_WINDOWS_ACL_CHECK_ERROR + str(path)) from exc
                except Exception as exc:
                    raise Unsafe(_WINDOWS_PRIVATE_ERROR) from exc
                try:
                    icacls = str(Path(os.environ.get('SystemRoot') or r'C:\Windows') / 'System32' / 'icacls.exe')
                    result = subprocess.run(
                        [icacls, str(path), '/inheritance:r', '/grant:r', '*%s:(OI)(CI)F' % sid],
                        env=_powershell_env(), capture_output=True, timeout=30)
                    if result.returncode != 0:
                        raise OSError('icacls failed')
                    result = subprocess.run(
                        [icacls, str(path), '/remove:g', '*S-1-3-4'],
                        env=_powershell_env(), capture_output=True, timeout=30)
                    if result.returncode != 0:
                        raise OSError('icacls failed')
                except Exception as exc:
                    raise Unsafe(_WINDOWS_PRIVATE_ERROR) from exc
                _PRIVATE_DIR_CACHE.pop(str(path.resolve()), None)
            info = os.lstat(path)
            if getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400):
                raise Unsafe('not a real directory: ' + str(path))
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise Unsafe('not a real directory: ' + str(path))
            key = str(path.resolve())
            if key not in _PRIVATE_DIR_CACHE:
                try:
                    private = _windows_private_acl(path)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise Unsafe(_WINDOWS_ACL_CHECK_ERROR + str(path)) from exc
                except Exception as exc:
                    raise Unsafe(_WINDOWS_PRIVATE_ERROR) from exc
                if not private:
                    raise Unsafe(_WINDOWS_PRIVATE_ERROR)
                _PRIVATE_DIR_CACHE[key] = True
        except BaseException:
            if created:
                try:
                    os.rmdir(path)
                except OSError:
                    pass
            raise
        return path
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise Unsafe('not a real directory: ' + str(path))
    if hasattr(os, 'getuid'):
        if info.st_uid != os.getuid():
            raise Unsafe('directory owned by another user')
        if info.st_mode & 0o077:
            raise Unsafe('directory must not be accessible to other users (chmod 700)')
    return path


def private_file(path):
    if os.path.lexists(path):
        info = os.lstat(path)
        if _is_windows() and getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400):
            raise Unsafe('not a regular file: ' + Path(path).name)
        if info.st_nlink != 1 or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise Unsafe('not a regular file: ' + Path(path).name)
        # Windows file privacy is inherited from the checked private directory.
        if not _is_windows() and hasattr(os, 'getuid') and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise Unsafe('file must be private to the current user')
    return Path(path)