"""A075–A076: private, content-addressed, atomic POSIX artifact sets.

The coordinator must retain both the exact returned directory and the trusted
current A009 binding outside the export. Hashes detect damage, not authorship;
neither an executor-chosen directory nor a self-reported binding is a proof.
"""

from contextlib import contextmanager, suppress
from dataclasses import asdict
import json
import os
from pathlib import Path
import stat

from autopilot.contracts import Binding, new_id
from policy import MAX_FILE, patch_scan

from ._patch import patch_paths
from ._schema import (VerificationError, catalog, checks_digest, count, encode,
                      fresh_challenge, pinned, raw_hash, require)


_NAMES = ("changes.patch", "tests.log", "result.json")


def _document(binding, patch, log, suites, protected, metadata):
    key = pinned(binding)
    require(checks_digest(suites, protected) == binding.checks_digest, "check plan changed")
    require(patch and raw_hash(patch) == binding.patch_digest, "patch digest mismatch")
    patch_scan(patch)
    runs = json.loads(log.decode("utf-8"))["runs"]
    require(type(runs) is list and len(runs) == 2 * len(suites), "incomplete test log")
    # Reconstruct the only allowed successful log from the approved test IDs.
    # No extra, duplicate, skipped, stale or non-passing test batch is admissible.
    expected, ids = [], set()
    for phase in ("candidate", "replay"):
        for name, cases in suites.items():
            token = fresh_challenge(runs[len(expected)]["request_id"], ids)
            expected.append({"phase": phase, "check_id": name, "status": "PASSED",
                             "request_id": token, "failed": (), "cases": cases,
                             "test_count": len(cases), "skipped_count": 0, "exit_code": 0})
    require(log == encode({"binding_digest": key, "runs": expected}), "invalid test log")

    ceiling = count(metadata["max_attempts"], 3)
    return {
        "schema": 1, "status": "PASSED", "task_id": binding.task_id,
        "stage_id": binding.stage_id, "attempt_id": binding.attempt_id,
        "binding": asdict(binding), "binding_digest": key,
        "artifacts": {"changes.patch": raw_hash(patch), "tests.log": raw_hash(log)},
        "protected_digest": protected, "required": suites,
        "results": {name: "PASSED" for name in suites},
        "test_count_per_pass": sum(map(len, suites.values())), "skipped_count": 0,
        "replay_passed": True,
        "metadata": {
            "verified_at_ms": count(metadata["verified_at_ms"]),
            "elapsed_ms": count(metadata["elapsed_ms"], lower=0),
            "attempt_number": count(metadata["attempt_number"], ceiling),
            "max_attempts": ceiling, "workspace_bytes": count(metadata["workspace_bytes"]),
        },
        "versions": {"verification": 1, "log": 1, "image": binding.image_id,
                     "verifier_sha256": binding.verifier_digest},
        "limitations": ["offline injected ports only", "no live integration or task completion"],
    }


def _private(info):
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077, "artifact directory is not private")


def _stamp(info):
    # Reading can update atime. Content, permissions, links and identity
    # must stay stable even while a *different* artifact is being read.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _directory(path):
    """Open only the private store itself, not unrelated ancestor directories."""
    require(isinstance(path, Path) and path.anchor == "/" and len(path.parts) > 1
            and ".." not in path.parts and path.resolve(strict=True) == path,
            "absolute private artifact directory required")
    before = path.lstat()
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(os.path.samestat(before, info), "artifact directory changed")
        _private(info)
        yield fd
        _private(os.fstat(fd))
        require(os.path.samestat(info, path.lstat()) and path.resolve(strict=True) == path,
                "artifact directory changed")
    finally:
        os.close(fd)


def _read(fd, name):
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode), "unsafe artifact")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(os.path.samestat(before, info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == os.geteuid() and not info.st_mode & 0o077
                and 0 < info.st_size <= MAX_FILE, "unsafe artifact")
        data = stream.read(info.st_size + 1)
        after = os.fstat(stream.fileno())
        require(len(data) == info.st_size and _stamp(before) == _stamp(info) == _stamp(after)
                == _stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)),
                "artifact changed")
        return data


def _validate(fd, name, binding):
    def manifest():
        return tuple(_stamp(os.stat(item, dir_fd=fd, follow_symlinks=False))
                     for item in _NAMES)

    directory = os.fstat(fd)
    _private(directory)
    require(set(os.listdir(fd)) == set(_NAMES), "incomplete artifact set")
    before = manifest()
    patch, log, result = (_read(fd, item) for item in _NAMES)
    require(name == "result-" + raw_hash(result), "report digest mismatch")
    record = json.loads(result.decode("utf-8"))
    expected = _document(binding, patch, log, catalog(record["required"]),
                         record["protected_digest"], record["metadata"])
    require(result == encode(expected), "invalid report")
    paths = patch_paths(patch)
    require(manifest() == before and _stamp(os.fstat(fd)) == _stamp(directory),
            "artifact set changed")
    return record | {"changed_paths": paths}


def validate_export(directory: Path, *, binding: Binding) -> dict:
    """Revalidate all three files against the separately trusted path and binding.

    Return the v1 report plus sorted changed_paths derived from the exact patch,
    never a caller assertion or a new trusted field in the on-disk report.
    """
    try:
        pinned(binding)
        with _directory(directory) as fd:
            return _validate(fd, directory.name, binding)
    except VerificationError:
        raise
    except Exception:
        raise VerificationError("invalid or unavailable artifact set") from None


def _write(fd, name, data, owned):
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "wb") as stream:
        owned[name] = os.fstat(stream.fileno())
        require(stream.write(data) == len(data), "incomplete artifact write")
        stream.flush()
        os.fsync(stream.fileno())


def _remove_owned(fd, name, original, remove):
    # A failed exclusive create or a swapped entry grants no cleanup rights.
    with suppress(FileNotFoundError):
        if os.path.samestat(original, os.stat(name, dir_fd=fd, follow_symlinks=False)):
            remove(name, dir_fd=fd)


def _unoccupied(root, final):
    try:
        os.stat(final, dir_fd=root, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise VerificationError("artifact set already exists")


def publish(parent, binding, patch, log, suites, protected, metadata, current, store_id):
    """Stage privately on the same filesystem; the directory rename commits."""
    import fcntl

    result = encode(_document(binding, patch, log, suites, protected, metadata))
    final = "result-" + raw_hash(result)
    pending = ".pending-" + new_id()
    with _directory(parent) as root:
        info = os.fstat(root)
        require((info.st_dev, info.st_ino) == store_id, "unapproved artifact store")
        fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _unoccupied(root, final)
        os.mkdir(pending, 0o700, dir_fd=root)
        staged = os.stat(pending, dir_fd=root, follow_symlinks=False)
        committed, owned = False, {}
        try:
            fd = os.open(pending, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root)
            try:
                require(os.path.samestat(staged, os.fstat(fd)), "artifact directory changed")
                _private(staged)
                for name, data in zip(_NAMES, (patch, log, result), strict=True):
                    _write(fd, name, data, owned)
                os.fsync(fd)
                current()
                _validate(fd, final, binding)
                require(os.path.samestat(info, parent.lstat()) and parent.resolve(strict=True) == parent
                        and os.path.samestat(os.fstat(fd), os.stat(pending, dir_fd=root,
                                                                  follow_symlinks=False)),
                        "artifact directory changed")
                _private(os.fstat(root))
                # Store writers must hold the same lock. Refuse a late conflict
                # as well: POSIX rename can otherwise replace an empty directory.
                _unoccupied(root, final)
                os.rename(pending, final, src_dir_fd=root, dst_dir_fd=root)
                committed = True
                os.fsync(root)
                # A revocation racing commit must not yield a successful receipt.
                # Preserve a committed set on uncertainty for reconciliation.
                current()
            finally:
                try:
                    if not committed:
                        for name, original in owned.items():
                            _remove_owned(fd, name, original, os.unlink)
                finally:
                    os.close(fd)
        finally:
            if not committed:
                _remove_owned(root, pending, staged, os.rmdir)
    directory = parent / final
    validate_export(directory, binding=binding)
    return directory
