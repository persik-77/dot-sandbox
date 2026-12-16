"""Read-only comparison of three different scopes. Does not run the checkout.

Use this script and its history directory from an independently trusted copy.
Run on a clean, frozen, isolated export, not a live working directory.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys


HISTORY = "docs/autopilot/sha-history/"
ROOT = Path(__file__).resolve().parents[1]
ANCHORS = {
    # Canonical serialization of the 31 original PINS, not a new product pin.
    "review46.sha256": "776dee899672fd0014963657c650ce8a82faacaa3c353469beb6e7a384ecedab",
    # Existing run_j4_5_all.PATHS and test_j4_3_integrity.ANCHOR respectively.
    "j4-input.paths": "2e771b4dd412d48bd44568c43cf4519b5c1c81930e6b26214b70d7a95e86dd70",
    "j4-controls.sha256": "843e570022acf144836e6278594844ed633fb1f1756a2cc07e517ff83913f556",
    # Measured input only; neither reviewed release bytes nor a candidate pin.
    "checkout15w.sha256": "1f94df6afd56a0cc1e4c3aaf54c1ff2960fcb19255bf260f9c12a694db6721b6",
}
J4_PROTECTED = "501e03c8545b26a076d182a68d9b91e67b9e5b9edc3c86a5e06ac55a19b8d7ad"
LIMIT = 16 * 1024**2
HEX = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[.A-Za-z0-9_][.A-Za-z0-9_+-]*")


def digest(data):
    return sha256(data).hexdigest()


def encode(rows):
    return "".join(f"{rows[name]}  {name}\n" for name in sorted(rows)).encode("ascii")


def parse(raw, expected):
    """No normalized CRLF, escaped names, duplicates, alias paths or partial records."""
    if not HEX.fullmatch(expected) or digest(raw) != expected:
        raise ValueError("manifest digest mismatch")
    rows = {}
    for line in raw.decode("ascii").splitlines():
        value, sep, name = line.partition("  ")
        if (not sep or not HEX.fullmatch(value) or len(name) > 1024
                or any(p in (".", "..") or not NAME.fullmatch(p) for p in name.split("/"))):
            raise ValueError("invalid manifest record")
        rows[name] = value
    if not rows or len(rows) > 4096 or raw != encode(rows):
        raise ValueError("expected unique, sorted SHA256SUMS with final LF")
    return rows


def read(path, directory=None):
    """Read regular files only, never devices, links or unbounded streams."""
    info = os.stat(path, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
        raise ValueError(f"unsafe file: {path}")
    def stamp(st):
        return st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if stamp(os.fstat(fd)) != stamp(info):
            raise ValueError(f"file changed before read: {path}")
        data = stream.read(LIMIT + 1)
        after = os.stat(path, dir_fd=directory, follow_symlinks=False)
        if (len(data) != info.st_size or stamp(os.fstat(fd)) != stamp(info)
                or stamp(after) != stamp(info)):
            raise ValueError(f"file changed during read: {path}")
        return data


def history():
    directory = ROOT / HISTORY
    if directory.resolve(strict=True) != directory:
        raise ValueError("indirect history directory")
    pins, controls, source = (parse(read(directory / name), ANCHORS[name])
                              for name in ("review46.sha256", "j4-controls.sha256",
                                           "checkout15w.sha256"))
    paths = read(directory / "j4-input.paths")
    if digest(paths) != ANCHORS["j4-input.paths"]:
        raise ValueError("J4 path anchor mismatch")
    names = paths.decode("ascii").splitlines()
    tests = [n for n in names if n.startswith("tests/")]
    protected = "".join(f"{n[6:]}\t{controls[n]}\n" for n in tests).encode("ascii")
    if (len(pins) != 31 or len(names) != 256 or len(tests) != 110
            or len(controls) != 113 or len(source) != 319 or digest(protected) != J4_PROTECTED
            or not set(pins) <= set(names) <= set(source)
            or any(source.get(n) != v for n, v in controls.items())):
        raise ValueError("inconsistent historical projections")
    return pins, controls, source


def inventory(root, approved):
    """Reject unlisted paths before opening them. Do not follow directory aliases."""
    if root.resolve(strict=True) != Path(os.path.abspath(root)):
        raise ValueError("indirect checkout")
    folders = {str(p) for n in approved for p in Path(n).parents}
    observed = {}

    def walk(path, parent=None, prefix=""):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            for entry in sorted(os.listdir(fd)):
                name = prefix + entry
                if name in folders:
                    walk(entry, fd, name + "/")
                elif name in approved:
                    observed[name] = digest(read(entry, fd))
                else:
                    raise ValueError(f"unlisted entry: {name}")
        finally:
            os.close(fd)

    walk(root)
    return observed


def drift(expected, seen):
    return sorted(name for name, value in expected.items() if seen.get(name) != value)


def compare(expected, seen, candidate):
    pins, controls, source = history()
    immutable = {n: v for n, v in source.items()
                 if n.startswith("tests/") or Path(n).name.startswith("test_")}
    if candidate:
        immutable.update({HISTORY + name: value for name, value in ANCHORS.items()})
    changed = drift(expected, seen)
    absent = sorted(set(source) - set(seen))
    extras = sorted(set(seen) - set(expected))
    tests = drift(immutable, seen)
    old = drift(pins, seen)
    blocked = bool(changed or absent or extras or tests or old)
    return {
        "scope": "candidate" if candidate else "checkout15w",
        "expected_sha256": digest(encode(expected)),
        "observed_sha256": digest(encode(seen)),
        "observed_files": len(seen),
        "manifest_mismatches": changed, "unlisted": extras,
        "missing_source_files": absent,
        "changed_since_input": sorted(n for n in source.keys() & seen.keys()
                                      if source[n] != seen[n]),
        "added_since_input": sorted(set(seen) - set(source)),
        "protected_mismatches": tests,
        "j4_controls_matched": len(controls) - len(drift(controls, seen)),
        "review46_matched": len(pins) - len(old),
        "review46_mismatches": old,
        "launcher_pin_matches": "install46.sh" not in old,
        "byte_check": "BLOCKED" if blocked else "MATCH",
        "release_tests": "NOT_RUN",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--checkout", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", action="store_true", help="compare only the original input")
    mode.add_argument("--manifest", type=Path, help="external full candidate SHA256SUMS")
    parser.add_argument("--sha256", help="independently reviewed candidate manifest digest")
    args = parser.parse_args(argv)
    if args.input == (args.sha256 is not None):
        parser.error("--sha256 is required with --manifest and forbidden with --input")
    try:
        expected = history()[2] if args.input else parse(read(args.manifest), args.sha256)
        seen = inventory(args.checkout, expected)
        report = compare(expected, seen, not args.input)
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(json.dumps({"byte_check": "BLOCKED", "release_tests": "NOT_RUN",
                          "error": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True))
    return int(report["byte_check"] != "MATCH")


if __name__ == "__main__":
    sys.exit(main())
