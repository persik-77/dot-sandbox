#!/bin/sh
# A private launcher, not a second CLI. Keep the reviewed checkout in place.
set -eu
exec python3 -I -B -S - "$0" "$@" <<'PY'
from contextlib import contextmanager
import os
import shlex
import stat
import sys
from pathlib import Path

USAGE = """Usage: sh install-autopilot.sh install|uninstall --prefix ABSOLUTE_PRIVATE_DIR [--dry-run|--apply]
       sh install-autopilot.sh --help
Default: dry-run. Use an existing Linux directory you own with mode 0700.
Use a separate prefix. Keep the complete trusted checkout at its original path.
Only PREFIX/dot-sandbox is managed. A preview is not an installation check."""
NAME = "dot-sandbox"
# Allowlisted checkout preflight; this is not a package or a signature check.
REQUIRED = (
    "dot-sandbox", "dot.py", "cli.py", "core.py", "policy.py",
    "connect_guide.py", "host_setup/__init__.py", "host_setup/file_review.py",
    "autopilot/contracts.py", "autopilot/state_guards.py", "autopilot/transitions.py",
    "autopilot/db_schema.py", "autopilot/db_migrations.py", "autopilot/task_journal.py",
    "autopilot/stage_attempts.py", "autopilot/action_reservations.py", "autopilot/task_ownership.py",
    "autopilot/access_rules.py", "autopilot/direct_config.py", "autopilot/state_location.py",
    "autopilot/goal_parser.py", "autopilot/plan_format.py", "autopilot/workspace_tree.py",
    "autopilot/job_container.py", "autopilot/direct_share.py", "autopilot/project_runner.py",
    "autopilot/release.py", "autopilot/commands.py",
    "autopilot/runtime/__init__.py", "autopilot/runtime/controls.py",
    "autopilot/runtime/ledger.py", "autopilot/runtime/supervisor.py",
    "autopilot/verification/__init__.py", "autopilot/verification/_schema.py",
    "autopilot/verification/_export.py", "autopilot/verification/_flow.py",
    "autopilot/verification/_patch.py",
)


def refuse(message):
    print("install-autopilot:", message, file=sys.stderr)
    raise SystemExit(1)


def trusted(info, *, ancestor=False):
    # A sticky parent such as /tmp protects entries owned by us or by root.
    return (info.st_uid in (0, os.geteuid())
            and (not info.st_mode & 0o022 or (ancestor and bool(info.st_mode & stat.S_ISVTX))))


@contextmanager
def directory(path, *, private=False):
    # Hold the selected directory by descriptor. Never traverse a symlink.
    label = "prefix directory" if private else "checkout directory"
    parts = path.rstrip("/").split("/")
    if (not path.isprintable() or len(parts) < 2 or parts[0]
            or any(p in ("", ".", "..") for p in parts[1:])):
        refuse("expected an absolute, direct " + label)
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", os.O_PATH | flags)
    try:
        for index, part in enumerate(parts[1:], 1):
            last = index == len(parts) - 1
            access = os.O_RDONLY if private and last else os.O_PATH
            child = os.open(part, access | flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if not trusted(info, ancestor=not last):
                refuse("unsafe owner or permissions in " + label + " path")
        if private and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            refuse("prefix must be owned by you and have mode 0700")
        yield fd
    finally:
        os.close(fd)


def check_member(fd, name, message):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or not trusted(info) or info.st_nlink != 1
            or info.st_size == 0 or not info.st_mode & 0o444
            or not os.access(name, os.R_OK, dir_fd=fd, follow_symlinks=False)):
        refuse(message)


def check_namespace(source):
    # dot.py expects a local namespace directory, not a regular package or
    # a sibling module. Check names only: never load checkout code in preview.
    from importlib.machinery import EXTENSION_SUFFIXES, all_suffixes
    message = "conflicting Autopilot namespace; use a clean reviewed checkout"

    def exclude(fd, stem, suffixes):
        for suffix in suffixes:
            try:
                os.stat(stem + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            refuse(message)

    flags = os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW

    def check_module(fd, stem):
        # A native extension outranks source, even for a package initializer.
        exclude(fd, stem, EXTENSION_SUFFIXES)
        if stem == "__init__":
            return
        try:
            peer = os.stat(stem, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(peer.st_mode):
            refuse(message)
        if stat.S_ISDIR(peer.st_mode):
            package = os.open(stem, flags, dir_fd=fd)
            try:
                exclude(package, "__init__", all_suffixes())
            finally:
                os.close(package)

    def check_sources(fd, names):
        # -B prevents writing bytecode, not reading an existing cache.
        from importlib.util import cache_from_source
        try:
            cache = os.stat("__pycache__", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISDIR(cache.st_mode):
                refuse(message)
            cached = os.open("__pycache__", flags, dir_fd=fd)
            try:
                if not trusted(os.fstat(cached)):
                    refuse(message)
                for name in names:
                    if "/" not in name and name.endswith(".py"):
                        exclude(cached, Path(cache_from_source(name)).name, ("",))
            finally:
                os.close(cached)

        # Check the same precedence rules at the root and inside subpackages.
        children = {}
        for relative in names:
            head, sep, tail = relative.partition("/")
            if sep:
                children.setdefault(head, []).append(tail)
            elif head.endswith(".py"):
                check_module(fd, head[:-3])
        for name, members in children.items():
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                # Missing members are rejected separately by check_checkout.
                continue
            if not stat.S_ISDIR(info.st_mode):
                refuse(message)
            child = os.open(name, flags, dir_fd=fd)
            try:
                if name == "autopilot":
                    exclude(child, "__init__", all_suffixes())
                check_sources(child, members)
            finally:
                os.close(child)

    exclude(source, "autopilot", all_suffixes())
    check_sources(source, REQUIRED)


def check_checkout(source):
    # Check metadata only. Never import or execute the application.
    try:
        import sqlite3  # Required standard library extension; no database opened.
    except ImportError:
        refuse("python3 with SQLite support is required")
    message = "missing or unsafe launcher dependency; use the complete reviewed checkout"
    check_namespace(source)
    for relative in REQUIRED:
        parts = relative.split("/")
        fd = os.dup(source)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
                if not trusted(os.fstat(fd)):
                    refuse(message)
            check_member(fd, parts[-1], message)
        except OSError:
            refuse(message)
        finally:
            os.close(fd)


def launcher(root):
    target = shlex.quote(str(root / NAME))
    return os.fsencode('#!/bin/sh\n# Dot Sandbox checkout launcher 46\nexec /bin/sh ' + target + ' "$@"\n')


def create(fd, payload):
    # Publish a complete file exclusively, never replacing an existing entry.
    tmp = ".dot-sandbox-" + os.urandom(16).hex()
    raw = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=fd)
    try:
        with os.fdopen(raw, "wb") as stream:
            if stream.write(payload) != len(payload):
                refuse("incomplete launcher write; nothing published")
            stream.flush()
            os.fchmod(stream.fileno(), 0o700)
            os.fsync(stream.fileno())
        os.link(tmp, NAME, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    finally:
        os.unlink(tmp, dir_fd=fd)


def fingerprint(info):
    # The same inode can still change its content, links or permissions.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def check_owned(fd, info, payload):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700 or info.st_nlink != 1
            or info.st_size != len(payload)):
        refuse("not a private launcher; nothing removed")
    raw = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(raw, "rb") as stream:
        if (fingerprint(info) != fingerprint(os.fstat(stream.fileno()))
                or stream.read(len(payload) + 1) != payload
                or fingerprint(info) != fingerprint(os.fstat(stream.fileno()))):
            refuse("launcher changed or belongs to another checkout; nothing removed")


def plan(action, fd, root, source, apply):
    payload = launcher(root)
    try:
        info = os.stat(NAME, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        info = None
    if action == "install":
        if info is not None:
            refuse("destination already exists; choose a different private directory")
        check_checkout(source)
        if apply:
            create(fd, payload)
    else:
        if info is None:
            print("No launcher here. Nothing to remove.")
            return
        check_owned(fd, info, payload)
        if fingerprint(info) != fingerprint(os.stat(NAME, dir_fd=fd, follow_symlinks=False)):
            refuse("destination changed; nothing removed")
        if apply:
            os.unlink(NAME, dir_fd=fd)
    if apply:
        os.fsync(fd)
        print("Done:", action, "dot-sandbox launcher only.")
    else:
        print("Dry-run:", action, "dot-sandbox launcher only. No changes.")


def main(args):
    if args == ["--help"]:
        print(USAGE)
        return 0
    if (len(args) not in (3, 4) or args[0] not in ("install", "uninstall")
            or args[1] != "--prefix" or (len(args) == 4 and args[3] not in ("--dry-run", "--apply"))):
        print(USAGE, file=sys.stderr)
        return 2
    if not sys.platform.startswith("linux") or sys.version_info < (3, 11):
        refuse("requires Linux and python3 3.11 or newer")
    apply = args[3:] == ["--apply"]
    if apply and (os.geteuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid()):
        refuse("use a regular user, without elevation")
    import fcntl
    script = Path(sys.argv[1]).absolute()
    root = script.parent
    prefix = Path(args[2])
    with directory(str(root)) as source, directory(args[2], private=True) as fd:
        check_member(source, script.name, "unsafe checkout installer")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse("prefix is busy; nothing changed")
        if prefix.is_relative_to(root) or root.is_relative_to(prefix):
            if apply:
                refuse("choose a prefix separate from the checkout")
            print("Preview only: applying requires a prefix separate from the checkout.", file=sys.stderr)
        plan(args[0], fd, root, source, apply)
    return 0


try:
    sys.exit(main(sys.argv[2:]))
except (OSError, RuntimeError, ValueError):
    refuse("check directory, checkout, permissions and launcher state before retrying")
PY
