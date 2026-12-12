"""Per-launch locks and a small journal for label-scoped crash recovery."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import time

from core import atomic_json, bounded_read, locked, name, private


def state_for(base, session):
    return base if session is None else private(private(base / "sessions") / name(session))


from contextlib import contextmanager


@contextmanager
def tunnel_guard(base, tunnel, *, owner=None):
    key = hashlib.sha256(tunnel.encode("ascii")).hexdigest()
    directory = private(base / "tunnel-locks")
    with locked(directory / key, wait=False):
        if owner is not None:
            marker = directory / (key + ".json")
            try:
                current = json.loads(bounded_read(marker, 8192, owner=os.getuid(), private_file=True))
            except FileNotFoundError:
                atomic_json(marker, str(owner))
            else:
                if current != str(owner):
                    raise ValueError("This tunnel belongs to a different local session")
        yield


def proc_identity(pid, profile):
    try:
        proc = Path("/proc") / str(pid)
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        args = (proc / "cmdline").read_bytes().split(b"\0")
        if (os.getpgid(pid) != pid or b"--profile-dir" not in args or os.fsencode(profile) not in args
                or fields[0] == "Z"):
            return None
        return fields[19]
    except (OSError, ValueError, IndexError):
        return None


def journal(state, label, directory, pid=None):
    if not re.fullmatch(r"run-[a-zA-Z0-9_]+", label):
        raise ValueError("Invalid generated session label")
    atomic_json(state / "active.json", {"label": label, "profile": str(directory), "pid": pid,
                                      "start": proc_identity(pid, directory) if pid else None})


def recover(state, remove):
    path = state / "active.json"
    try:
        item = json.loads(bounded_read(path, 8192, owner=os.getuid(), private_file=True))
    except FileNotFoundError:
        return
    label, pid = item["label"], item["pid"]
    profile = state / label
    if (str(profile) != item["profile"] or not re.fullmatch(r"run-[a-zA-Z0-9_]+", label)
            or (pid is not None and (type(pid) is not int or pid < 2))):
        raise ValueError("Unsafe session recovery record")
    start = item["start"]
    if pid and start is not None and proc_identity(pid, profile) == start:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(25):
            if proc_identity(pid, profile) != start:
                break
            time.sleep(.1)
        if proc_identity(pid, profile) == start:
            os.killpg(pid, signal.SIGKILL)
    remove(label)
    path.unlink(missing_ok=True)
    if profile.is_dir() and not profile.is_symlink():
        import shutil
        shutil.rmtree(profile)

def operator_uid():
    uid = os.environ.get("SUDO_UID", "")
    return int(uid) if os.getuid() == 0 and uid.isascii() and uid.isdigit() else os.getuid()


def metrics_file(session=None):
    """Locate a private relay receipt, including from the invoking sudo operator."""
    import pwd
    uid = operator_uid()
    config = os.environ.get("XDG_CONFIG_HOME") if uid == os.getuid() else None
    if not config:
        try:
            home = Path(pwd.getpwuid(uid).pw_dir)
        except KeyError:
            if uid != os.getuid():
                raise ValueError("The invoking sudo operator has no local account") from None
            home = Path.home()
        config = home / ".config"
    base = Path(config) / "dot-sandbox"
    if not base.is_absolute():
        raise ValueError("XDG_CONFIG_HOME must be absolute")
    roots = [base] + ([base / "sessions", base / "sessions" / name(session)] if session else [])
    for root in roots:
        info = root.lstat()
        import stat
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
            raise ValueError("MCP metrics directory is not private")
    path = roots[-1] / "metrics.json"
    value = json.loads(bounded_read(path, 8192, owner=uid, private_file=True))
    for key in ("mcp_context_bytes", "mcp_request_bytes"):
        if type(value.get(key)) is not int or value[key] < 0:
            raise ValueError("Malformed MCP metrics receipt")
    return path, value


def metrics_main(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="dot-sandbox metrics")
    parser.add_argument("--session")
    parser.add_argument("--path", action="store_true", help="print the receipt path, not its contents")
    args = parser.parse_args(argv)
    path, value = metrics_file(args.session)
    print(path if args.path else json.dumps(value, indent=2))
    return 0
