"""Windows attach to one dedicated Chrome. Port of browser_attach without fcntl or /proc."""
from __future__ import annotations

from pathlib import Path
import re

from .win_os import (
    ExclusiveLock,
    process_command_line,
    process_image,
    reject_reparse, private_ok,
    require_unique_loopback,
)


def require(ok, message="Need a private, dedicated Chrome with a local ephemeral debugging listener"):
    if not ok:
        raise ValueError(message)


def matches_profile(args, profile):
    profiles = [arg for arg in args if re.match(r'^(?:--?|/)user-data-dir', arg.strip(), re.I)]
    return '--' not in args and profiles == ['--user-data-dir=' + str(profile)]


class Lease:
    def __init__(self, path, expected_exe=None):
        path = Path(path)
        require(path.is_absolute() and path.resolve(strict=True) == path)
        for component in (*reversed(path.parents), path):
            reject_reparse(component)
        require(private_ok(path), 'Chrome profile must be private')
        reject_reparse(path / 'attach.lock')
        self.lock = ExclusiveLock(path / "attach.lock")
        self.lock.acquire()
        try:
            port_file = path / "DevToolsActivePort"
            reject_reparse(port_file)
            require(port_file.is_file())
            raw = port_file.read_bytes()
            match = re.fullmatch(
                rb"([1-9][0-9]{0,4})\n(/devtools/browser/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\n?",
                raw.replace(b"\r\n", b"\n"),
            )
            if not match or int(match[1]) > 65535:
                raise ValueError("Invalid Chrome endpoint")
        except BaseException:
            self.lock.release()
            raise
        self.profile = path
        self.port = int(match[1])
        self.route = match[2].decode("ascii")
        self.expected_exe = expected_exe
        self.owner = None

    def endpoint(self):
        row = require_unique_loopback(self.port)
        image = process_image(row["pid"])
        require(image and Path(image).name.lower() == "chrome.exe", "listener image is not Chrome")
        if self.expected_exe:
            require(Path(image).resolve() == Path(self.expected_exe).resolve(), "listener image mismatch")
        cmdline = process_command_line(row["pid"]) or ""
        import ctypes
        argc = ctypes.c_int()
        parse = ctypes.windll.shell32.CommandLineToArgvW
        parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
        parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
        require(cmdline)
        argv = parse(cmdline, ctypes.byref(argc))
        require(bool(argv))
        try:
            require(matches_profile(argv[1:argc.value], self.profile), 'listener profile mismatch')
        finally:
            ctypes.windll.kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))
        require(self.owner in (None, row["pid"]))
        self.owner = row["pid"]
        return f"ws://127.0.0.1:{self.port}{self.route}"

    def close(self):
        self.lock.release()
