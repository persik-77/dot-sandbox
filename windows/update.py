"""Offline signed update/rollback fixtures. Does not change upstream signing pins."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

from .win_os import atomic_write, ensure_private_dir


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_fixture(root, version, payload):
    root = ensure_private_dir(root)
    archive = root / f"dot-sandbox-windows-{version}.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("VERSION", payload)
    digest = sha256_file(archive)
    manifest = {"version": version, "sha256": digest, "settings_schema": 1}
    atomic_write(root / "manifest.json", json.dumps(manifest, indent=2))
    # Fixture signature is the SHA256 of the manifest bytes, not a production key.
    sig = hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()
    atomic_write(root / "manifest.sig", sig)
    return manifest


def verify_fixture(root):
    root = Path(root)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    expected_sig = hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()
    actual_sig = (root / "manifest.sig").read_text(encoding="utf-8").strip()
    if actual_sig != expected_sig:
        raise ValueError("fixture signature mismatch")
    archive = root / f"dot-sandbox-windows-{manifest['version']}.zip"
    if sha256_file(archive) != manifest["sha256"]:
        raise ValueError("archive digest mismatch")
    return manifest


def apply_fixture(root, state):
    manifest = verify_fixture(root)
    state = ensure_private_dir(state)
    selector = state / "active.json"
    previous = None
    if selector.exists():
        previous = json.loads(selector.read_text(encoding="utf-8"))
        atomic_write(state / "previous.json", json.dumps(previous, indent=2))
    atomic_write(selector, json.dumps({"version": manifest["version"], "sha256": manifest["sha256"]}, indent=2))
    return {"active": manifest["version"], "previous": None if not previous else previous.get("version")}


def rollback_fixture(state):
    state = Path(state)
    previous = state / "previous.json"
    if not previous.exists():
        raise ValueError("no previous selector")
    data = json.loads(previous.read_text(encoding="utf-8"))
    atomic_write(state / "active.json", json.dumps(data, indent=2))
    return data
