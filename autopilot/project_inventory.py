"""Read-only inventory of an explicit, preselected Core blob set.

This layer never walks a checkout, reads Git metadata, imports candidate
modules or evaluates file contents. The trusted caller supplies regular blobs
from one isolated revision (dot.source_files) and the A018 policy separately.
"""

from hashlib import sha256
from pathlib import PurePosixPath
import re

from autopilot.contracts import ContractError, PolicyError, digest
from autopilot.access_rules import authorize
from intelligence import LANG
from policy import DENIED, IGNORED, MAX_FILE, MAX_TREE, SUFFIXES, scan

__all__ = ("InventoryError", "InventoryDenied", "InventoryLimitError", "inventory_project")


class InventoryError(ContractError):
    """Invalid or incomplete inventory input; no partial inventory is returned."""


class InventoryDenied(InventoryError, PolicyError):
    """The read policy or Core preflight refused the selection."""


class InventoryLimitError(InventoryDenied):
    """The inventory would exceed a caller budget or a hard Core limit."""


_MAX_FILES = 256
_MAX_PATH = 4096
# Mirror Core's extra exclusions without importing the CLI (it changes sys.path).
_BLOCKED = frozenset(DENIED | IGNORED | {
    ".gitmodules", ".gitattributes", ".gitignore", ".docker", "auth",
    "endpoint.private", "id_rsa", "id_ed25519", "credentials.json", "secrets.json",
})
_SUFFIXES = tuple(sorted(SUFFIXES | {".token"}))
_MANIFESTS = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock",
    "poetry.lock", "uv.lock", "package.json", "package-lock.json", "yarn.lock",
    "pnpm-lock.yaml", "go.mod", "go.sum", "cargo.toml", "cargo.lock", "tsconfig.json",
})
_Blob = tuple[str | PurePosixPath, bytes, bool]


def _limits(max_files: int, max_bytes: int) -> None:
    for value, cap in ((max_files, _MAX_FILES), (max_bytes, MAX_TREE)):
        if type(value) is not int or value < 1:
            raise InventoryError("Inventory limits must be positive integers")
        if value > cap:
            raise InventoryLimitError("Inventory limit exceeds the Core ceiling")


def _selection(blobs, max_files: int, max_bytes: int) -> dict[str, tuple[bytes, bool]]:
    if (type(blobs) is not tuple and type(blobs) is not list) or not blobs:
        raise InventoryError("Expected a nonempty list or tuple of Core blobs")
    if len(blobs) > max_files:
        raise InventoryLimitError("Too many inventory files")

    selected = {}
    total = 0
    for row in tuple(blobs):
        if type(row) is not tuple or len(row) != 3:
            raise InventoryError("Expected a path, bytes and executable flag per blob")
        path, data, executable = row
        if type(path) is PurePosixPath:
            path = str(path)
        if type(path) is not str or type(data) is not bytes or type(executable) is not bool:
            raise InventoryError("Invalid blob path, content or executable flag")
        if len(path) > _MAX_PATH:
            raise InventoryLimitError("Inventory path too long")
        if path in selected:
            raise InventoryError("Duplicate inventory path")
        total += len(data)
        if len(data) > MAX_FILE or total > max_bytes:
            raise InventoryLimitError("Inventory byte limit exceeded")
        selected[path] = (data, executable)
    return selected


def _authorize_selection(paths: list[str], policy: dict) -> frozenset[str]:
    # Detach the grants once. Never mix views from a changing policy between
    # successive A018 decisions or use an unchecked view for protection flags.
    if type(policy) is not dict or len(policy) > 6 or any(type(k) is not str for k in policy):
        raise InventoryDenied("Expected a plain A018 policy dictionary")
    rules = policy.copy()
    for key in ("readable", "editable", "creatable", "protected"):
        values = rules.get(key)
        if not any(type(values) is kind for kind in (list, tuple, set, frozenset)):
            raise InventoryDenied("Expected explicit A018 path collections")
        if len(values) > _MAX_FILES:
            raise InventoryLimitError("Too many policy paths")
        rules[key] = tuple(values)
        if any(type(p) is not str or len(p) > _MAX_PATH for p in rules[key]):
            raise InventoryDenied("Invalid policy path")

    try:
        for path in paths:
            authorize("read", path, rules)
    except PolicyError:
        raise InventoryDenied("Inventory read not authorized") from None
    if set(paths) != set(rules["readable"]):
        raise InventoryError("Incomplete readable selection")
    return frozenset(rules["protected"])


def _check_path(name: str, selected: dict) -> None:
    # A018 already checked the original spelling, including dot components.
    parts = name.split("/")
    if len(name.encode("utf-8")) > _MAX_PATH or any(len(p.encode("utf-8")) > 255 for p in parts):
        raise InventoryLimitError("Inventory path too long")
    if parts[0].casefold() in {"task.md", "output"} or name.startswith("-"):
        raise InventoryDenied("Reserved inventory path")
    prefix = ""
    for part in parts:
        lower = part.casefold()
        if lower in _BLOCKED or lower.startswith(".env") or lower.endswith(_SUFFIXES):
            raise InventoryDenied("Excluded inventory path")
        if prefix in selected:
            raise InventoryError("A file cannot also be a directory")
        prefix = f"{prefix}/{part}" if prefix else part


def _roles(path: PurePosixPath, language: str | None) -> list[str]:
    """Non-exclusive planning hints only; a test-like name grants no protection."""
    name = path.name.casefold()
    folders = {part.casefold() for part in path.parts[:-1]}
    text = path.as_posix().casefold()
    roles = set()
    if language:
        roles.add("source")
    if name.split(".", 1)[0] in {"readme", "roadmap"}:
        roles.add(name.split(".", 1)[0])
    if (roles & {"readme", "roadmap"} or folders & {"docs", "doc"}
            or path.suffix.casefold() in {".md", ".rst", ".adoc"}):
        roles.add("documentation")
    if (folders & {"test", "tests", "__tests__", "spec"}
            or re.search(r"^test_|(?:_test|\.test|\.spec)\.", name)):
        roles.add("test")
    if name in _MANIFESTS or (name.startswith("requirements") and name.endswith((".txt", ".lock"))):
        roles.add("manifest")
    if (name == "dockerfile" or name.startswith(("dockerfile.", "docker-compose."))
            or name.endswith(".dockerfile") or name in {"compose.yml", "compose.yaml", ".dockerignore"}):
        roles.add("docker")
    if (text.startswith((".github/workflows/", ".circleci/"))
            or name in {".gitlab-ci.yml", ".travis.yml", "jenkinsfile", "azure-pipelines.yml"}):
        roles.add("ci")
    if "mcp" in re.split(r"[^a-z0-9]+", text):
        roles.add("mcp")
    return sorted(roles or {"other"})


def inventory_project(
    blobs: list[_Blob] | tuple[_Blob, ...], *, policy: dict,
    max_files: int = _MAX_FILES, max_bytes: int = MAX_TREE,
) -> dict:
    """Inventory precisely the readable files of one trusted A018 policy.

    Pass the list of (relative POSIX name or PurePosixPath, raw bytes, bool
    executable) triples returned by dot.source_files, not a local root. Use
    a plain policy dict with at most 256 paths per grant. Limits can tighten
    Core's 256 files, 16 MiB/file and 64 MiB total. Empty files are valid.

    Return detached JSON data: files keyed by exact relative name with raw
    SHA-256, byte count, mode flag, policy protection, language and role hints;
    aggregate count, bytes, languages, direct parent directories and the A009
    digest of all fields except digest itself. No bodies, time or host paths.
    This is not provenance, a write grant or proof of a complete Git tree.

    Raise InventoryError on malformed, empty, duplicate or incomplete inputs,
    InventoryDenied on a refused read or preflight, and InventoryLimitError
    on a budget breach. Never skip entries or return a partial result.
    """
    _limits(max_files, max_bytes)
    selected = _selection(blobs, max_files, max_bytes)
    paths = sorted(selected)
    protected = _authorize_selection(paths, policy)
    for name in paths:
        _check_path(name, selected)

    files = {}
    languages, parents = set(), set()
    total = 0
    for name in paths:
        data, executable = selected[name]
        try:
            scan(name.encode("utf-8"))
            scan(data)
        except ValueError:
            raise InventoryDenied("Core preflight refused inventory data") from None
        path = PurePosixPath(name)
        language = LANG.get(path.suffix.casefold())
        if language:
            languages.add(language)
        parents.add(path.parent.as_posix())
        total += len(data)
        files[name] = {
            "sha256": sha256(data).hexdigest(), "bytes": len(data),
            "executable": executable, "protected": name in protected,
            "language": language, "roles": _roles(path, language),
        }

    result = {
        "version": 1, "files": files, "file_count": len(files), "bytes": total,
        "languages": sorted(languages), "structure": sorted(parents),
    }
    result["digest"] = digest(result)
    return result
