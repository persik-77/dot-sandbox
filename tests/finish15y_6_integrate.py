r"""Read-only coverage accounting for finish15y. Run with Python -I -B -S.

Never imports the checkout or runs subprocesses. Supply a frozen, reviewed tree
and a digest obtained independently from its sorted SHA256SUMS ("hash  path\n").
No evidence => a NOT_RUN plan. Evidence is UTF-8 JSON with exactly two fields:
{"sha256": "<tree>", "cases": {"relative/path.py::Class.method": "PASS", ...}}.
A PASS entry requires one completed test with an explicit positive result;
skips, absent dependencies and prohibited operations are NOT_RUN. The caller
must verify the evidence origin: checking coverage is NOT attesting execution.
Live, installer, signing, transport and production approval are separate gates.
"""
import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


STATES = ("PASS", "FAIL", "NOT_RUN")
FLOORS = {"unit": 1509, "review46": 135, "watcher": 119, "examples": 5, "ci": 25}
SCRIPTS = ("tests/integration.py", "smoke.py", "examples/profile-smoke.py")
MAX_BYTES = 16 * 1024 * 1024
HEX = re.compile("[0-9a-f]{64}")
J3_LOADER = "5de81b7605dad86a407e9f7964d96365b6072bab8ac0d3048bb7ddd3579380c9"


def family(path):
    if path.startswith("tests/") and Path(path).match("review46_*.py"):
        return "review46"
    if path.startswith("tests/") and Path(path).match("test_*.py"):
        return "unit"
    if path.startswith("watcher/") and Path(path).match("test_*.py"):
        return "watcher"
    if path.startswith("examples/") and Path(path).match("test_*.py"):
        return "examples"
    if path.startswith("tests/") and path.endswith("_integration.py"):
        return "ci"
    return None


def methods(name, data):
    """Count methods, not subtests, comments, fixtures or generated mock suites."""
    found = []
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.parse(data, filename=name).body:
        if isinstance(node, kinds):
            if node.name.startswith("test"):
                raise ValueError(f"{name}: top-level test requires explicit review")
            # The protected J3 loader returns standard_tests without explicit -k.
            # Its two standalone process phases are NOT ordinary test methods.
            if node.name == "load_tests" and (
                    name != "tests/test_j3_6_recovery.py" or hashlib.sha256(data).hexdigest() != J3_LOADER):
                raise ValueError(f"{name}: dynamic discovery needs explicit review")
        if isinstance(node, ast.ClassDef):
            for fn in node.body:
                if isinstance(fn, kinds) and fn.name.startswith("test"):
                    if isinstance(fn, ast.AsyncFunctionDef):
                        raise ValueError(f"{name}: async test requires explicit review")
                    found.append(f"{name}::{node.name}.{fn.name}")
    if not found or len(set(found)) != len(found):
        raise ValueError(f"{name}: missing or duplicate method IDs")
    return sorted(found)


def read_regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
        raise ValueError(f"unverified regular file: {path.name}")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError(f"input replaced: {path.name}")
        data = stream.read(MAX_BYTES + 1)
    after = path.lstat()
    if (len(data) != info.st_size or not os.path.samestat(info, after)
            or info.st_mtime_ns != after.st_mtime_ns or info.st_ctime_ns != after.st_ctime_ns):
        raise ValueError(f"input changed: {path.name}")
    return data


def inventory(root, sha256):
    if not isinstance(sha256, str) or not HEX.fullmatch(sha256):
        raise ValueError("reviewed SHA256 required")
    if not stat.S_ISDIR(root.lstat().st_mode) or root.resolve(strict=True) != root.absolute():
        raise ValueError("expected a frozen checkout directory")
    hashes, groups = {}, {}

    def stop(err):
        raise err

    for folder, dirs, names in os.walk(root, onerror=stop, followlinks=False):
        for name in dirs:
            if not stat.S_ISDIR((Path(folder) / name).lstat().st_mode):
                raise ValueError("directory link")
        for name in names:
            path = Path(folder) / name
            short = path.relative_to(root).as_posix()
            if any(ch in short for ch in "\r\n\t\\"):
                raise ValueError("ambiguous path")
            data = read_regular(path)
            hashes[short] = hashlib.sha256(data).hexdigest()
            group = family(short)
            if group:
                for key in methods(short, data):
                    groups[key] = group
    rows = "".join(f"{hashes[p]}  {p}\n" for p in sorted(hashes))
    if hashlib.sha256(rows.encode("utf-8")).hexdigest() != sha256:
        raise ValueError("checkout does not match the reviewed manifest digest")
    counts = Counter(groups.values())
    if not set(SCRIPTS) <= hashes.keys() or any(counts[g] < k for g, k in FLOORS.items()):
        raise ValueError("checkout15w method coverage or an external script is missing")
    return dict(sorted(groups.items()))


def unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate evidence key")
    return values


def evidence(raw, sha256, ids):
    report = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if (not isinstance(report, dict) or set(report) != {"sha256", "cases"}
            or report["sha256"] != sha256 or not HEX.fullmatch(sha256)):
        raise ValueError("missing, stale or invalid evidence header")
    rows = report["cases"]
    if not ids or len(ids) != len(set(ids)) or not isinstance(rows, dict) or rows.keys() != set(ids):
        raise ValueError("missing or extra case")
    if any(v not in STATES for v in rows.values()):
        raise ValueError("unsupported case result")
    return rows


def summary(sha256, groups, rows):
    if (not groups or set(groups) != set(rows) or any(v not in STATES for v in rows.values())
            or not set(groups.values()) <= set(FLOORS)):
        raise ValueError("incomplete or invalid coverage")

    def count(keys):
        values = Counter(rows[k] for k in keys)
        return {state: values[state] for state in STATES}

    counts = count(groups)
    incomplete = counts["FAIL"] or counts["NOT_RUN"]
    result = {
        "sha256": sha256, "counts": counts, "methods": len(rows),
        "groups": {g: count(k for k in groups if groups[k] == g) for g in FLOORS},
        "scripts_not_checked": list(SCRIPTS), "release_authorized": False,
        "j3_process_phases_not_checked": ["j3_issue", "j3_resume"],
        "coverage": "BLOCKED" if incomplete else "ALL_LISTED_METHODS_PASS",
    }
    return result, 2 if counts["NOT_RUN"] else int(counts["FAIL"] != 0)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, required=True)
    cli.add_argument("--sha256", required=True)
    cli.add_argument("--evidence", type=Path)
    opt = cli.parse_args(argv)
    try:
        groups = inventory(opt.checkout, opt.sha256)
        if opt.evidence is None:
            rows = dict.fromkeys(groups, "NOT_RUN")
        else:
            rows = evidence(read_regular(opt.evidence), opt.sha256, groups)
        result, code = summary(opt.sha256, groups, rows)
        if opt.evidence is None:
            result["plan"] = {"sha256": opt.sha256, "cases": rows}
    except (OSError, ValueError, SyntaxError, RuntimeError) as err:
        result, code = {"coverage": "BLOCKED", "error": str(err), "release_authorized": False}, 2
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
