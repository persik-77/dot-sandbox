"""Repeatable Windows preflight. Read-only except throwaway fixtures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tempfile

from . import win_os


def _reg(name):
    import winreg
    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
    try:
        value, _ = winreg.QueryValueEx(key, name)
        return str(value)
    finally:
        winreg.CloseKey(key)


def decode_wsl(data: bytes) -> str:
    if not data:
        return ""
    if len(data) >= 4 and data[1] == 0 and data[3] == 0:
        return data.decode("utf-16le", "replace")
    return data.decode("utf-8", "replace")


def run_wsl(args):
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wsl.exe"
    if not exe.exists():
        return {"present": False, "exit": None, "text": "wsl.exe missing"}
    proc = subprocess.run([str(exe), *args], capture_output=True)
    text = decode_wsl(proc.stdout + proc.stderr).strip()
    return {"present": True, "exit": proc.returncode, "text": text}


def classify_wsl():
    status = run_wsl(["--status"])
    listing = run_wsl(["--list", "--verbose"])
    version = run_wsl(["--version"])
    blob = "\n".join([status.get("text") or "", listing.get("text") or "", version.get("text") or ""])
    stub = (
        status.get("exit") == 50
        or "Usage: wsl.exe" in blob
        or version.get("exit") not in (0, None) and "Usage: wsl.exe" in (version.get("text") or "")
    )
    distros = []
    if listing.get("exit") == 0:
        for line in (listing.get("text") or "").splitlines():
            if line.strip() and "NAME" not in line.upper() and "Copyright" not in line:
                distros.append(line.strip())
    usable = (not stub) and status.get("exit") == 0 and bool(distros)
    reason = "usable"
    if stub:
        reason = "stub_optional_component_missing"
    elif not distros:
        reason = "no_distro"
    return {
        "stub": stub,
        "usable": usable,
        "reason": reason,
        "status": status,
        "list": listing,
        "version": version,
        "distros": distros,
        "nested_support": "not_assumed",
    }


def find_chrome():
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    extra = os.environ.get("DOT_WIN_CHROME")
    if extra and Path(extra).is_file():
        return extra
    return None


def python_info():
    return {
        "version": sys.version.split()[0],
        "ok": sys.version_info >= (3, 11),
        "fcntl": False,
        "executable": sys.executable,
    }


def fixture_checks():
    root = Path(tempfile.mkdtemp(prefix="dot-win-preflight-"))
    try:
        space = root / "dir with spaces"
        uni = root / "каталог"
        space.mkdir()
        uni.mkdir()
        (space / "file name.txt").write_bytes(b"spaces\r\n")
        (uni / "файл.txt").write_text("unicode\n", encoding="utf-8")
        lock_path = root / "lock.bin"
        lock_path.write_bytes(b"lock")
        first = win_os.ExclusiveLock(lock_path)
        first.acquire()
        blocked = False
        try:
            second = win_os.ExclusiveLock(lock_path)
            second.acquire()
            second.release()
        except BlockingIOError:
            blocked = True
        first.release()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        second_blocked = False
        other = socket.socket()
        try:
            other.bind(("127.0.0.1", port))
        except OSError:
            second_blocked = True
        finally:
            other.close()
            listener.close()
        return {
            "spaces_unicode": (space / "file name.txt").exists() and (uni / "файл.txt").exists(),
            "crlf": b"\r\n" in (space / "file name.txt").read_bytes(),
            "lock_exclusive": blocked,
            "loopback_unique": second_blocked,
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


def collect():
    product = _reg("ProductName")
    edition = _reg("EditionID")
    build = int(_reg("CurrentBuild"))
    win11 = build >= 22000 and "Windows 11" in product
    chrome = find_chrome()
    wsl = classify_wsl()
    fixtures = fixture_checks()
    checks = {
        "windows": sys.platform == "win32",
        "windows11": win11,
        "product": product,
        "edition": edition,
        "build": build,
        "arch": platform.machine(),
        "python": python_info(),
        "chrome": chrome,
        "git": shutil.which("git"),
        "wsl": wsl,
        "fixtures": fixtures,
        "elevated": False,
    }
    try:
        import ctypes
        checks["elevated"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        pass
    return checks


def main(argv=None):
    data = collect()
    print(json.dumps(data, indent=2, ensure_ascii=False))
    if not data["windows"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
