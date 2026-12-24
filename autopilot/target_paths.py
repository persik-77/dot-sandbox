"""Read-only validation of explicit file targets in an isolated POSIX tree.

Pass an absolute, trusted workspace and the trusted, stage-scoped A018 policy,
not permissions inferred from a plan or from agent text. The caller must supply
a stable, case-sensitive copy without untrusted mounts. Checks are point-in-time
observations, not capabilities: the executor must still use descriptor-relative
no-follow operations, exclusive creation and independent post-write checks.
"""

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
import os
from pathlib import Path, PosixPath, PurePosixPath
import stat

from autopilot.contracts import PolicyError
from autopilot.access_rules import _snapshot_policy, authorize
from policy import DENIED, IGNORED, SUFFIXES


__all__ = (
    "PathError", "InvalidPathError", "PathDeniedError", "UnsafePathError",
    "validate_path", "validate_paths",
)

_EXCLUDED = frozenset(DENIED | IGNORED)
_SUFFIXES = frozenset(SUFFIXES)


class PathError(PolicyError):
    """Base class for path validation failures; never includes input paths."""


class InvalidPathError(PathError):
    """A workspace, operation or target collection is malformed."""


class PathDeniedError(PathError):
    """A018 or the workspace exclusion rules refused a target."""


class UnsafePathError(PathError):
    """The workspace cannot prove the required filesystem conditions."""


def _root_parts(root: str | Path) -> list[str]:
    if type(root) is PosixPath:
        root = str(root)
    if (type(root) is not str or not root.startswith("/")
            or not root.isprintable() or "\\" in root):
        raise InvalidPathError("Expected an absolute workspace directory")
    parts = root[1:].split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise InvalidPathError("Expected a canonical non-root workspace")
    return parts


def _targets(paths: Collection[str]) -> tuple[str, ...]:
    if not any(type(paths) is kind for kind in (list, tuple, set, frozenset)):
        raise InvalidPathError("Expected an explicit collection of file paths")
    entries = tuple(paths)
    if not entries or any(type(entry) is not str or not entry for entry in entries):
        raise InvalidPathError("Expected nonempty file names")
    if len(set(entries)) != len(entries):
        raise InvalidPathError("Duplicate file target")
    return tuple(sorted(entries))


def _authorize(operation: str, targets: tuple[str, ...], policy: Mapping) -> None:
    if type(operation) is not str or operation not in ("read", "edit", "create"):
        raise InvalidPathError("Unknown file operation")
    try:
        # Use A018's existing check of all mapping views just once on caller
        # data. Every decision then sees the same detached policy.
        rules = _snapshot_policy(policy)
        # A018 grants and protection are exact, not prefix matches. Project
        # each validated scope onto this one name to avoid scanning the whole
        # plan for every target. Leave mode and read-only proof untouched.
        scopes = {key: frozenset(rules.pop(key))
                  for key in ("readable", "editable", "creatable", "protected")}
        for target in targets:
            exact = {key: (target,) if target in names else ()
                     for key, names in scopes.items()}
            authorize(operation, target, rules | exact)
    except Exception:
        # Do not expose details supplied by user-defined mapping hooks.
        raise PathDeniedError("File operation not authorized by stage policy") from None

    for target in targets:
        if any(c in target for c in "*?[]"):
            raise PathDeniedError("Stage targets must be literal names")
        parts = target.split("/")
        for part in parts:
            name = part.casefold()
            if (name.startswith(".env") or name in _EXCLUDED
                    or PurePosixPath(name).suffix in _SUFFIXES):
                raise PathDeniedError("Target excluded by workspace preflight")
        if operation != "read" and (
            parts[0].casefold() in ("output", "task.md")
            or any(part.startswith(".") for part in parts)
        ):
            raise PathDeniedError("Target excluded by export policy")


@contextmanager
def _directory(parts: list[str], *, parent: int | None = None,
               device: int | None = None) -> Iterator[int]:
    """Anchor a component walk; never resolve a symlink, including in root."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
    fd = os.open("/", flags) if parent is None else os.dup(parent)
    try:
        for part in parts:
            previous, fd = fd, os.open(part, flags, dir_fd=fd)
            os.close(previous)
            if device is not None and os.fstat(fd).st_dev != device:
                raise UnsafePathError("Target directory crosses workspace device")
        yield fd
    finally:
        os.close(fd)


def _check_file(root_fd: int, device: int, target: str, operation: str) -> None:
    parts = target.split("/")
    with _directory(parts[:-1], parent=root_fd, device=device) as parent:
        try:
            entry = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if operation == "create":
                return
            raise UnsafePathError("Existing file required") from None
        if operation == "create":
            raise UnsafePathError("Creation requires an absent file")
        if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or entry.st_dev != device):
            raise UnsafePathError("Expected an unaliased regular workspace file")


def validate_paths(root: str | Path, operation: str, paths: Collection[str],
                   policy: Mapping) -> tuple[str, ...]:
    """Return unique relative targets in sorted order or raise PathError.

    Supply a nonempty list/tuple/set/frozenset of exact POSIX strings, with no
    duplicates. Each path must have an explicit A018 grant for this operation.
    Reads and edits require regular single-link files. Creates require existing
    parents and an absent leaf; this function never opens a leaf or creates it.

    InvalidPathError covers malformed inputs, PathDeniedError includes refused
    spellings and policy failures, and UnsafePathError covers filesystem state
    or platforms lacking no-follow checks. Validate all grants before any I/O.
    """
    parts = _root_parts(root)
    targets = _targets(paths)
    _authorize(operation, targets, policy)
    try:
        with _directory(parts) as workspace:
            device = os.fstat(workspace).st_dev
            for target in targets:
                _check_file(workspace, device, target, operation)
    except PathError:
        raise
    except (AttributeError, NotImplementedError, OSError, TypeError, ValueError):
        raise UnsafePathError("Cannot verify workspace path safely") from None
    return targets


def validate_path(root: str | Path, operation: str, path: str, policy: Mapping) -> str:
    """Return the unchanged relative target or raise PathError as in validate_paths."""
    return validate_paths(root, operation, (path,), policy)[0]
