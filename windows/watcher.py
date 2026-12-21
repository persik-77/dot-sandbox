"""Watcher stays on a Linux GUI boundary. Windows reports HOLD with reasons."""
from __future__ import annotations

from .preflight import classify_wsl


REQUIREMENTS = [
    "Linux x86-64 CPython",
    "fcntl flock and memfd seals",
    "seccomp",
    "X11 dedicated display",
    "AT-SPI / D-Bus session",
    "systemd user manager",
]


def status():
    wsl = classify_wsl()
    return {
        "state": "HOLD",
        "reason": "Watcher requires a Linux GUI with X11 and AT-SPI; Windows desktop is not a substitute",
        "requires": REQUIREMENTS,
        "wsl": {"usable": wsl["usable"], "reason": wsl["reason"]},
        "windows_native": False,
        "live_dispatch": False,
    }
