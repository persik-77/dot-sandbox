"""Windows-to-WSL2 sandbox integration. Never executes project code on the host."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import io
import re
import tarfile
import secrets
import subprocess

from .preflight import classify_wsl
from .win_os import atomic_write, ensure_private_dir

FORBIDDEN_NAMES = {".git", ".ssh", ".aws", "id_rsa", "credentials"}


def wsl_contract():
    info = classify_wsl()
    return {
        "usable": info["usable"],
        "reason": info["reason"],
        "stub": info["stub"],
        "isolation": "linux-docker-required",
        "host_execution": False,
        "public_browser_port": False,
        "stage_on": "wsl-ext4",
        "refuse_drvfs_executor": True,
    }


def _safe_rel(path):
    path = Path(path)
    if not path.parts or path.anchor or ':' in str(path) or '..' in path.parts or path.is_reserved():
        raise ValueError("unsafe path")
    if any(part.casefold() in FORBIDDEN_NAMES or part.casefold().startswith(".env") for part in path.parts):
        raise ValueError("blocked path")
    return path


def stage_files(source, files, dest):
    """Copy approved bytes into a private staging directory. Does not run them."""
    source = Path(source).resolve()
    dest = ensure_private_dir(dest)
    staged = []
    for name in files:
        rel = _safe_rel(name)
        src = (source / rel).resolve()
        if source not in src.parents and src != source:
            raise ValueError("path escape")
        if not src.is_file() or src.is_symlink():
            raise ValueError("not a regular file: " + str(rel))
        data = src.read_bytes()
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, data)
        staged.append({"path": str(rel).replace("\\", "/"), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    manifest = {"source_kind": "folder", "files": staged, "executor": "wsl2-docker", "host_execution": False}
    atomic_write(dest / "stage.json", json.dumps(manifest, indent=2))
    return manifest


def import_git(repo, files, dest, revision="HEAD"):
    repo = Path(repo).resolve()
    dest = ensure_private_dir(dest)
    staged = []
    for name in files:
        rel = _safe_rel(name)
        blob = subprocess.run(
            ["git", "-C", str(repo), "show", f"{revision}:{str(rel).replace(chr(92), '/')}"],
            capture_output=True,
        )
        if blob.returncode != 0:
            raise ValueError("git blob missing: " + str(rel))
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, blob.stdout)
        staged.append({"path": str(rel).replace("\\", "/"), "sha256": hashlib.sha256(blob.stdout).hexdigest()})
    manifest = {"source_kind": "git", "revision": revision, "files": staged, "host_execution": False}
    atomic_write(dest / "stage.json", json.dumps(manifest, indent=2))
    return manifest


def plan_wsl_copy(stage_dir, distro="DotSandbox"):
    stage_dir = Path(stage_dir).resolve()
    # Destination is a Linux path, never /mnt/c as the executor workspace.
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}', distro):
        raise ValueError('Invalid WSL distribution')
    linux_dest = '/tmp/dot-sandbox-' + secrets.token_hex(16)
    return {
        "distro": distro,
        "windows_stage": str(stage_dir),
        "linux_dest": linux_dest,
        "copy": "wsl -d DISTRO -- mkdir and tar extract into ext4",
        "executor_mount": linux_dest,
        "forbidden_mount": "/mnt/c",
        "docker_flags": [
            "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--user=65532:65532",
        ],
    }


def try_wsl_isolation():
    contract = wsl_contract()
    if not contract["usable"]:
        contract["ran"] = False
        contract["blocker"] = contract["reason"]
        return contract
    probe = subprocess.run(
        ["wsl.exe", "--distribution", "DotSandbox", "--exec", "sh", "-lc", "uname -s; test -d /proc/1 && echo proc; docker info --format '{{.OSType}}'"],
        capture_output=True, text=True,
    )
    contract["ran"] = True
    contract["probe_exit"] = probe.returncode
    contract["probe_out"] = (probe.stdout or "") + (probe.stderr or "")
    return contract


def _archive(stage):
    from .win_os import reject_reparse
    manifest = json.loads(reject_reparse(stage / 'stage.json').read_bytes())
    if manifest.get('host_execution') is not False or not manifest['files']:
        raise ValueError('Unverified stage manifest')
    seen = set()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        for entry in manifest['files']:
            rel = _safe_rel(entry['path'])
            name = rel.as_posix()
            if name.casefold() in seen or name.casefold() == 'stage.json':
                raise ValueError('Duplicate or reserved stage path')
            seen.add(name.casefold())
            item = stage
            for part in rel.parts:item = reject_reparse(item / part)
            if not item.is_file() or item.stat().st_nlink != 1 or stage not in item.resolve().parents:
                raise ValueError('Unsafe stage entry')
            size = item.stat().st_size
            if stream.tell()+size > 64*1024*1024:raise ValueError('Stage too large')
            with item.open('rb') as f:data=f.read(size+1)
            if len(data)!=size or hashlib.sha256(data).hexdigest()!=entry['sha256']:
                raise ValueError('Stage content changed')
            info=tarfile.TarInfo(name)
            info.size=size
            info.mode=0o444
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def execute_task(stage_dir, command, distro=None):
    """Copy staged bytes onto WSL ext4 and run Docker. Never runs project code on Windows."""
    contract = wsl_contract()
    if not contract["usable"]:
        return {
            "ok": False,
            "ran": False,
            "host_execution": False,
            "status": "BLOCKED",
            "reason": contract["reason"],
        }
    stage_dir = Path(stage_dir).resolve()
    plan = plan_wsl_copy(stage_dir, distro=distro or "DotSandbox")
    linux_dest = plan["linux_dest"]
    command_base = ['wsl.exe', "--distribution", plan['distro'], '--exec']
    def run(args, **kw):
        return subprocess.run(command_base+args, capture_output=True, timeout=100, **kw)
    payload = _archive(stage_dir)
    kernel = run(['uname', '-r'])
    if kernel.returncode or b'wsl2' not in kernel.stdout.lower():
        return {'ran':False, 'ok':False, 'host_execution':False, 'status':'BLOCKED','reason':'WSL2 distro unavailable'}
    private_root = linux_dest
    run(['mkdir','-m','700','--',private_root],check=True)
    linux_dest = private_root + '/work'
    try:
        run(['mkdir','-m','755','--',linux_dest],check=True)
        run(['tar','-xf','-','-C',linux_dest,'--no-same-owner'],input=payload,check=True)
        run(['chmod','755',linux_dest],check=True)
        docker = run(['docker','--host=unix:///var/run/docker.sock','run','--rm','--pull=never',
                      *plan['docker_flags'], '-v', f'{linux_dest}:/workspace:ro',
                      '-w', '/workspace','dot-sandbox:local','sh','-lc',command])
    finally:
        run(['rm','-rf','--',private_root],check=True)
    return {
        "ok": docker.returncode == 0,
        "ran": True,
        "host_execution": False,
        "status": "OK" if docker.returncode == 0 else "FAILED",
        "exit": docker.returncode,
        "stdout": (docker.stdout or b"").decode("utf-8", "replace")[-4000:],
        "stderr": (docker.stderr or b"").decode("utf-8", "replace")[-4000:],
        "linux_dest": linux_dest,
        "mount": linux_dest,
    }


def export_patch(baseline_dir, candidate_dir, out_dir):
    baseline_dir = Path(baseline_dir)
    candidate_dir = Path(candidate_dir)
    out_dir = ensure_private_dir(out_dir)
    lines = []
    names = sorted({p.relative_to(baseline_dir).as_posix() for p in baseline_dir.rglob("*") if p.is_file()} |
                   {p.relative_to(candidate_dir).as_posix() for p in candidate_dir.rglob("*") if p.is_file()})
    for name in names:
        if name == "stage.json":
            continue
        a = baseline_dir / name
        b = candidate_dir / name
        left = a.read_text(encoding="utf-8", errors="replace").splitlines() if a.exists() else []
        right = b.read_text(encoding="utf-8", errors="replace").splitlines() if b.exists() else []
        if left != right:
            lines.append(f"--- a/{name}")
            lines.append(f"+++ b/{name}")
            for row in left:
                lines.append("-" + row)
            for row in right:
                lines.append("+" + row)
    patch = "\n".join(lines) + ("\n" if lines else "")
    atomic_write(out_dir / "changes.patch", patch)
    atomic_write(out_dir / 'tests.log', 'No tests were run by export.\n')
    atomic_write(out_dir / 'result.json', json.dumps({
        'status': 'NOT_RUN', 'verified': False, 'host_execution': False,
        'patch_sha256': hashlib.sha256(patch.encode()).hexdigest(),
    }, indent=2))
    return out_dir
