"""Static project dependencies from an already authorized snapshot, never a checkout.

This is evidence for planning, not a resolver, a build permission or a passed
check. In particular a lock file's presence says nothing about its freshness.
"""

import ast
import hashlib
import json
import re
import tomllib

import policy
from autopilot.contracts import ConflictError, ContractError, PolicyError, digest


__all__ = ("analyze_dependencies", "DependencyError", "DependencyRefused", "DependencyDrift")


class DependencyError(ContractError):
    """Malformed snapshot, manifest, Python source or analysis parameter."""


class DependencyRefused(PolicyError):
    """Unsafe path, source, dependency reference or analysis budget exceeded."""


class DependencyDrift(ConflictError):
    """The selected Core dependency files differ from the expected inventory."""


# Match init_wizard.DEPS without importing its CLI (which mutates sys.path).
_LOCK = {
    "requirements.txt": "requirements.lock", "pyproject.toml": "requirements.lock",
    "package.json": "package-lock.json", "Cargo.toml": "Cargo.lock", "go.mod": "go.sum",
}
_OPAQUE = frozenset({"tsconfig.json", "go.sum", "package-lock.json", "Cargo.lock"})
_CORE = frozenset(_LOCK) | _OPAQUE | {"requirements.lock"}
_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
_PIN = re.compile(r"(" + _NAME + r")==([A-Za-z0-9][A-Za-z0-9_.+!-]*)(?:\s+--hash=sha256:[a-f0-9]{64})+")
_VERSION = r"(?:===|==|~=|!=|<=|>=|<|>)\s*[A-Za-z0-9][A-Za-z0-9_.+!*-]*"
_LIMIT = 4096


def _path(path: str) -> None:
    if type(path) is not str or not path or len(path) > 512:
        raise DependencyError("Expected a nonempty relative path of at most 512 characters")
    if not path.isprintable() or "\\" in path or ":" in path or path.startswith("-"):
        raise DependencyRefused("Unsafe snapshot path")
    for item in path.casefold().split("/"):
        if (item in ("", ".", "..", ".docker", ".gitmodules", "auth", "endpoint.private")
                or item != item.strip() or item in policy.DENIED or item in policy.IGNORED
                or item.startswith(".env") or item.endswith((".token", *policy.SUFFIXES))):
            raise DependencyRefused("Unsafe or excluded snapshot component")


def _snapshot(files: dict) -> tuple[dict, dict]:
    if type(files) is not dict or not files:
        raise DependencyError("Expected a nonempty plain dictionary of selected files")
    if len(files) > 256:
        raise DependencyRefused("Too many selected files")
    for path in files:
        _path(path)
    sources, hashes = {}, {}
    size = 0
    for path, content in sorted(files.items()):
        if type(content) is not bytes and type(content) is not str:
            raise DependencyError("Expected bytes or text for each file")
        if len(content) > 1024 * 1024:
            raise DependencyRefused("File exceeds the analysis limit")
        try:
            raw = content if type(content) is bytes else content.encode("utf-8")
            text = raw.decode("utf-8")
        except UnicodeError:
            raise DependencyError("Expected valid UTF-8 content") from None
        size += len(raw)
        if len(raw) > 1024 * 1024 or size > 8 * 1024 * 1024:
            raise DependencyRefused("Snapshot exceeds the byte limit")
        try:
            policy.scan(path.encode("utf-8"))
            policy.scan(raw)
        except ValueError:
            raise DependencyRefused("Source preflight refused the snapshot") from None
        sources[path] = text
        hashes[path] = hashlib.sha256(raw).hexdigest()
    return sources, hashes


def _check_expected(expected: dict | None, actual: dict) -> None:
    if expected is None:
        return
    if type(expected) is not dict or len(expected) > 256:
        raise DependencyError("Expected a plain dictionary of Core dependency hashes")
    for path, value in expected.items():
        _path(path)
        if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
            raise DependencyError("Expected lowercase SHA-256 dependency hashes")
    if actual != expected:
        raise DependencyDrift("Dependency file set or content changed; inspect the snapshot again")


def _object(value) -> dict:
    if type(value) is not dict:
        raise DependencyError("Expected a dependency table")
    return value


def _unique(pairs) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DependencyError("Duplicate JSON key")
        result[key] = value
    return result


def _strings(value) -> list:
    if type(value) is not list or any(type(item) is not str for item in value):
        raise DependencyError("Expected an array of dependency strings")
    return value


def _package(name: str) -> str:
    if len(name) > 214 or not re.fullmatch(_NAME, name):
        raise DependencyError("Invalid distribution or group name")
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement(entry: str, group: str):
    """Recognize registry requirements only. Never evaluate environment markers."""
    if len(entry) > 2048:
        raise DependencyRefused("Requirement exceeds the analysis limit")
    entry = entry.strip()
    if entry.startswith("-") or any(c in entry for c in "@/\\:$"):
        raise DependencyRefused("Options, includes and direct references are not allowed")
    req, sep, marker = entry.partition(";")
    if sep and not re.fullmatch(r"""[a-zA-Z0-9_. '"><=()!,+-]{1,512}""", marker.strip()):
        raise DependencyError("Unsupported requirement marker")
    match = re.fullmatch(r"(" + _NAME + r")\s*(\[[a-zA-Z0-9_., -]+\])?\s*(.*)", req.strip())
    if not match:
        raise DependencyError("Malformed Python requirement")
    name, extras, constraint = match.groups()
    if constraint and not re.fullmatch(_VERSION + r"(?:\s*,\s*" + _VERSION + r")*", constraint):
        raise DependencyError("Malformed Python version constraint")
    return "python", group, _package(name), (extras or "") + constraint, marker.strip()


def _python(filename: str, text: str):
    if filename.endswith(".lock"):
        # Same strict one-line, exact, hashed wheel format as build_env.validated_lock.
        if not text.isascii() or len(text) > 128 * 1024:
            raise DependencyError("Invalid Python lock encoding or size")
        lines = [s.strip() for s in text.splitlines() if s.strip() and not s.lstrip().startswith("#")]
        if not 1 <= len(lines) <= 200:
            raise DependencyError("Expected 1 to 200 hashed lock entries")
        for line in lines:
            match = _PIN.fullmatch(line)
            if not match:
                raise DependencyError("Expected an exact pin with SHA-256 hashes")
            yield "python", "locked", _package(match[1]), "==" + match[2], ""
    elif filename.endswith(".txt"):
        for line in re.sub(r"\\\r?\n[ \t]*", " ", text).splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                line = re.split(r"\s+#", line, 1)[0].strip()
                hashed = _PIN.fullmatch(line)
                if hashed:
                    line = hashed[1] + "==" + hashed[2]
                yield _requirement(line, "runtime")
    else:
        metadata = tomllib.loads(text)
        project = _object(metadata.get("project", {}))
        dynamic = _strings(project.get("dynamic", []))
        if {"dependencies", "optional-dependencies"} & set(dynamic):
            raise DependencyRefused("Dynamic dependencies need explicit review")
        if "poetry" in _object(metadata.get("tool", {})) and not project:
            raise DependencyError("Poetry-only metadata is not supported")
        for entry in _strings(project.get("dependencies", [])):
            yield _requirement(entry, "runtime")
        build = _object(metadata.get("build-system", {}))
        for entry in _strings(build.get("requires", [])):
            yield _requirement(entry, "build")
        for group, values in sorted(_object(project.get("optional-dependencies", {})).items()):
            for entry in _strings(values):
                yield _requirement(entry, "optional:" + _package(group))


def _registry_version(value) -> str:
    if type(value) is not str or not value.strip():
        raise DependencyError("Expected a nonempty registry version")
    if not re.fullmatch(r"[a-zA-Z0-9~^*<>=.,+|!_ -]{1,256}", value):
        raise DependencyRefused("Unsupported version or non-registry reference")
    return value.strip()


def _node(text: str):
    data = _object(json.loads(text, object_pairs_hook=_unique))
    for group in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        for name, value in sorted(_object(data.get(group, {})).items()):
            if len(name) > 214 or not re.fullmatch(r"(?:@" + _NAME + r"/)?" + _NAME, name):
                raise DependencyError("Invalid npm package name")
            yield "npm", group, name, _registry_version(value), ""


def _cargo(text: str):
    data = tomllib.loads(text)
    for section, table in (("", data), ("workspace:", _object(data.get("workspace", {})))):
        for group in ("dependencies", "build-dependencies", "dev-dependencies"):
            for name, value in sorted(_object(table.get(group, {})).items()):
                if isinstance(value, dict):
                    if {"path", "git", "registry", "workspace"} & value.keys():
                        raise DependencyRefused("Cargo source override or inheritance needs review")
                    name = value.get("package", name)
                    value = value.get("version")
                if type(name) is not str or len(name) > 214 or not re.fullmatch(_NAME, name):
                    raise DependencyError("Invalid Cargo package name")
                yield "cargo", section + group, name, _registry_version(value), ""
    if {"target", "patch", "replace"} & data.keys():
        raise DependencyRefused("Conditional Cargo dependencies or overrides need review")


def _go(text: str):
    block = False
    for line in text.splitlines():
        content, _, comment = line.partition("//")
        parts = content.split()
        if not parts:
            continue
        if not block:
            if parts[0] in ("replace", "exclude"):
                raise DependencyRefused("Go dependency overrides need review")
            if parts[0] != "require":
                continue
            if parts == ["require", "("]:
                block = True
                continue
            parts = parts[1:]
        elif parts == [")"]:
            block = False
            continue
        if (len(parts) != 2 or len(parts[0]) > 256
                or not all(re.fullmatch(_NAME, item) for item in parts[0].split("/"))
                or not re.fullmatch(r"v[0-9][a-zA-Z0-9.+-]{0,127}", parts[1])):
            raise DependencyError("Invalid Go requirement")
        yield "go", "indirect" if comment.strip() == "indirect" else "direct", *parts, ""
    if block:
        raise DependencyError("Unclosed Go require block")


def _packages(filename: str, text: str):
    try:
        if filename == "package.json":
            yield from _node(text)
        elif filename == "Cargo.toml":
            yield from _cargo(text)
        elif filename == "go.mod":
            yield from _go(text)
        elif filename not in _OPAQUE:
            yield from _python(filename, text)
    except (DependencyError, DependencyRefused):
        raise
    except (ValueError, RecursionError, OverflowError):
        raise DependencyError("Malformed or too deeply nested dependency manifest") from None


def _imports(path: str, text: str, sources: dict, provided: frozenset | None):
    """Report syntactic imports, never load a module or consult the running interpreter."""
    try:
        tree = ast.parse(text, filename="<snapshot>")
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        raise DependencyError("Invalid or overly complex Python source") from None
    parent = path.split("/")[:-1]
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        level = getattr(node, "level", 0)
        if level:
            # One dot starts in the containing package. Never escape the snapshot.
            roots = [parent[:len(parent) - level + 1]] if level <= len(parent) else []
        else:
            roots = [parent, [], ["src"]]
        for alias in node.names:
            if isinstance(node, ast.Import):
                module, child = alias.name, ""
            else:
                module, child = node.module or "", alias.name
            if len(module) + len(child) + level > 512:
                raise DependencyRefused("Import name exceeds the analysis limit")
            name = "." * level + (module or child)
            candidates = [module] if module else []
            if child and child != "*":
                candidates.insert(0, module + "." + child if module else child)
            targets = (
                target
                for root in roots for candidate in candidates
                for stem in ["/".join([*root, *candidate.split(".")])]
                for target in (stem + "/__init__.py", stem + ".py")
                if target in sources
            )
            target = next(targets, None)
            if target:
                kind = "local"
            elif level:
                kind = "unresolved_relative"
            elif provided is None:
                kind = "unverified"
            else:
                kind = "provided" if module.partition(".")[0] in provided else "missing"
            yield path, node.lineno, name, kind, target


def analyze_dependencies(
    files: dict[str, bytes | str], *,
    expected_dependencies: dict[str, str] | None = None,
    provided_modules: frozenset[str] | None = None,
) -> dict:
    """Return detached, sorted JSON data for an authorized selection of regular files.

    Pass a plain dict from relative POSIX paths to UTF-8 bytes or exact text.
    No filesystem access, installation, script execution or network is performed.
    The caller owns commit, symlink and read-policy checks before supplying bytes.

    'dependencies' is the Core path -> SHA-256 map (raw bytes). A non-None
    expected_dependencies, even {}, must match it exactly. Additional named
    requirements files are tracked separately. 'snapshot_sha256' covers every
    input file via the canonical path -> SHA-256 map, not the environment.
    'packages' records static registry declarations, not resolved versions.
    'hash_only' identifies unparsed configuration/locks; 'without_lock' denotes
    absent sibling lock files, not a verdict on reproducibility.

    'python_imports' gives source-to-file candidates (parent, root, src).
    Nonlocal absolute imports stay unverified unless provided_modules supplies
    the target's complete set of top-level names, including its standard library.
    A missing name is a planning hint, not proof of a failing runtime import.
    Distribution names are not assumed to be import names.

    Raises DependencyError for invalid/empty input or malformed supported data,
    DependencyRefused for unsafe inputs or exceeded limits (256 files, 1 MiB
    each, 8 MiB total, 4096 observations), DependencyDrift for inventory drift.
    """
    if provided_modules is not None:
        if (type(provided_modules) is not frozenset or len(provided_modules) > _LIMIT
                or any(type(name) is not str or len(name) > 256 or not name.isidentifier()
                       for name in provided_modules)):
            raise DependencyError("Expected a bounded frozenset of top-level module names")
    sources, hashes = _snapshot(files)
    dependencies = {p: h for p, h in hashes.items() if p.rpartition("/")[2] in _CORE}
    _check_expected(expected_dependencies, dependencies)

    supplemental, opaque, unlocked = {}, [], []
    packages, imports = set(), set()
    observations = 0
    for path, text in sources.items():
        folder, slash, filename = path.rpartition("/")
        if filename.endswith(".py"):
            for row in _imports(path, text, sources, provided_modules):
                observations += 1
                if observations > _LIMIT:
                    raise DependencyRefused("Too many dependency observations")
                imports.add(row)
            continue
        if filename not in _CORE:
            if not re.fullmatch(r"requirements[-.][a-zA-Z0-9_-]+\.(txt|lock)", filename):
                continue
            supplemental[path] = hashes[path]
        if filename in _OPAQUE:
            opaque.append(path)
            continue
        companion = _LOCK.get(filename, filename.removesuffix(".txt") + ".lock")
        if not filename.endswith(".lock") and folder + slash + companion not in hashes:
            unlocked.append(path)
        for row in _packages(filename, text):
            observations += 1
            if observations > _LIMIT:
                raise DependencyRefused("Too many dependency observations")
            packages.add((path, *row))

    return {
        "snapshot_sha256": digest(hashes),
        "dependencies": dependencies,
        "supplemental": supplemental,
        "hash_only": opaque,
        "without_lock": unlocked,
        "packages": [
            dict(path=path, ecosystem=eco, group=group, name=name, constraint=spec, marker=marker)
            for path, eco, group, name, spec, marker in sorted(packages)
        ],
        "python_imports": [
            dict(path=path, line=line, name=name, kind=kind, target=target)
            for path, line, name, kind, target in sorted(imports)
        ],
    }
