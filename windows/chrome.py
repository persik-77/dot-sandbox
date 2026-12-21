"""Dedicated Chrome discovery and Chrome for Testing fetch into private scratch."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request
import zipfile

from .preflight import find_chrome
from .win_os import ensure_private_dir, process_command_line, process_image, require_unique_loopback

CFT_INDEX = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json"
CFT_PREFIX = "https://storage.googleapis.com/chrome-for-testing-public/"


def chrome_version(exe):
    exe = Path(exe)
    # File version via PowerShell to avoid launching a browser profile.
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"[Diagnostics.FileVersionInfo]::GetVersionInfo('{str(exe).replace(chr(39), chr(39)+chr(39))}').ProductVersion"],
        capture_output=True, text=True,
    )
    return (proc.stdout or "").strip() or None


def fetch_cft(dest_root):
    dest_root = ensure_private_dir(dest_root)
    with urllib.request.urlopen(CFT_INDEX, timeout=60) as reply:
        if reply.geturl() != CFT_INDEX and not reply.geturl().startswith("https://googlechromelabs.github.io/"):
            raise ValueError("Chrome for Testing index origin mismatch")
        payload = json.loads(reply.read().decode("utf-8"))
    stable = payload["channels"]["Stable"]
    version = stable["version"]
    url = None
    for item in stable["downloads"]["chrome"]:
        if item["platform"] == "win64":
            url = item["url"]
            break
    if not url or not url.startswith(CFT_PREFIX) or "/win64/chrome-win64.zip" not in url:
        raise ValueError("unexpected Chrome for Testing URL")
    archive = dest_root / f"chrome-win64-{version}.zip"
    urllib.request.urlretrieve(url, archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    extract = dest_root / f"chrome-win64-{version}"
    if extract.exists():
        raise ValueError("Chrome extract dir already exists")
    extract.mkdir()
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(extract)
    exe = next(extract.rglob("chrome.exe"), None)
    if exe is None:
        raise ValueError("chrome.exe missing from Chrome for Testing archive")
    observed = chrome_version(exe)
    meta = {
        "origin": url,
        "index": CFT_INDEX,
        "version": version,
        "sha256": digest,
        "exe": str(exe),
        "file_version": observed,
    }
    (dest_root / "cft-meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def resolve_chrome(scratch):
    installed = find_chrome()
    if installed:
        return {"kind": "installed", "exe": installed, "version": chrome_version(installed)}
    meta_path = Path(scratch) / "cft" / "cft-meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if Path(meta["exe"]).is_file():
            return {"kind": "cft", **meta}
    meta = fetch_cft(Path(scratch) / "cft")
    return {"kind": "cft", **meta}


def launch_dedicated(exe, profile, url, extra_args=None):
    profile = ensure_private_dir(profile)
    args = [
        str(exe),
        f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-features=Translate,MediaRouter",
        url,
    ]
    if extra_args:
        args.extend(extra_args)
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port_file = Path(profile) / "DevToolsActivePort"
    deadline = time.time() + 20
    while time.time() < deadline:
        if port_file.is_file() and port_file.stat().st_size > 0:
            break
        if proc.poll() is not None:
            raise RuntimeError("Chrome exited before DevToolsActivePort")
        time.sleep(0.1)
    else:
        proc.terminate()
        raise RuntimeError("DevToolsActivePort not written")
    lines = port_file.read_text(encoding="utf-8").splitlines()
    port = int(lines[0])
    route = lines[1] if len(lines) > 1 else ""
    row = require_unique_loopback(port)
    image = process_image(row["pid"])
    cmdline = process_command_line(row["pid"]) or ""
    if image and Path(image).name.lower() != "chrome.exe":
        proc.terminate()
        raise RuntimeError("listener is not chrome.exe")
    if str(profile) not in cmdline and str(profile).replace("\\", "/") not in cmdline:
        # Chrome may quote the path; still require the profile token.
        if Path(profile).name not in cmdline:
            proc.terminate()
            raise RuntimeError("listener profile mismatch")
    return {
        "pid": proc.pid,
        "listener_pid": row["pid"],
        "port": port,
        "route": route,
        "profile": str(profile),
        "exe": str(exe),
        "proc": proc,
        "endpoint": f"ws://127.0.0.1:{port}{route}",
    }
