"""Conservative source preflight and export scope checks."""
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess as sp
import sys
import tempfile

if sys.platform == "win32":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from windows.posix_compat import install as _win_install
    _win_install()

SIGNATURES = (
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,}|xox[bpors]-[A-Za-z0-9-]{18,}|AKIA[A-Z0-9]{16})\b",
    rb"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{24,}\b",
    rb"(?im)^[^\S\n]*(?:[A-Z0-9_]*(?:API[_-]?KEY|ACCESS[_-]?TOKEN|PASSWORD|CLIENT[_-]?SECRET|BOT[_-]?TOKEN))\s*[:=]\s*['" + b'"]' + rb"[A-Za-z0-9_+/=@.-]{12,}['" + b'"]',
    rb"://[^/\s:@]+:[^/\s@]+@[^/\s]+\b",
)
PATTERNS = tuple(re.compile(r) for r in SIGNATURES)
MAX_FILE = 16 * 1024 * 1024
MAX_TREE = 64 * 1024 * 1024
IGNORED = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache"}
DENIED = {".env", ".netrc", ".npmrc", ".pypirc", "credentials", "secrets", ".ssh", ".aws",
          "auth", "endpoint.private", "id_rsa", "id_dsa", "id_ed25519", "id_ecdsa", "wallet.dat",
          "cookies", "cookies.txt", "cookies.json", "credentials.json", "secrets.json", "tdata"}
SUFFIXES = {".pem", ".key", ".sqlite", ".sqlite3", ".db", ".pfx", ".p12", ".session", ".secret",
            ".token", ".keystore", ".jks", ".kdbx", ".session-journal", ".session-wal", ".session-shm"}

# Keep the original signatures (also used by the standalone review container).
_RULES: list[tuple[str, re.Pattern[bytes]]] = list(zip(
    ("private key", "provider token", "API key", "credential", "connection string"), PATTERNS, strict=True))
_RULES.extend((kind, re.compile(expr, re.I | re.M)) for kind, expr in (
    ("Telegram bot token", rb"(?<!\d)\d{6,12}:[\w-]{30,}"),
    ("Telegram session", rb"\b(?:1[\w-]{340,}|[\w-]{351,356})={0,2}(?![\w-])"),
    ("Telegram session", rb'''\bStringSession\(\s*["'][\w=-]{12,}'''),
    ("API key", rb"\b(?:AIza[\w-]{35}|sk_(?:live|test)_[\w-]{16,}|sk-[\w-]{24,}|ASIA[A-Z0-9]{16})"),
    ("OAuth token", rb"\b(?:ya29\.[\w.-]{12,}|1//[\w-]{20,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}|Bearer[ \t]+[\w+/=.-]{8,})"),
    ("cookie", rb'''\b(?:set-cookie|cookie)s?["']?[ \t]*:[ \t]*["']?[\w.-]+=[^;\s"']+'''),
    ("cookie", rb'''\bcookies?["']?\s*[:=]\s*\{\s*["'][^"'\n]+["']\s*:\s*["'][^"'\n]+'''),
    ("private key", rb"\b(?:openssh-key-v1|BEGIN PGP PRIVATE KEY BLOCK|PuTTY-User-Key-File-)"),
    ("wallet key", rb"(?-i:\b(?:[KL][1-9A-HJ-NP-Za-km-z]{51}|5[HJK][1-9A-HJ-NP-Za-km-z]{49}|xprv[1-9A-HJ-NP-Za-km-z]{100,})\b)|\b0x[a-f0-9]{64}\b|^[ \t]*[a-f0-9]{64}[ \t]*\r?$"),
    ("seed phrase", rb'''\b(?:seed|recovery|mnemonic|backup)[ _-]*+(?:phrase|words)?["']?[ \t]*[:=][ \t\r\n]*["']?(?:[a-z]{2,12}[ \t\r\n]+){11}[a-z]{2,12}\b'''),
    ("seed phrase", rb'''^[ \t]*["']?(?:[a-z]{2,8}[ \t]+){11}(?:(?:[a-z]{2,8}[ \t]+){3}){0,4}[a-z]{2,8}["']?[ \t]*\r?$'''),
    ("connection string", rb"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|mssql)(?:\+\w+)?://[^\s/@:]*:[^\s@]+@"),
))

_LITERAL = (rb'''["']?[ \t]*[:=](?!=)[ \t]*(?:[rubf]{0,2}["'](?!\$)[^"'\r\n]+["']|'''
            rb'''(?!(?:none|null|true|false|undefined|string|str)\b|process\.env\.[a-z_]\w*\b)'''
            rb'''[\w+/=@!%:.-]{3,}(?=$|[\s,;#}\]]))''')
_RULES.extend((kind, re.compile(rb"\b[\w-]{0,64}" + name + _LITERAL, re.I | re.M))
              for kind, name in (
    ("password", rb"(?:password|passwd|pwd)"),
    ("Telegram session", rb"(?:string[_-]?session|session[_-]?string|telegram[_-]?session|session[_-]?key|api[_-]?hash)"),
    ("wallet key", rb"(?:private[_-]?key|wallet[_-]?key|mnemonic|seed[_-]?phrase)"),
    ("cookie", rb"(?:cookie|sessionid)"),
    ("credential", rb"(?:api[_-]?key|token|secret|access[_-]?key)"),
))
_RULE_COUNT = len(_RULES)


def excluded(name):
    """One rule for every component, not only the basename."""
    for part in name.casefold().split('/'):
        if (part.startswith('.') or part in DENIED | IGNORED or PurePosixPath(part).suffix in SUFFIXES
                or part.startswith(('credentials.', 'secrets.', 'id_rsa.', 'id_ed25519.'))
                or '.session.' in part):
            return True
    return False


def findings(data):
    """Bounded (line, type) metadata only. An incomplete scan is an error."""
    if type(data) is not bytes:
        raise ValueError("Preflight requires bytes")
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds the preflight limit")
    if re.search(rb'[\x00-\x08\x0b\x0e-\x1f\x7f]', data):
        raise ValueError("Opaque data cannot be safely shared by this preflight")
    try:
        data.decode("utf-8")
    except UnicodeError:
        raise ValueError("Only UTF-8 source can pass the content preflight") from None
    if len(_RULES) != _RULE_COUNT:
        raise ValueError("Mandatory preflight unavailable")
    hits = set()
    for kind, rule in _RULES:
        start, line = 0, 1
        for match in rule.finditer(data):
            pos = match.start()
            line += data.count(b'\n', start, pos)
            start = pos
            hits.add((line, kind))
            if len(hits) >= 64:
                return tuple(sorted(hits))
    return tuple(sorted(hits))


def scan(data, *, path=None):
    hits = findings(data)
    if type(hits) is not tuple:
        raise ValueError('Mandatory preflight unavailable')
    if hits:
        line, kind = hits[0]
        location = "selected content"
        if path is not None and not findings(str(path).encode()):
            location = ascii(str(path))
        raise ValueError(f"Secret preflight refused {location}:{line} ({kind}); inspect it locally")


def scan_file(name, data):
    name = str(name)
    if excluded(name) or not name.isprintable() or '\\' in name:
        raise ValueError('Excluded preflight path')
    scan(name.encode())
    scan(data, path=name)
    if name.casefold().endswith(('.diff', '.patch')) or data.startswith(b'diff --git '):
        patch_scan(data)


def patch_scan(patch):
    """Scan both the wire form and payload lines without Git hunk markers."""
    scan(patch, path="changes.patch")
    if patch.count(b'\n') + patch.count(b'\r') > 250000:
        raise ValueError("Patch exceeds the preflight limit")
    lines = patch.splitlines()
    in_hunk = False
    for line in lines:
        if line.startswith((b'GIT binary patch', b'Binary files ', b'rename ', b'copy ',
                            b'new file mode 120', b'new file mode 160', b'new mode 120', b'new mode 160')):
            raise ValueError("Unsupported patch content")
        if line.startswith(b'diff --git '):
            in_hunk = False
            # A name can contain ' b/', so compare equal halves instead of splitting on it.
            pair = line[13:]
            name = pair[:max(0, len(pair) - 3) // 2]
            if line[11:] != b'a/' + name + b' b/' + name:
                raise ValueError("Unsafe patch paths")
            _patch_path(name)
        elif line.startswith(b'@@ '):
            in_hunk = True
        elif line.startswith((b'--- ', b'+++ ')) and (not in_hunk or line[4:6] in (b'a/', b'b/')):
            raw = line[4:].split(b'\t', 1)[0]
            if raw != b'/dev/null':
                _patch_path(raw[2:] if raw.startswith((b'a/', b'b/')) else raw)
    for markers in ((b'+', b'-', b' '), (b'+', b' '), (b'-', b' ')):
        scan(b'\n'.join(line[1:] for line in lines if line.startswith(markers)), path="patch payload")


def _patch_path(raw):
    name = raw.decode('utf-8')
    if (not name or name.startswith(('/', '"')) or '\\' in name or not name.isprintable()
            or PurePosixPath(name).as_posix() != name or excluded(name)):
        raise ValueError("Excluded patch path")
    scan(raw)


def unreadable_workspace(_error):
    raise ValueError("Cannot inspect the disposable workspace. Stop its editor and have the trusted operator restore read/traverse permission on the copy, or prepare a fresh task.") from None


def read_member(root, name, *, anchor_fd=None):
    """Bounded regular file, anchored at each directory; never follow aliases."""
    if anchor_fd is None:
        root = root.absolute()
        parents = root.parts[1:]
    else:
        if root.is_absolute():
            raise ValueError('Expected a relative directory under the pinned descriptor')
        parents = root.parts
    parts = name.split('/')
    if '..' in root.parts or any(p in ('', '.', '..') for p in parts):
        raise ValueError('Invalid member path')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root.anchor, flags) if anchor_fd is None else os.dup(anchor_fd)
    try:
        for part in (*parents, *parts[:-1]):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, 'rb') as stream:
            before = os.fstat(leaf)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_FILE:
                raise ValueError('Unsafe or oversized member')
            data = stream.read(MAX_FILE + 1)
            after = os.fstat(leaf)
            if (before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns
                    or len(data) != before.st_size):
                raise ValueError('File changed during preflight')
            return data, bool(before.st_mode & 0o111), (before.st_dev, before.st_ino, before.st_ctime_ns)
    finally:
        os.close(fd)


def workspace(root):
    """Scan all reachable file content (including ignored files); fail on links."""
    try:
        return _workspace(root)
    except PermissionError as exc:
        unreadable_workspace(exc)


def _workspace(root):
    if not stat.S_ISDIR(root.lstat().st_mode) or root.absolute() != root.resolve(strict=True):
        raise ValueError("Unsafe workspace root")
    total = 0
    for parent, directories, files in os.walk(root, followlinks=False, onerror=unreadable_workspace):
        for entry in directories + files:
            path = type(root)(parent) / entry
            if path == root / ".git":
                s = path.lstat()
                if not stat.S_ISDIR(s.st_mode) or path.is_symlink():
                    raise ValueError("Unsafe workspace Git metadata")
                continue
            if excluded(entry):
                raise ValueError("Workspace contains excluded paths; remove them before connecting")
            scan(os.fsencode(entry))
            s = path.lstat()
            if stat.S_ISDIR(s.st_mode):
                continue
            if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > MAX_FILE:
                raise ValueError("Workspace contains unsafe content")
            name = path.relative_to(root).as_posix()
            content, _, identity = read_member(root, name)
            if identity != (s.st_dev, s.st_ino, s.st_ctime_ns):
                raise ValueError("Workspace changed during preflight")
            total += len(content)
            if total > MAX_TREE:
                raise ValueError("Workspace exceeds the preflight limit")
            scan_file(name, content)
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
                meta, _, _ = read_member(git_dir, relative)
                # The mutable index is binary; actual staged blobs are scanned below.
                if relative == "index":
                    if len(meta) > MAX_FILE:
                        raise ValueError("Workspace Git index too large")
                else:
                    scan(meta, path='.git/' + relative)
    # Never load the disposable checkout's Git config or run its hooks.
    with tempfile.TemporaryDirectory(prefix="dot-preflight-") as directory:
        env = {'PATH': os.defpath, 'HOME': directory, 'LANG': 'C', 'GIT_ALLOW_PROTOCOL': '',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_NO_LAZY_FETCH': '1'}
        sp.run(["git", "init", "--bare", "--quiet", "--template=", directory],
               env=env, capture_output=True, check=True, timeout=10)
        env["GIT_OBJECT_DIRECTORY"] = str(git_dir.absolute() / "objects")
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
            if kind not in {b"blob", b"commit", b"tag", b"tree"}:
                raise ValueError('Unsupported Git object')
            size = int(size)
            remaining -= size
            if size > MAX_FILE or remaining < 0:
                raise ValueError("Git history exceeds the preflight limit")
            data = sp.run([*git, kind.decode("ascii"), oid.decode("ascii")], env=env, capture_output=True,
                          check=True, timeout=12).stdout
            if size != len(data):
                raise ValueError("Workspace Git object changed during preflight")
            if kind == b'tree':
                _scan_tree(data, len(oid) // 2)
            else:
                scan(data, path='Git ' + kind.decode('ascii'))


def _scan_tree(data, width):
    # Raw Git tree entries are <mode> SP <basename> NUL <binary object id>.
    pos = 0
    while pos < len(data):
        end = data.find(b'\0', pos)
        if end == -1 or end + 1 + width > len(data) or width not in (20, 32):
            raise ValueError('Invalid Git tree')
        mode, _, name = data[pos:end].partition(b' ')
        if (mode not in (b'40000', b'100644', b'100755') or not name or b'/' in name
                or excluded(os.fsdecode(name))):
            raise ValueError('Excluded Git tree member')
        scan(name)
        pos = end + 1 + width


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
                or excluded(path)
                or p.parts[0].lower() in {"output", "task.md"} or p.suffix.lower() in SUFFIXES
                or not allowed(path, editable if path in baseline else new)):
            raise ValueError("Patch is outside the task's edit/create scopes")
        changed.add(path)
    if not changed:
        raise ValueError("Patch did not describe any scoped file")
