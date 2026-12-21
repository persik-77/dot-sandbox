"""Vision fixture: screenshot of a local HTML page. No live Dot, no remote images."""
from __future__ import annotations

import json
from pathlib import Path

from .win_os import atomic_write, ensure_private_dir


def describe_screenshot(path):
    path = Path(path)
    data = path.read_bytes()
    png = data.startswith(b"\x89PNG\r\n\x1a\n")
    return {
        "ok": png and len(data) > 32,
        "path": str(path),
        "bytes": len(data),
        "png": png,
        "backend": "local-fixture-screenshot",
        "live_dot": False,
    }


def record(dest, shot_info, boundary=None):
    dest = ensure_private_dir(dest)
    payload = dict(shot_info)
    payload["boundary"] = boundary
    atomic_write(dest / "vision.json", json.dumps(payload, indent=2))
    return payload
