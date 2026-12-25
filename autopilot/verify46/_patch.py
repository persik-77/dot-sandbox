"""Verify the relationship between the frozen trees and the exact patch bytes.

This is deliberately *not* a general Git implementation. Only same-path
UTF-8 text edits, ordinary file creations and explicitly expected deletions
are supported. Refuse aliases, links, renames, binary/mode changes and unknown
metadata. A stage export (patch_paths) still refuses deletions. In
addition to this local check, a trusted, isolated replay port must independently
return the very same tree from only the baseline and patch.
"""

from hashlib import sha1, sha256
from io import BytesIO
import re

from autopilot.contracts import digest
from autopilot.workspace_tree import Workspace, _File, _check_tree, _names, _path
from policy import MAX_FILE, MAX_TREE, patch_scan, scan

from ._schema import count, raw_hash, require


def freeze(files, limit=MAX_TREE):
    """Detach a trusted regular-file inventory before using any of its data."""
    require(type(files) is dict and 1 <= len(files) <= 256, "invalid file inventory")
    inventory = files.copy()
    require(1 <= len(inventory) <= 256, "invalid file inventory")
    total = 0
    entries = []
    for path, pair in inventory.items():
        # Use the same lexical exclusions, limits, and alias rules as A032.
        require(type(path) is str and _path(path) == path, "invalid file name")
        require(type(pair) is tuple and len(pair) == 2, "invalid blob")
        body, executable = pair
        require(type(body) is bytes and type(executable) is bool, "invalid regular file")
        total += len(body)
        require(total <= min(limit, MAX_TREE), "tree too large")
        scan(body)
        entries.append((path, body, executable))
    _check_tree(tuple(inventory), ())
    return tuple(sorted(entries))


def fingerprint(tree):
    return digest({path: {"sha256": raw_hash(body), "executable": executable}
                   for path, body, executable in tree})


def baseline(workspace, protected):
    require(type(workspace) is Workspace, "expected A032 workspace")
    count(workspace.workspace_bytes)
    # A frozen dataclass alone does not ensure A032's preparation invariants.
    # In particular, membership in a string would authorize substrings.
    for scope in (workspace.editable, workspace.creatable):
        require(type(scope) is tuple and _names(scope, scope=True) == scope,
                "invalid workspace grants")
    entries = workspace._entries
    require(type(entries) is tuple and 1 <= len(entries) <= 256
            and all(type(e) is _File and type(e.path) is str and type(e.sha256) is str
                    for e in entries), "invalid baseline inventory")
    tree = freeze({e.path: (e.data, e.executable) for e in entries}, workspace.workspace_bytes)
    names = tuple(p for p, _, _ in tree)
    require(names == workspace.files and set(workspace.editable) <= set(names)
            and type(workspace.total_bytes) is int
            and workspace.total_bytes == sum(len(e.data) for e in entries)
            and all(raw_hash(e.data) == e.sha256 for e in entries)
            and fingerprint(tree) == workspace.baseline_digest, "baseline manifest changed")
    _check_tree(names + workspace.creatable, tuple(p for p, _, _ in protected))
    return tree


def changes(workspace, original, candidate):
    old = {p: (body, mode) for p, body, mode in original}
    changed = {}
    require(old.keys() <= {p for p, _, _ in candidate}, "deletion not granted")
    for path, body, mode in candidate:
        before = old.get(path)
        if before == (body, mode):
            continue
        if before is None:
            require(path in workspace.creatable and not mode, "creation not granted")
        else:
            require(path in workspace.editable and mode == before[1], "edit not granted")
        changed[path] = (before, body)
    require(changed, "empty candidate")
    return changed


_HUNK = re.compile(rb"@@ -([0-9]{1,9})(?:,([0-9]{1,9}))? "
                   rb"\+([0-9]{1,9})(?:,([0-9]{1,9}))? @@[^\n]*\n")
_INDEX = re.compile(rb"index ([a-f0-9]{4,64})\.\.([a-f0-9]{4,64})(?: (100644|100755))?\n")


def _blob_id(data, width):
    """Match Git's object format, not a bare digest of the file payload."""
    require(width in (40, 64), "unsupported object format")
    algorithm = sha1 if width == 40 else sha256
    state = algorithm(usedforsecurity=False)
    state.update(b"blob %d\0" % len(data))
    state.update(data)
    return state.hexdigest().encode()


def _file_headers(stream, path, *, deleted=None, empty=False):
    """Read one file header. deleted is the exact mode of an expected deletion."""
    line = stream.readline()
    created = line == b"new file mode 100644\n"
    if created:
        line = stream.readline()
    elif deleted:
        require(line == b"deleted file mode " + deleted + b"\n", "invalid deletion mode")
        line = stream.readline()
    index = None
    if line.startswith(b"index "):
        index = _INDEX.fullmatch(line)
        require(index, "invalid index metadata")
        if empty:
            return created, index
        line = stream.readline()
    require(not empty, "missing index metadata")
    name = b"/dev/null" if created else b"a/" + path.encode()
    require(line == b"--- " + name + b"\n"
            and stream.readline() == (b"+++ /dev/null\n" if deleted else b"+++ b/" + path.encode() + b"\n"),
            "invalid file header")
    return created, index


def patch_paths(patch):
    """Project exact names from the digest-bound, verified same-path diff.

    Hunk data always starts with a marker. A name can itself contain ' b/',
    so split the header into equal byte lengths instead of splitting on spaces.
    No report or runner-supplied path list participates in this projection.
    """
    prefix = b"diff --git a/"
    paths = []
    stream = BytesIO(patch)
    for line in stream:
        if not line.startswith(b"diff --git "):
            require(paths and line.startswith((b"+", b"-", b" ", b"@@ ", b"\\")),
                    "unexpected patch metadata")
            continue
        require(line.startswith(prefix) and line.endswith(b"\n") and len(paths) < 256,
                "invalid patch header")
        pair = line[len(prefix):-1]
        width = (len(pair) - 3) // 2
        require(0 < width <= 4095 and pair[width:] == b" b/" + pair[:width],
                "invalid patch paths")
        path = _path(pair[:width].decode("utf-8"))
        _file_headers(stream, path)
        require(_HUNK.fullmatch(stream.readline()), "missing text hunk")
        paths.append(path)
    require(paths, "missing patch paths")
    _check_tree(tuple(paths), ())
    return sorted(paths)


def _same(old, new):
    line = old.readline()
    require(line and line == new.readline(), "unaccounted file content")


def _hunks(stream, old, new):
    """Compare every hunk and every untouched byte against both snapshots."""
    line = stream.readline()
    old_pos = new_pos = 0
    require(line.startswith(b"@@ "), "missing text hunk")
    while line.startswith(b"@@ "):
        header = _HUNK.fullmatch(line)
        require(header, "invalid hunk header")
        start, removed, target, added = (int(n or b"1") for n in header.groups())
        gap = start - bool(removed) - old_pos
        require(gap >= 0 and gap == target - bool(added) - new_pos, "invalid hunk position")
        for _ in range(gap):
            _same(old, new)
        old_pos += gap + removed
        new_pos += gap + added
        modified = False
        while removed or added:
            entry = stream.readline()
            marker = entry[:1]
            require(marker in (b" ", b"+", b"-") and entry.endswith(b"\n"), "invalid patch line")
            value = entry[1:]
            if stream.getbuffer()[stream.tell():stream.tell() + 1] == b"\\":
                require(stream.readline() == b"\\ No newline at end of file\n" and len(value) > 1)
                value = value[:-1]
            if marker != b"+":
                require(removed > 0 and old.readline() == value, "patch preimage mismatch")
                removed -= 1
            if marker != b"-":
                require(added > 0 and new.readline() == value, "patch postimage mismatch")
                added -= 1
            modified |= marker != b" "
        require(modified, "empty hunk")
        line = stream.readline()
    while old.tell() < old.getbuffer().nbytes:
        _same(old, new)
    require(not new.read(1), "unaccounted file content")
    return line


def verify_patch(patch, changed, *, source_commit):
    require(type(patch) is bytes and 0 < len(patch) <= MAX_FILE, "invalid patch")
    patch_scan(patch)
    stream = BytesIO(patch)
    expected = {f"diff --git a/{path} b/{path}\n".encode(): path for path in changed}
    header = stream.readline()
    while header:
        require(header in expected, "unapproved or duplicate patch path")
        path = expected.pop(header)
        before, body = changed[path]
        mode = b"100755" if before and before[1] else b"100644"
        # Git writes no hunks when it creates or deletes an empty file.
        empty = (before is None and body == b"") or (body is None and before[0] == b"")
        created, index = _file_headers(stream, path, deleted=mode if body is None else None, empty=empty)
        require(created == (before is None), "invalid creation mode")
        if index:
            require(index[3] in (None, mode), "invalid index metadata")
            width = len(source_commit)
            old_id = _blob_id(before[0], width) if before else b"0" * width
            new_id = b"0" * width if body is None else _blob_id(body, width)
            require(old_id.startswith(index[1]) and new_id.startswith(index[2]),
                    "index differs from actual blobs")
        header = stream.readline() if empty else _hunks(
            stream, BytesIO(before[0] if before else b""), BytesIO(body or b""))
    require(not expected, "missing patch path")
