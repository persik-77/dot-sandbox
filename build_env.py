"""Build a project dependency image from a bounded lock and explicit local wheels only."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile

from core import bounded_read
from projects import IMAGE_NAME

ENTRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9][A-Za-z0-9_.+!-]*(?:\s+--hash=sha256:[a-f0-9]{64})+\Z")
WHEEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.whl\Z")


def validated_lock(data):
    lines = [line.strip() for line in data.decode("ascii").splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    if not lines or len(lines) > 200 or any(not ENTRY.fullmatch(line) for line in lines):
        raise ValueError("Lock needs one exact distribution==version with SHA-256 hashes per line")
    return ("\n".join(lines) + "\n").encode()


def main(argv):
    p = argparse.ArgumentParser(prog="dot-sandbox build-env")
    p.add_argument("--lock", required=True, type=Path)
    p.add_argument("--wheel", action="append", required=True, type=Path)
    p.add_argument("--base", default="dot-sandbox:local")
    p.add_argument("--image", required=True)
    a = p.parse_args(argv)
    if not IMAGE_NAME.fullmatch(a.base) or not IMAGE_NAME.fullmatch(a.image) or "@" in a.image:
        raise ValueError("Pass valid local Docker image names")
    if len(a.wheel) > 200 or len({w.name for w in a.wheel}) != len(a.wheel):
        raise ValueError("Use at most 200 distinct explicit wheels")
    lock = validated_lock(bounded_read(a.lock, 128 * 1024))
    sp.run(["docker", "image", "inspect", a.base], stdout=sp.DEVNULL, check=True, timeout=15)
    with tempfile.TemporaryDirectory(prefix="dot-deps-") as tmp:
        root = Path(tmp)
        (root / "wheels").mkdir()
        total = 0
        for wheel in a.wheel:
            if not WHEEL.fullmatch(wheel.name):
                raise ValueError("Dependency context accepts wheel files only")
            data = bounded_read(wheel, 64 * 1024 * 1024)
            total += len(data)
            if total > 256 * 1024 * 1024:
                raise ValueError("Wheels exceed the build-context limit")
            (root / "wheels" / wheel.name).write_bytes(data)
        (root / "lock").write_bytes(lock)
        (root / "Dockerfile").write_text(
            "ARG BASE\nFROM $BASE\nUSER root\nCOPY lock /tmp/dot-lock\nCOPY wheels /tmp/dot-wheels\n"
            "RUN python -m pip --isolated install --disable-pip-version-check --no-cache-dir "
            "--no-index --only-binary=:all: --no-deps --require-hashes "
            "--find-links=/tmp/dot-wheels -r /tmp/dot-lock && rm -rf /tmp/dot-lock /tmp/dot-wheels\nUSER 65532:65532\n"
        )
        opts = dict(os.environ, DOCKER_BUILDKIT="1")
        sp.run(["docker", "build", "--network=none", "--pull=false", "--build-arg", "BASE=" + a.base,
                "-t", a.image, str(root)], env=opts, check=True)
    return 0
