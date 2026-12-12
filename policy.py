"""Conservative source preflight and export scope checks."""
import os
from pathlib import PurePosixPath
import re
import stat
import subprocess as sp
import tempfile

SIGNATURES = (
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,}|xox[bpors]-[A-Za-z0-9-]{18,}|AKIA[A-Z0-9]{16})\b",
    rb"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{24,}\b",
    rb"(?im)^\s*(?:[A-Z0-9_]*(?:API[_-]?KEY|ACCESS[_-]?TOKEN|PASSWORD|CLIENT[_-]?SECRET|BOT[_-]?TOKEN))\s*[:=]\s*['" + b'"]' + rb"[A-Za-z0-9_+/=@.-]{12,}['" + b'"]',
    rb"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s@]+@[^/\s]+\b",
)
PATTERNS = tuple(re.compile(r) for r in SIGNATURES)
MAX_FILE = 16 * 1024 * 1024
MAX_TREE = 64 * 1024 * 1024
IGNORED = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache"}
DENIED = {".env", ".netrc", ".npmrc", ".pypirc", "credentials", "secrets", ".ssh", ".aws"}
SUFFIXES = {".pem", ".key", ".sqlite", ".sqlite3", ".db", ".pfx", ".p12", ".session", ".secret"}


def scan(data):
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds the preflight limit")
    if any(p.search(data) for p in PATTERNS):
        raise ValueError("Secret preflight refused selected content; inspect it locally")
    if b"\x00" in data:
        raise ValueError("Opaque data cannot be safely shared by this preflight")
    try:
        data.decode("utf-8")
    except UnicodeError:
        raise ValueError("Only UTF-8 source can pass the content preflight") from None


def patch_scan(patch):
    """Scan both the wire form and payload lines without Git hunk markers."""
    scan(patch)
    scan(b"\n".join(line[1:] for line in patch.splitlines() if line.startswith((b"+", b"-", b" "))))


def unreadable_workspace(_error):
    raise ValueError("Cannot inspect the disposable workspace. Stop its editor and have the trusted operator restore read/traverse permission on the copy, or prepare a fresh task.") from None


def workspace(root):
    """Scan all reachable file content (including ignored files); fail on links."""
    try:
        return _workspace(root)
    except PermissionError as exc:
        unreadable_workspace(exc)


def _workspace(root):
    total = 0
    for parent, directories, files in os.walk(root, followlinks=False, onerror=unreadable_workspace):
        for entry in directories + files:
            path = type(root)(parent) / entry
            if path == root / ".git":
                s = path.lstat()
                if not stat.S_ISDIR(s.st_mode) or path.is_symlink():
                    raise ValueError("Unsafe workspace Git metadata")
                continue
            if entry.casefold().startswith(".env") or entry.casefold() in DENIED | IGNORED or path.suffix.casefold() in SUFFIXES:
                raise ValueError("Workspace contains excluded paths; remove them before connecting")
            s = path.lstat()
            if stat.S_ISDIR(s.st_mode):
                continue
            if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > MAX_FILE:
                raise ValueError("Workspace contains unsafe content")
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                actual = os.fstat(f.fileno())
                if (actual.st_dev, actual.st_ino) != (s.st_dev, s.st_ino):
                    raise ValueError("Workspace changed during preflight")
                content = f.read(MAX_FILE + 1)
            total += len(content)
            if total > MAX_TREE:
                raise ValueError("Workspace exceeds the preflight limit")
            scan(content)
        if parent == str(root) and ".git" in directories:
            directories.remove(".git")
    git_objects(root, MAX_TREE - total)


def git_objects(root, remaining):
    git_dir = root / ".git"
    if not git_dir.exists():
        return
    for parent, dirs, files in os.walk(git_dir, followlinks=False, onerror=unreadable_workspace):
        for entry in dirs + files:
            path = type(root)(parent) / entry
            info = path.lstat()
            relative = path.relative_to(git_dir).as_posix()
            if (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
                    or stat.S_ISREG(info.st_mode) and info.st_nlink != 1
                    or relative in {"objects/info/alternates", "objects/info/http-alternates", "commondir", "gitdir"}
                    or path.suffix == ".promisor"):
                raise ValueError("Unsafe workspace Git metadata")
            if stat.S_ISREG(info.st_mode) and not os.access(path, os.R_OK):
                unreadable_workspace(None)
            if stat.S_ISREG(info.st_mode) and not relative.startswith("objects/"):
                with path.open("rb") as stream:
                    meta = stream.read(MAX_FILE + 1)
                # The mutable index is binary; actual staged blobs are scanned below.
                if relative == "index":
                    if len(meta) > MAX_FILE:
                        raise ValueError("Workspace Git index too large")
                else:
                    scan(meta)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH="1")
    # Never load the disposable checkout's Git config or run its hooks.
    with tempfile.TemporaryDirectory(prefix="dot-preflight-") as directory:
        sp.run(["git", "init", "--bare", "--quiet", "--template=", directory],
               env=env, capture_output=True, check=True, timeout=10)
        env["GIT_OBJECT_DIRECTORY"] = str(git_dir / "objects")
        git = ["git", "--no-replace-objects", "--git-dir", directory, "cat-file"]
        with sp.Popen([*git, "--batch-all-objects", "--batch-check"], env=env,
                      stdout=sp.PIPE, stderr=sp.DEVNULL) as child:
            report = child.stdout.read(1024 * 1024 + 1)
            if len(report) > 1024 * 1024:
                child.kill()
                raise ValueError("Git history exceeds the preflight limit")
            if child.wait(timeout=15):
                raise ValueError("Workspace Git object inventory failed")
        for line in report.splitlines():
            oid, kind, size = line.split()
            if kind not in {b"blob", b"commit", b"tag"}:
                continue
            size = int(size)
            remaining -= size
            if size > MAX_FILE or remaining < 0:
                raise ValueError("Git history exceeds the preflight limit")
            data = sp.run([*git, kind.decode("ascii"), oid.decode("ascii")], env=env, capture_output=True,
                          check=True, timeout=12).stdout
            if size != len(data):
                raise ValueError("Workspace Git object changed during preflight")
            scan(data)


def allowed(path, rules):
    return any(path == r.rstrip("/") or (r.endswith("/") and path.startswith(r)) for r in rules)


def scope_patch(patch, baseline, editable, new, *, cwd):
    """Parse numeric patch metadata via Git (NUL delimited, no rename aliases)."""
    if not patch:
        return
    if any(line.startswith((b"rename ", b"copy ", b"new file mode 120", b"new file mode 160",
                            b"old mode 120", b"new mode 120", b"new mode 160", b"GIT binary patch"))
           for line in patch.splitlines()):
        raise ValueError("Scoped export refuses renames, special files, and binary changes")
    # Ignore the supplied working directory and caller environment: Git apply
    # otherwise filters paths by its discovered repo/cwd prefix.
    with tempfile.TemporaryDirectory(prefix="dot-patch-metadata-") as directory:
        env = {"PATH": os.defpath, "HOME": directory, "LANG": "C",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_ALLOW_PROTOCOL": ""}
        sp.run(["git", "init", "--quiet", "--template=", directory], env=env, cwd=directory,
               capture_output=True, check=True, timeout=10)
        result = sp.run(["git", "--no-replace-objects", "--git-dir", directory + "/.git",
                         "--work-tree", directory, "apply", "--numstat", "-z", "-"],
                        cwd=directory, env=env, input=patch, capture_output=True, check=True, timeout=15)
    changed = set()
    for entry in result.stdout.split(b"\0")[:-1]:
        fields = entry.split(b"\t", 2)
        if len(fields) != 3 or not all(n.isdigit() for n in fields[:2]):
            raise ValueError("Unrecognized patch path")
        path = fields[2].decode("utf-8")
        p = PurePosixPath(path)
        if (not path or path in changed or p.is_absolute() or p.as_posix() != path
                or chr(92) in path or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
                or any(x.startswith(".") or x.casefold() in DENIED | IGNORED for x in p.parts)
                or p.parts[0].lower() in {"output", "task.md"} or p.suffix.lower() in SUFFIXES
                or not allowed(path, editable if path in baseline else new)):
            raise ValueError("Patch is outside the task's edit/create scopes")
        changed.add(path)
    if not changed:
        raise ValueError("Patch did not describe any scoped file")
