"""MCP and tunnel-client prerequisite probe. No tunnel start, no public bind."""
from __future__ import annotations

import os
from pathlib import Path
import shutil

from .sandbox import wsl_contract


def _which_any(names):
    found = []
    for name in names:
        path = shutil.which(name)
        if path:
            found.append({"name": name, "path": path})
    extra = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "openai-tunnel" / "tunnel.exe",
        Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "tunnel",
    ]
    for path in extra:
        if path.is_file():
            found.append({"name": path.name, "path": str(path)})
    return found


def probe():
    clients = _which_any(("tunnel", "tunnel.exe", "openai-tunnel", "cloudflared"))
    wsl = wsl_contract()
    ready = bool(clients) and wsl["usable"]
    return {
        "tunnel_clients": clients,
        "wsl": wsl,
        "mcp_local_fixture": True,
        "external_tunnel_started": False,
        "public_port": False,
        "ready": ready,
        "blocker": None if ready else (
            "WSL2 Linux required for sandbox MCP executor" if not wsl["usable"]
            else "OpenAI tunnel client not installed"
        ),
    }
