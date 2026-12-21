"""Opt-in local setup; checking alone never installs, downloads or touches credentials."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import shlex
import stat
import subprocess as sp
import sys
import tempfile
import urllib.parse
import urllib.request

from core import ARCHES

ROOT = Path(__file__).resolve().parent
BASE_IMAGE = 'docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64'


class OnlyHTTPS(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, message, headers, url):
        if not safe_url(url):
            raise ValueError("Image download redirect must remain public HTTPS")
        return super().redirect_request(req, fp, code, message, headers, url)


def safe_url(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and bool(p.hostname) and not (p.username or p.password or p.query or p.fragment)


def image_bundle(url, sha):
    if not safe_url(url) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("Use HTTPS without credentials and a separately verified SHA-256")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), OnlyHTTPS())
    with tempfile.NamedTemporaryFile(prefix="dot-image-") as tmp, client.open(url, timeout=30) as reply:
        size, h = 0, hashlib.sha256()
        while data := reply.read(1024 * 1024):
            size += len(data)
            if size > 3 * 1024**3:
                raise ValueError("Image bundle exceeds the download limit")
            h.update(data)
            tmp.write(data)
        if h.hexdigest() != sha:
            raise ValueError("Image bundle SHA-256 mismatch; nothing loaded")
        tmp.flush()
        sp.run(["docker", "load", "-i", tmp.name], check=True)


def install_cli(directory):
    if os.getuid() == 0:
        raise ValueError("Install the user CLI without sudo")
    if os.getuid() != os.geteuid() or os.getgid() != os.getegid():
        raise ValueError("Install the user CLI without elevation")
    if (not directory.is_absolute() or not str(directory).isprintable()
            or ".." in directory.parts or directory.resolve() != directory):
        raise ValueError("Use a direct absolute user bin directory")
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    spec = directory.lstat()
    if (directory.resolve() != directory or not stat.S_ISDIR(spec.st_mode)
            or spec.st_uid != os.getuid() or spec.st_mode & 0o022):
        raise ValueError("Use your own non-symlink bin directory, not writable by other users")
    target = directory / "dot-sandbox"
    source = shlex.quote(str(ROOT / "dot-sandbox"))
    # A short write or interrupted fsync must not publish a partial launcher.
    staged = directory / (".dot-sandbox-" + os.urandom(16).hex())
    fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write('#!/bin/sh\nexec /bin/sh ' + source + ' "$@"\n')
            out.flush()
            os.fchmod(out.fileno(), 0o755)
            os.fsync(out.fileno())
        try:
            os.link(staged, target, follow_symlinks=False)
        except FileExistsError:
            raise ValueError("dot-sandbox already exists in this bin directory; nothing was overwritten") from None
    finally:
        staged.unlink()
    print("Installed:", target)
    print("Keep this trusted checkout in place; put your user bin on PATH yourself if needed.")
    return 0


def main(argv):
    p = argparse.ArgumentParser(prog="dot-sandbox setup", allow_abbrev=False)
    p.add_argument("--check", action="store_true", help="diagnose only (also the default)")
    p.add_argument("--install-cli", action="store_true", help="install only the non-overwriting user wrapper")
    p.add_argument("--bin-dir", type=Path, help="override ~/.local/bin for --install-cli")
    p.add_argument("--install", action="store_true", help="opt in to Ubuntu/Debian package install")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--build", action="store_true", help="opt in to rebuilding the local image")
    mode.add_argument("--image-url", help="opt in to downloading a verified image bundle")
    p.add_argument("--sha256")
    p.add_argument("--base-image", help="explicit local build base (prefer an approved multi-architecture digest)")
    p.add_argument("--smoke", action="store_true")
    a = p.parse_args(argv)
    if a.install_cli:
        if a.check or a.install or a.build or a.image_url or a.smoke or a.sha256 or a.base_image:
            p.error("--install-cli is a separate operation")
        return install_cli(a.bin_dir or Path.home() / ".local/bin")
    if a.bin_dir:
        p.error("--bin-dir requires --install-cli")
    if a.check and (a.install or a.build or a.image_url or a.smoke):
        p.error("--check cannot be combined with setup actions")
    if bool(a.image_url) != bool(a.sha256):
        p.error("--image-url and --sha256 must be supplied together")
    arch = ARCHES.get(platform.machine())
    if platform.system() == "Darwin" and arch:
        print(f"Host: Darwin/{arch}; Python: {platform.python_version()}")
        print("Docker:", "CLI present" if shutil.which("docker") else "not installed")
        if not shutil.which("docker"):
            print("Docker: no accessible native Linux daemon")
            return 1
        return 0 if shutil.which("git") and sys.version_info >= (3, 11) else 1
    if not arch or platform.system() != "Linux":
        raise ValueError("Setup supports Linux amd64 and arm64")
    if a.install:
        if not shutil.which("apt-get") or (os.getuid() and not shutil.which("sudo")):
            raise ValueError("Automatic install is supported for Debian/Ubuntu with apt-get and sudo")
        prefix = [] if os.getuid() == 0 else ["sudo", "--"]
        for arguments in (["update"], ["install", "git", "python3", "docker.io"]):
            sp.run([*prefix, "apt-get", *arguments], check=True)
    missing = [command for command in ("git", "python3", "docker") if not shutil.which(command)]
    print(f"Host: Linux/{arch}; Python: {platform.python_version()}")
    print("Required executables:", ", ".join(missing) if missing else "available")
    print("Optional official tunnel-client:", "available" if shutil.which("tunnel-client") else "not found")
    if missing or sys.version_info < (3, 11):
        print("Install requirements locally, or opt in with setup --install on Debian/Ubuntu.")
        return 1
    docker = sp.run(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                    capture_output=True, text=True, timeout=15)
    host = docker.stdout.strip().split("/")
    if docker.returncode or len(host) != 2 or host[0] != "linux" or ARCHES.get(host[1]) != arch:
        print("Docker: no accessible native Linux daemon")
        return 1
    image = os.environ.get("DOT_SANDBOX_IMAGE", "dot-sandbox:local")
    if a.image_url:
        image_bundle(a.image_url, a.sha256)
    if a.build:
        base_image = a.base_image or BASE_IMAGE
        if base_image:
            from projects import IMAGE_NAME
            if not IMAGE_NAME.fullmatch(base_image):
                raise ValueError("Invalid local base image name")
        flags = [] if base_image is None else ["--build-arg", "DOT_BASE_IMAGE=" + base_image]
        sp.run(["docker", "build", "--target", "base", *flags, "-t", image, str(ROOT)], check=True)
    image_info = sp.run(["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image],
                        capture_output=True, text=True, timeout=15)
    if image_info.returncode or image_info.stdout.strip() != f"linux/{arch}":
        print("Matching image missing. Use setup --build or --image-url and --sha256, or tag a verified local image.")
        return 1
    print("Docker and native image: ready")
    if a.smoke:
        cmd = [sys.executable, "-I", "-B", str(ROOT / "smoke.py")]
        if os.getuid() != 0:
            cmd = ["sudo", "--", "env", "DOT_SANDBOX_IMAGE=" + image, *cmd]
        return sp.run(cmd, check=False).returncode
    return 0
