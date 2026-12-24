"""A032: prepare an isolated in-memory tree from already authorized Core blobs.

No repository lookup, filesystem access, command dispatch or implicit grants.
The trusted coordinator supplies the commit observation and regular-file blobs
from source_files, a separately pinned blob_hashes manifest, and an A018 policy.
The executor's filesystem adapter still owns safe materialization and isolation.
"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re
from unicodedata import normalize

from autopilot.contracts import ConflictError, ContractError, PolicyError, canonical_json, digest
from autopilot.access_rules import authorize
from policy import DENIED, IGNORED, MAX_FILE, MAX_TREE, SUFFIXES, scan

__all__ = ("Workspace", "WorkspaceError", "WorkspaceDenied", "WorkspaceConflict",
           "baseline_from_inventory", "prepare_workspace")


class WorkspaceError(ContractError):
    """Malformed preparation input, unsupported data type or inconsistent scope."""


class WorkspaceDenied(PolicyError, WorkspaceError):
    """Path, access, content preflight or workspace budget refused preparation."""


class WorkspaceConflict(ConflictError, WorkspaceError):
    """The commit, baseline or a previously bound attempt no longer matches."""


@dataclass(frozen=True, slots=True)
class _File:
    path: str
    data: bytes = field(repr=False)
    executable: bool
    sha256: str


@dataclass(frozen=True, slots=True)
class Workspace:
    """Immutable preparation result. Use manifest() for metadata, not file data."""

    task_id: str
    stage_id: str
    attempt_id: str
    source_commit: str
    baseline_digest: str
    policy_digest: str
    workspace_bytes: int
    total_bytes: int
    editable: tuple[str, ...]
    creatable: tuple[str, ...]
    _entries: tuple[_File, ...] = field(repr=False)

    @property
    def files(self) -> tuple[str, ...]:
        """Exactly the existing paths in this copy, ordered by relative name."""
        return tuple(entry.path for entry in self._entries)

    def contents(self) -> dict[str, bytes]:
        """A fresh copy-on-write mapping; only immutable bytes can be shared."""
        return {entry.path: entry.data for entry in self._entries}

    @property
    def blobs(self) -> tuple[tuple[PurePosixPath, bytes, bool], ...]:
        """Core-compatible regular blobs, without the original root or checks."""
        return tuple((PurePosixPath(f.path), f.data, f.executable) for f in self._entries)

    def _binding(self) -> dict:
        return {
            "task_id": self.task_id, "stage_id": self.stage_id,
            "attempt_id": self.attempt_id, "source_commit": self.source_commit,
            "baseline_digest": self.baseline_digest, "policy_digest": self.policy_digest,
            "workspace_bytes": self.workspace_bytes,
            "scopes": {"editable": list(self.editable), "new": list(self.creatable)},
        }

    @property
    def workspace_id(self) -> str:
        """Stable key for this exact input binding, not a local filesystem path."""
        return digest(self._binding())

    def manifest(self) -> dict:
        """Return detached metadata. baseline_digest is not Core's local Git HEAD."""
        baseline = {f.path: {"sha256": f.sha256, "executable": f.executable}
                    for f in self._entries}
        return self._binding() | {
            "workspace_id": self.workspace_id, "total_bytes": self.total_bytes,
            "files": list(self.files), "baseline_files": baseline,
        }


_MAX_FILES = 256  # Core source_files selection cap
_BLOCKED = frozenset(DENIED | IGNORED) | {"auth", "endpoint.private"}
_PRIVATE_STEMS = frozenset({
    "credentials", "secrets", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
})
_SUFFIXES = tuple(sorted(set(SUFFIXES) | {".token", ".sock", ".socket"}))


def _text(value: object, pattern: str) -> bool:
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _path(raw: object) -> str:
    # Validate raw strings before any normalization or joining. Core may also
    # supply an already validated PurePosixPath. Never resolve a path on disk.
    path = str(raw) if type(raw) is PurePosixPath else raw
    if (type(path) is not str or not path or len(path) > 4095 or not path.isprintable()
            or normalize("NFKC", path) != path or len(path.encode()) > 4095
            or any(c in path for c in '\\:*?[]"<>|')):
        raise WorkspaceDenied("Expected an unambiguous relative source path")
    parts = path.split("/")
    if parts[0].casefold() in {"output", "task.md"}:
        raise WorkspaceDenied("Reserved workspace path")
    for part in parts:
        name = part.casefold()
        if (not part or part.startswith(".") or part.endswith(".") or part.strip() != part
                or len(part.encode()) > 255 or name in _BLOCKED or name.endswith(_SUFFIXES)
                or name.partition(".")[0] in _PRIVATE_STEMS
                or re.fullmatch(r"con|nul|prn|aux|com[1-9]|lpt[1-9]", name.partition(".")[0])):
            raise WorkspaceDenied("Unsafe or excluded source path")
    return path


def _names(values: object, *, scope: bool = False) -> tuple[str, ...]:
    kind = type(values)
    if not (kind is list or kind is tuple or kind is set or kind is frozenset):
        raise WorkspaceError("Expected an explicit collection of file names")
    if len(values) > _MAX_FILES:
        raise WorkspaceDenied("Too many paths in a selection")
    names = tuple(values)
    if any(type(p) is not str or len(p) > 4095 for p in names) or len(set(names)) != len(names):
        raise WorkspaceError("Expected distinct string paths")
    ordered = tuple(sorted(names))
    if scope:
        for path in ordered:
            _path(path)
    return ordered


def _policy(raw: dict) -> dict:
    if type(raw) is not dict or any(type(k) is not str for k in raw):
        raise WorkspaceError("Expected a plain access policy")
    groups = ("readable", "editable", "creatable", "protected")
    required = {"mode", *groups}
    if not required <= raw.keys() <= required | {"readonly_verified"}:
        raise WorkspaceError("Invalid access policy fields")
    # Freeze all grants once, before authorizing any entry. A018 checks the
    # mode, proof and lexical validity of every policy path on the first read.
    return raw | {group: _names(raw[group]) for group in groups}


def _authorize(op: str, paths: tuple[str, ...], rules: dict) -> None:
    try:
        for path in paths:
            authorize(op, path, rules)
    except PolicyError:
        raise WorkspaceDenied("Access policy refused workspace preparation") from None


def _check_tree(paths: tuple[str, ...], protected: tuple[str, ...]) -> None:
    # Even explicitly readable checks stay outside the executor's working tree.
    files = {path.casefold() for path in paths}
    if len(files) != len(paths):
        raise WorkspaceDenied("Aliased workspace paths")
    blocked = {normalize("NFKC", path).casefold() for path in protected}
    for path in sorted(files):
        if any(path == p or path.startswith(p + "/") or p.startswith(path + "/")
               for p in blocked):
            raise WorkspaceDenied("Protected paths cannot enter the working copy")
        parent = path
        while "/" in parent:
            parent = parent.rsplit("/", 1)[0]
            if parent in files:
                raise WorkspaceDenied("A file cannot also be a directory")


def _source(blobs: list | tuple, limit: int) -> dict[str, tuple[bytes, bool]]:
    if (type(blobs) is not list and type(blobs) is not tuple) or not blobs:
        raise WorkspaceError("A nonempty sequence of regular source blobs is required")
    if len(blobs) > _MAX_FILES:
        raise WorkspaceDenied("Too many source files")
    result = {}
    total = 0
    for item in blobs:
        if (type(item) is not tuple and type(item) is not list) or len(item) != 3:
            raise WorkspaceError("Expected a path, immutable bytes and executable flag")
        raw, data, executable = item
        path = _path(raw)
        if path in result or type(data) is not bytes or type(executable) is not bool:
            raise WorkspaceError("Duplicate or invalid regular source blob")
        total += len(data)
        if len(data) > MAX_FILE or total > min(MAX_TREE, limit):
            raise WorkspaceDenied("Source content exceeds the workspace budget")
        result[path] = (data, executable)
    return result


def _pinned(raw: dict, files: tuple[str, ...]) -> dict:
    if type(raw) is not dict or any(type(k) is not str for k in raw):
        raise WorkspaceError("Expected a pinned baseline manifest")
    if raw.keys() != set(files):
        raise WorkspaceConflict("Source selection differs from the pinned baseline")
    manifest = {}
    for path in files:
        item = raw[path]
        if (type(item) is not dict or any(type(k) is not str for k in item)
                or item.keys() != {"sha256", "executable"}
                or not _text(item["sha256"], r"[a-f0-9]{64}")
                or type(item["executable"]) is not bool):
            raise WorkspaceError("Invalid baseline file metadata")
        manifest[path] = {"sha256": item["sha256"], "executable": item["executable"]}
    return manifest


def baseline_from_inventory(inventory: dict, *, expected_digest: str) -> dict:
    """Project an independently pinned A022 inventory onto A032 baseline_files.

    Do not take expected_digest from the supplied data. Never skip protected
    entries: provide a separate authorized working selection without them.
    prepare_workspace must still compare the observed bytes, modes and commit.
    """
    if type(inventory) is not dict or not _text(expected_digest, r"[a-f0-9]{64}"):
        raise WorkspaceError("Expected an inventory and a separate digest pin")
    try:
        record = json.loads(canonical_json(inventory))
    except Exception:
        raise WorkspaceError("Invalid inventory encoding") from None
    pin = record.pop("digest", None)
    if pin != expected_digest or digest(record) != expected_digest:
        raise WorkspaceConflict("Inventory does not match the independent pin")
    files = record.get("files")
    if (record.keys() != {"version", "files", "file_count", "bytes", "languages", "structure"}
            or type(record["version"]) is not int or record["version"] != 1
            or type(files) is not dict or not 1 <= len(files) <= _MAX_FILES
            or type(record["file_count"]) is not int or record["file_count"] != len(files)
            or type(record["bytes"]) is not int or not 0 <= record["bytes"] <= MAX_TREE):
        raise WorkspaceError("Invalid inventory structure")
    metadata = {"sha256", "executable", "bytes", "protected", "language", "roles"}
    baseline = {}
    total = 0
    for name, item in files.items():
        path = _path(name)
        if (type(item) is not dict or item.keys() != metadata
                or type(item["bytes"]) is not int or not 0 <= item["bytes"] <= MAX_FILE):
            raise WorkspaceError("Invalid inventory file metadata")
        if item["protected"] is not False:
            raise WorkspaceDenied("Protected inventory cannot be used as a working copy")
        total += item["bytes"]
        baseline[path] = {"sha256": item["sha256"], "executable": item["executable"]}
    if total != record["bytes"]:
        raise WorkspaceConflict("Inventory byte count mismatch")
    paths = tuple(sorted(baseline))
    _check_tree(paths, ())
    return _pinned(baseline, paths)


def prepare_workspace(
    *, task_id: str, stage_id: str, attempt_id: str, source_commit: str,
    expected_commit: str, blobs: list | tuple, baseline_files: dict, policy: dict,
    workspace_bytes: int, editable: tuple = (), creatable: tuple = (),
    expected_workspace_id: str | None = None,
) -> Workspace:
    """Prepare a fresh, deterministic working copy or fail without publishing it.

    Pass the observed and pinned full lowercase Git IDs, Core triples
    (relative str or PurePosixPath, bytes, executable bool), independently pinned
    baseline_files and a plain A018 policy. Only explicit stage edit/create
    requests are exported; by default the copy is read-only. workspace_bytes is
    the positive remaining A019 payload budget. On recovery pass the original
    workspace_id to reject a replay with changed inputs.

    Raises WorkspaceError for malformed data, WorkspaceDenied for refusals,
    and WorkspaceConflict for mismatched pins. No external actions are taken.
    """
    if any(not _text(value, r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}")
           for value in (task_id, stage_id, attempt_id)):
        raise WorkspaceError("Expected safe task, stage and attempt identifiers")
    if any(not _text(value, r"[a-f0-9]{40}(?:[a-f0-9]{24})?") or not value.strip("0")
           for value in (source_commit, expected_commit)):
        raise WorkspaceError("Expected full, non-null Git commit IDs")
    if source_commit != expected_commit:
        raise WorkspaceConflict("Observed source commit differs from the pinned commit")
    if expected_workspace_id is not None and not _text(expected_workspace_id, r"[a-f0-9]{64}"):
        raise WorkspaceError("Invalid previous workspace ID")
    if type(workspace_bytes) is not int or not 1 <= workspace_bytes < 2**63:
        raise WorkspaceError("Expected a positive workspace byte budget")

    source = _source(blobs, workspace_bytes)
    files = tuple(sorted(source))
    pinned = _pinned(baseline_files, files)
    rules = _policy(policy)
    edits = _names(editable, scope=True)
    creates = _names(creatable, scope=True)
    if not set(edits) <= source.keys() or source.keys() & set(creates):
        raise WorkspaceError("Edits require existing files and creations require new paths")
    _authorize("read", files, rules)
    _authorize("edit", edits, rules)
    _authorize("create", creates, rules)
    _check_tree(files + creates, rules["protected"])

    entries = []
    for path in files:
        data, executable = source[path]
        checksum = sha256(data).hexdigest()
        if pinned[path] != {"sha256": checksum, "executable": executable}:
            raise WorkspaceConflict("File bytes or mode differ from the pinned baseline")
        try:
            scan(data)
        except ValueError:
            raise WorkspaceDenied("Core source preflight refused content") from None
        entries.append(_File(path, data, executable, checksum))

    result = Workspace(task_id, stage_id, attempt_id, source_commit,
                       digest(pinned), digest(rules), workspace_bytes,
                       sum(len(f.data) for f in entries), edits, creates, tuple(entries))
    if expected_workspace_id is not None and result.workspace_id != expected_workspace_id:
        raise WorkspaceConflict("Attempt is bound to another workspace")
    return result
