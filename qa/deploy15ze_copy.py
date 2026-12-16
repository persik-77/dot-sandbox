"""Read-only inventory + RAM-only rehearsals. Never a release or install gate.

Run this reviewed helper externally under Python 3.11+ on Linux (-I -B -S).
One frozen checkout plus optional additions-only overlays. No shell, child
process, real prefix, package activation, keys, candidate imports or live I/O.
Historical mismatch is reported separately from the outcome of the rehearsal.
"""
import argparse
import ast
import builtins
from contextlib import contextmanager, nullcontext, redirect_stdout
import hashlib
import importlib.machinery
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import sqlite3
import stat
import sys
from types import SimpleNamespace


# Safety allowlist for the three source fragments exercised here, NOT release pins.
SOURCES = {
    "install46.sh": "c576ca725ec17564ad43d8a27356b89b81acb52e5b8762323e15391c6d6bbebe",
    "updater.py": "79326e35a9af5e00bcf4d4125582a2dab0013f7a6861992575fa0e7e709121af",
    "environments.py": "3e4861ea0cc950d3048518157138709cba214d5ced76d2aef211194034c33111",
}
HISTORY = "docs/autopilot/sha-history/"
DRIVER = "tests/run_j4_5_all.py"
ROOT = PurePosixPath("/fixture/operator's checkout")
BIN = ROOT.parent / "private bin"
TARGET = BIN / "dot-sandbox"
USER = 1234


def require(value, message):
    if not value:
        raise ValueError(message)


def deny_effects(event, args):
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT |
                                     os.O_TRUNC | os.O_APPEND):
        raise RuntimeError("real write prohibited")
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.fork",
                         "os.posix_spawn", "os.system", "os.mkdir", "os.remove",
                         "os.rename", "os.link", "os.symlink", "os.chmod", "os.rmdir")):
        raise RuntimeError("unexpected external action: " + event)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root):
    # Frozen inputs only, not a way to snapshot an actively changing checkout.
    root = root.absolute()
    require(root.resolve(strict=True) == root and root.is_dir(), "indirect input")
    result, stack = {}, [root]
    while stack:
        for path in stack.pop().iterdir():
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                stack.append(path)
                continue
            name = path.relative_to(root).as_posix()
            require(name.isprintable() and stat.S_ISREG(st.st_mode) and st.st_nlink == 1
                    and st.st_size <= 16 * 1024**2, "unsafe input: " + repr(name))
            data = path.read_bytes()
            after = path.lstat()
            require(all(getattr(st, n) == getattr(after, n)
                    for n in ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
                              "st_mtime_ns", "st_ctime_ns")), "file drift")
            require(len(data) == st.st_size, "short input")
            result[name] = data
    require(result, "empty input")
    return result


def literal(data, key):
    rows = [n for n in ast.parse(data).body if isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", None) == key]
    require(len(rows) == 1, "ambiguous " + key)
    return ast.literal_eval(rows[0].value)


def manifest(sums):
    return "".join(f"{sums[n]}  {n}\n" for n in sorted(sums)).encode()


def history(raw):
    rows = [line.split("  ", 1) for line in raw.decode().splitlines()]
    result = {name: h for h, name in rows}
    require(len(rows) == len(result) and manifest(result) == raw, "bad history")
    return result


def inventory(tree):
    hashes = {n: sha(v) for n, v in tree.items()}
    for n, digest in SOURCES.items():
        require(hashes[n] == digest, "requires independent code review: " + n)
    driver = tree[DRIVER]
    fields = tree[HISTORY + "j4-input.paths"]
    require(sha(fields) == literal(driver, "PATHS"), "J4 path list changed")
    old = set(fields.decode().splitlines())
    require(len(old) == 256, "wrong historical path count")
    new = {n for n in tree if n != DRIVER and
           not re.fullmatch(r"tests/test_j4_[1-6]_[a-zA-Z0-9_]+\.py", n)}
    controls = history(tree[HISTORY + "j4-controls.sha256"])
    protected = sorted(n for n in old if n.startswith("tests/"))
    require(len(protected) == 110 and len(controls) == 113, "incomplete controls")
    require(all(hashes.get(n) == h for n, h in controls.items()), "J4 control change")
    projection = "".join(f"{n[6:]}\t{hashes[n]}\n" for n in protected).encode()
    require(sha(projection) == literal(driver, "PROTECTED"), "J4 protected change")
    require(sha(manifest(controls)) == literal(tree["tests/test_j4_3_integrity.py"],
                                               "ANCHOR"), "J4 anchor change")
    pins = literal(tree["tests/review46_6_snapshot.py"], "PINS")
    require(len(pins) == 31 and pins == history(tree[HISTORY + "review46.sha256"])
            and pins["install46.sh"] == literal(tree["tests/review46_2_cycle.py"], "PIN"),
            "historical references disagree")
    mismatch = sorted(n for n, h in pins.items() if h != hashes.get(n))
    former = history(tree[HISTORY + "checkout15w.sha256"])
    require(len(former) == 319, "incomplete checkout15w manifest")
    return dict(files=len(tree), measured_sha256=sha(manifest(hashes)),
                j4_projected=len(new),
                j4_projected_sha256=sha("".join(n + "\n" for n in sorted(new)).encode()),
                j4_removed=sorted(old-new), j4_added=sorted(new-old),
                j4_historical_controls=len(controls), j4_historical_protected=len(protected),
                review46_mismatch=mismatch, review46_matched=len(pins)-len(mismatch),
                checkout15w_missing=sorted(former.keys()-tree.keys()),
                checkout15w_added=sorted(tree.keys()-former.keys()),
                checkout15w_changed=sorted(n for n in former.keys() & tree.keys()
                                          if hashes[n] != former[n]))


def definitions(source, kind, imports, scope, names=None):
    """Compile selected, byte-checked definitions, never a module entry point."""
    def local_import(name, *args):
        return imports[name]  # No fallback to candidate or host code.

    scope["__builtins__"] = dict(vars(builtins), __import__=local_import, open=None)
    module = ast.parse(source, filename=kind)
    module.body = [n for n in module.body if isinstance(n, (ast.Assign, ast.FunctionDef))
                   and (names is None or (n.name if isinstance(n, ast.FunctionDef)
                        else getattr(n.targets[0], "id", None)) in names)]
    exec(compile(module, kind, "exec"), scope)
    return scope


class MemoryOS:
    """Descriptors are virtual path handles. An unsupported operation is fatal."""
    def __init__(self, tree):
        for flag in ("O_DIRECTORY", "O_PATH", "O_NOFOLLOW", "O_RDONLY", "O_NONBLOCK",
                     "O_CREAT", "O_EXCL", "O_WRONLY", "R_OK", "fsencode"):
            setattr(self, flag, getattr(os, flag))
        self.files = {ROOT / n: v for n, v in tree.items()}
        self.files[ROOT.parent / "old" / "dot-sandbox"] = b"previous deployment"
        self.files[ROOT.parent / "state" / "tasks"] = b"keep original state"
        self.dirs = {BIN} | {d for p in self.files for d in p.parents}
        self.modes, self.events = {}, []
        self.prefix_mode, self.uid, self.busy = 0o700, USER, False
        self.getuid = self.geteuid = lambda: self.uid
        self.getgid = self.getegid = lambda: USER
        self.urandom = lambda n: bytes(n)
        self.close = lambda fd: None
        self.dup = lambda fd: fd

    def flock(self, fd, flags):
        require(fd in self.dirs and flags == 6, "wrong lock")
        if self.busy:
            raise BlockingIOError

    def fstat(self, path):
        if path not in self.files and path not in self.dirs:
            raise FileNotFoundError
        mode = self.prefix_mode if path == BIN else self.modes.get(path, 0o700)
        kind = stat.S_IFDIR if path in self.dirs else stat.S_IFREG
        return SimpleNamespace(st_mode=kind | mode, st_uid=USER, st_gid=USER, st_nlink=1,
                               st_size=len(self.files.get(path, b"")), st_ino=hash(path),
                               st_dev=1, st_mtime_ns=1, st_ctime_ns=1)

    def stat(self, name, *, dir_fd, follow_symlinks):
        require(not follow_symlinks, "followed link")
        return self.fstat(dir_fd / name)

    def access(self, name, flag, **kw):
        return bool(self.stat(name, **kw).st_mode & 0o400)

    def open(self, name, flags, mode=None, *, dir_fd=None):
        path = PurePosixPath(name) if dir_fd is None else dir_fd / name
        require(flags & os.O_NOFOLLOW, "followed link")
        if flags & os.O_CREAT:
            require(path.parent == BIN and path not in self.files and path not in self.dirs
                    and flags & os.O_EXCL and mode == 0o600, "unsafe creation")
            self.files[path], self.modes[path] = b"", mode
            self.events.append(("create", path))
        elif flags & os.O_DIRECTORY:
            if path not in self.dirs:
                raise FileNotFoundError
        else:
            require(path == TARGET and path in self.files, "unexpected read")
        return path

    @contextmanager
    def fdopen(self, path, mode):
        with BytesIO(self.files[path]) as stream:
            stream.fileno = lambda: path
            yield stream
            if mode == "wb":
                self.files[path] = stream.getvalue()

    def fchmod(self, path, mode):
        require(path in self.modes and mode == 0o700, "unsafe chmod")
        self.modes[path] = mode

    def fsync(self, path):
        self.events.append(("sync", path))

    def link(self, name, dest, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        src, dst = src_dir_fd / name, dst_dir_fd / dest
        require(not follow_symlinks and dst == TARGET and dst not in self.files,
                "unexpected publish")
        self.files[dst], self.modes[dst] = self.files[src], self.modes[src]
        self.events.append(("link", dst))

    def unlink(self, name, *, dir_fd):
        path = dir_fd / name
        require(path in self.modes and dir_fd == BIN, "unexpected removal")
        del self.files[path], self.modes[path]
        self.events.append(("unlink", path))


class VirtualPath(PurePosixPath):
    def absolute(self):
        require(self.is_absolute(), "unexpected relative path")
        return self

    resolve = absolute


def launcher(tree):
    mem = MemoryOS(tree)
    runtime = SimpleNamespace(platform="linux", version_info=sys.version_info,
                              argv=["-", str(ROOT / "install46.sh")], stderr=StringIO())
    imports = {"sqlite3": sqlite3, "importlib.machinery": importlib.machinery,
               "importlib.util": importlib.util,
               "fcntl": SimpleNamespace(flock=mem.flock, LOCK_EX=2, LOCK_NB=4)}
    body = tree["install46.sh"].decode().split("<<'PY'\n", 1)[1].removesuffix("PY\n")
    app = definitions(body, "install46.sh", imports,
                      dict(os=mem, sys=runtime, Path=VirtualPath, shlex=shlex,
                           stat=stat, contextmanager=contextmanager))
    initial = mem.files.copy()
    checks = []

    def step(label, action="install", option="--apply", denied=None, prefix=BIN):
        prior = mem.files.copy(), mem.modes.copy(), list(mem.events)
        args = [action, "--prefix", str(prefix)] + ([option] if option else [])
        runtime.stderr = StringIO()
        with redirect_stdout(StringIO()) as out:
            try:
                code = app["main"](args)
            except SystemExit as exc:
                code = exc.code
        if denied:
            require(code == 1 and denied in runtime.stderr.getvalue(), label)
        else:
            require(code == 0 and not runtime.stderr.getvalue(), label)
            require(("Dry-run:" if option != "--apply" else "Done:") in out.getvalue(), label)
        if denied or option != "--apply":
            require(prior == (mem.files, mem.modes, mem.events), label + ": side effect")
        checks.append(label)

    step("default preview", option=None)
    step("explicit preview", option="--dry-run")
    mem.prefix_mode = 0o755
    step("unsafe prefix", denied="mode 0700")
    mem.prefix_mode = 0o700
    mem.busy = True
    step("busy prefix", denied="prefix is busy")
    mem.busy = False
    mem.uid = 0
    step("elevation", denied="without elevation")
    mem.uid = USER
    step("checkout overlap", denied="separate", prefix=ROOT)
    mem.files[ROOT / "autopilot.py"] = b"# shadow"
    step("shadow module", denied="conflicting")
    del mem.files[ROOT / "autopilot.py"]
    del mem.files[ROOT / "policy.py"]
    step("incomplete checkout", denied="missing or unsafe")
    mem.files[ROOT / "policy.py"] = tree["policy.py"]
    step("clean publish")
    payload = (b'#!/bin/sh\n# Dot Sandbox checkout launcher 46\nexec /bin/sh '
               + shlex.quote(str(ROOT / "dot-sandbox")).encode() + b' "$@"\n')
    require(mem.files == {**initial, TARGET: payload} and mem.modes == {TARGET: 0o700},
            "launcher content, mode or unrelated file drift")
    require([a for a, _ in mem.events] == ["create", "sync", "link", "unlink", "sync"]
            and mem.events[-1][1] == BIN, "launcher publication order")
    step("no overwrite", denied="already exists")
    mem.files[TARGET] = payload[:-1] + b"!"
    step("foreign same-length launcher", "uninstall", denied="launcher changed")
    mem.files[TARGET] = payload
    step("rollback preview", "uninstall", "--dry-run")
    step("launcher rollback", "uninstall")
    require(mem.files == initial and not mem.modes, "incomplete launcher rollback")
    step("clean reinstall")
    step("second rollback", "uninstall")
    require(mem.files == initial and not mem.modes, "reinstall changed other files")
    return checks


def selector(tree):
    """Core selector recovery is distinct from removing the checkout launcher."""
    recipes = definitions(tree["environments.py"], "environments.py", {}, {}, {"FILES"})
    imports = {"environments": SimpleNamespace(FILES=recipes["FILES"])}
    state = VirtualPath("/fixture/state")
    root = state / "versions"
    target = root / "active.json"
    old, new = root / "old", root / "new"
    data = {}

    class VersionPath(VirtualPath):
        def is_file(self):
            return self in data

    api = definitions(
        tree["updater.py"], "updater.py", imports,
        dict(argparse=argparse, hashlib=hashlib, json=json, re=re, Path=VersionPath,
             os=SimpleNamespace(getuid=lambda: USER), private=lambda p: p,
             state_root=lambda: state, locked=lambda p: nullcontext()),
        {"LIMIT", "SELECTOR_LIMIT", "core_files", "validate_tree", "json_object",
         "digest_string", "validate_selector", "activate", "checked", "selected", "main"})
    names = api["core_files"]()
    require(len(names) == 49, "unexpected Core scope")
    for version in (new, old):
        for name in names:
            data[version / name] = tree[name]
    # Two distinct virtual versions. Neither represents historical release bytes.
    data[new / "core.py"] += b"\n# distinct synthetic current version\n"

    def digest(version):
        table = {n: sha(data[version / n]) for n in names}
        return sha(json.dumps(table, sort_keys=True).encode())

    a, b = digest(new), digest(old)
    require(a != b, "ambiguous versions")
    before = dict(current=str(new), previous=str(old), hashes=dict(current=a, previous=b))
    after = dict(current=str(old), previous=str(new), hashes=dict(current=b, previous=a))
    fixture = dict(data)
    checks = []

    def exercise(label, selector, *, preview=False, drift=None, error=None):
        data.clear()
        data.update(fixture)
        data[target] = json.dumps(selector).encode()
        published = []
        reads = {}

        def read(path, size, **kwargs):
            require(path in data and len(data[path]) <= size, "unexpected read")
            reads[path] = reads.get(path, 0) + 1
            if path == target:
                require(kwargs == dict(owner=USER, private_file=True), "selector privacy")
                if drift == "selector" and reads[path] == 2:
                    return json.dumps(after).encode()
            if path == old / "core.py" and drift == "tree" and reads[path] == 2:
                return data[path] + b"\n# changed\n"
            return data[path]

        def publish(path, value):
            require(path == target, "publication outside selector")
            published.append(value)
            data[path] = json.dumps(value).encode()

        api.update(atomic_json=publish, bounded_read=read)
        with redirect_stdout(StringIO()):
            try:
                api["main"]("rollback", [] if preview else ["--apply"])
            except ValueError as exc:
                require(error and error in str(exc), label + ": " + str(exc))
            else:
                require(not error, "unexpected success: " + label)
        expected = [] if preview or error else [after]
        require(published == expected and json.loads(data.pop(target)) == (
                after if expected else selector) and data == fixture, label + ": state drift")
        if expected:
            require(reads[target] == 2 and all(reads[old / n] == 2 for n in names),
                    "missing target or selector recheck")
        checks.append(label)

    exercise("Core preview", before, preview=True)
    exercise("Core incomplete metadata", dict(before, hashes={}), error="Invalid installation")
    exercise("Core bad rollback hash", dict(before, hashes=dict(current=a, previous=a)),
             error="Installation has changed")
    exercise("Core target drift", before, drift="tree", error="Installation has changed")
    exercise("Core selector drift", before, drift="selector", error="selector changed")
    exercise("Core rollback", before)
    return checks


def main():
    require(sys.platform == "linux" and sys.version_info >= (3, 11)
            and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
            and not sys.flags.optimize, "requires Linux and Python 3.11+ -I -B -S")
    sys.addaudithook(deny_effects)
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, required=True)
    cli.add_argument("--overlay", type=Path, action="append", default=[])
    args = cli.parse_args()
    base = snapshot(args.checkout)
    tree = dict(base)
    before = inventory(base)
    additions, overlays = {}, {}
    for folder in args.overlay:
        patch = snapshot(folder)
        require(not tree.keys() & patch.keys(), "not additions-only")
        tree.update(patch)
        overlays[folder] = patch
        additions.update({n: sha(v) for n, v in patch.items()})
    require(not any(str(p) in tree for n in tree for p in PurePosixPath(n).parents),
            "path collision")
    measured = inventory(tree)
    print(json.dumps({"base": before, "additions": additions, "assembly_files": len(tree),
                      "assembly_measured_sha256": measured["measured_sha256"],
                      "assembly_j4_projected": measured["j4_projected"],
                      "assembly_j4_projected_sha256": measured["j4_projected_sha256"],
                      "release_authorized": False, "full_tests": "NOT_RUN"},
                     sort_keys=True), flush=True)
    cases = launcher(tree) + selector(tree)
    require(base == snapshot(args.checkout), "base drift")
    for folder in args.overlay:
        require(overlays[folder] == snapshot(folder), "overlay drift")
    print(json.dumps({"ram_rehearsal": "PASS", "cases": cases, "count": len(cases),
                      "base_unchanged": True, "python": sys.version.split()[0],
                      "real_install": "NOT_RUN", "release_authorized": False}, sort_keys=True))


if __name__ == "__main__":
    main()
