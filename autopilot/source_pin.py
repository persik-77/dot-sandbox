"""Pin one authorized project's local primary branch before preparation (A023).

The engine supplies a trusted, read-only Git adapter, not shell text or a
candidate program. For example, with a pre-approved project-to-root mapping,
use lambda project, *args: dot.git(roots[project], *args). The adapter must
enforce repository identity, access policy, offline operation and timeouts.

Pass snapshot.source_commit, never the moving branch, to dot.source_files
for both source and protected checks. The disposable baseline created by
dot.stage is a distinct commit. This module does not inspect working files,
create copies, fetch refs or publish anything.
"""

from collections.abc import Callable
from dataclasses import dataclass
import re

from autopilot.contracts import ConflictError, ContractError, PolicyError, digest

__all__ = (
    "SnapshotError", "SnapshotDenied", "SnapshotUnavailable", "SnapshotConflict",
    "SourceSnapshot", "snapshot_source",
)


class SnapshotError(ContractError):
    """Invalid snapshot input or base class for a failed capture."""


class SnapshotDenied(SnapshotError, PolicyError):
    """The trusted reader refused access to the project or object."""


class SnapshotUnavailable(SnapshotError):
    """A read failed or did not prove a complete commit and tree identity."""


class SnapshotConflict(SnapshotError, ConflictError):
    """The branch tip changed or disagreed with a previously pinned commit."""


def _validate_target(project_id: str, branch: str) -> None:
    # Match core.name for named projects without loading host utilities.
    if type(project_id) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", project_id):
        raise SnapshotError("Expected a named project identifier")
    # Only short local branch names, not revision expressions or ref paths.
    if (type(branch) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}", branch)
            or branch == "HEAD" or branch.startswith("refs/") or ".." in branch
            or any(not part or part.startswith(".") or part.endswith((".", ".lock"))
                   for part in branch.split("/"))):
        raise SnapshotError("Expected a short local branch name")


def _valid_oid(value: object) -> bool:
    return (type(value) is str
            and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value) is not None
            and value != "0" * len(value))


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """Immutable journal data, not a proof of provenance when built by hand.

    Invalid identifiers, null object IDs and mixed object formats raise
    SnapshotError. Both object IDs use the repository's full lowercase hex.
    """

    project_id: str
    branch: str
    source_commit: str
    source_tree: str

    def __post_init__(self) -> None:
        _validate_target(self.project_id, self.branch)
        if (not _valid_oid(self.source_commit) or not _valid_oid(self.source_tree)
                or len(self.source_commit) != len(self.source_tree)
                or self.source_commit == self.source_tree):
            raise SnapshotError("Expected distinct full commit and tree IDs of one format")

    def as_dict(self) -> dict[str, str]:
        """Return detached, path-free fields for the caller's event journal."""
        return {
            "project_id": self.project_id,
            "branch": self.branch,
            "source_commit": self.source_commit,
            "source_tree": self.source_tree,
        }

    @property
    def snapshot_digest(self) -> str:
        """SHA-256 of the canonical A009 payload, not a Git object ID."""
        return digest(self.as_dict())


def snapshot_source(
    project_id: str,
    branch: str,
    *,
    git: Callable[..., bytes],
    expected_commit: str | None = None,
) -> SourceSnapshot:
    """Capture a stable local branch tip, or fail closed without a snapshot.

    Supply the configured primary branch explicitly (e.g. "main"). The
    trusted git(project_id, *args) must return raw stdout bytes with Git's
    single LF and raise on nonzero exit. No implicit HEAD or remote fallback.
    On resume, pass the journaled project, branch and expected_commit. The
    two tip reads detect observed movement, not an intervening move and undo;
    later consumers must continue to use the exact pinned object ID.

    Raises SnapshotError on invalid input, SnapshotDenied on refusal,
    SnapshotUnavailable on absent or malformed evidence, and SnapshotConflict
    on a stale pin or observed drift. Reader diagnostics are not propagated.
    """
    _validate_target(project_id, branch)
    if not callable(git):
        raise SnapshotError("Expected a trusted Git reader")
    if expected_commit is not None and not _valid_oid(expected_commit):
        raise SnapshotError("Expected a full nonzero commit ID")

    def read(*args: str) -> bytes:
        try:
            raw = git(project_id, *args)
        except (PermissionError, PolicyError):
            failure = SnapshotDenied("Source snapshot access denied")
        except Exception:
            failure = SnapshotUnavailable("Source Git read failed")
        else:
            if type(raw) is not bytes:
                raise SnapshotUnavailable("Expected raw Git output")
            return raw
        # Do not retain the adapter exception (it may contain private paths).
        raise failure

    def oid(*args: str) -> str:
        raw = read(*args)
        if len(raw) in (41, 65) and raw.endswith(b"\n") and raw.isascii():
            value = raw[:-1].decode("ascii")
            if _valid_oid(value):
                return value
        raise SnapshotUnavailable("Git did not return one full object ID")

    tip = ("show-ref", "--verify", "--hash", "--", "refs/heads/" + branch)
    commit = oid(*tip)
    if expected_commit is not None and commit != expected_commit:
        raise SnapshotConflict("Source branch differs from the pinned commit")

    # Do not silently peel a tag or accept a tree where a commit is required.
    if read("cat-file", "-t", commit) != b"commit\n":
        raise SnapshotUnavailable("Source branch does not name a commit")
    tree = oid("rev-parse", "--verify", "--end-of-options", commit + "^{tree}")
    if (len(tree) != len(commit) or tree == commit
            or read("cat-file", "-t", tree) != b"tree\n"):
        raise SnapshotUnavailable("Source commit has no valid root tree")
    if oid(*tip) != commit:
        raise SnapshotConflict("Source branch moved during capture")
    return SourceSnapshot(project_id, branch, commit, tree)
