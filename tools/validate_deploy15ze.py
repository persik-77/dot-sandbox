"""Verify deploy15ze candidate bytes ONLY. No checkout imports, writes or test runs.

Use an independently trusted copy OUTSIDE the frozen clean export, on Linux:
  python3 -I -B -S /trusted/validate_deploy15ze.py --checkout /frozen/candidate \
      --manifest /review/SHA256SUMS --sha256 <digest-from-independent-review>
The review must cover every path, including additions. Never derive --sha256
from the checkout or supplied file during verification. The CLI cannot prove
who supplied the digest. MATCH is not permission to install or publish.
Exit 0: exact current byte comparison; 1: mismatch; 2: invalid/unsafe input
or --plan. Review46 retains its own verdict and is never repinned.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys


HISTORY = "docs/autopilot/sha-history/"
PROTECTED_J4 = "501e03c8545b26a076d182a68d9b91e67b9e5b9edc3c86a5e06ac55a19b8d7ad"
REPAIR15Z = "qa/repair15z/1/out/files/verify_repair15z_1.py"
# Retention floor ONLY, not a release manifest. checkout15w supplies 319 paths
# and 147 immutable controls. These 38 subsequent input files (including the
# unchanged four history anchors from audit_finish15y) must also survive.
ADDITIONS = {
    "docs/autopilot/finish15y-hermes.md": "e13cb5558e8f47acbdd211cd0366d5a231ad365b4064b9376a5cba6fe7f042ef",
    "docs/autopilot/personal-bridge.md": "595850e32a6b9f5b5912c9e2a47b1eed8304ffcc7a24e615185444ed776c280b",
    "docs/autopilot/sha-history.md": "aba69d8a68b2420ff641a2d16fd265970917fa303541b52537280354e50df4c8",
    "docs/autopilot/sha-history/checkout15w.sha256": "1f94df6afd56a0cc1e4c3aaf54c1ff2960fcb19255bf260f9c12a694db6721b6",
    "docs/autopilot/sha-history/j4-controls.sha256": "843e570022acf144836e6278594844ed633fb1f1756a2cc07e517ff83913f556",
    "docs/autopilot/sha-history/j4-input.paths": "2e771b4dd412d48bd44568c43cf4519b5c1c81930e6b26214b70d7a95e86dd70",
    "docs/autopilot/sha-history/review46.sha256": "776dee899672fd0014963657c650ce8a82faacaa3c353469beb6e7a384ecedab",
    "docs/hermes-tools/bridge-live-check.md": "d461db63004e2a942656addffa2320efb08f114466eb44e2ec15414b5b5cb160",
    "qa/merge15za/README.md": "7781aefb663720bc51a961388c440017912e6fb3b658aa1157061c56eafc5bd6",
    "qa/merge15za/select_cases.py": "b73190be274e97bebd89a15b67702329c58c9570c0cf1aac8b098a734f2d3435",
    "qa/merge15za/selection.tsv": "57262249b92a3f1beea0ba732e8079d42d21ed71ae2dc339b94e04db90c77b50",
    REPAIR15Z: "95ed4dc11e344ccae4b8d9ebdad470eb26968e708db6219b6c0ebb4cf7330377",
    "tests/audit_finish15y.py": "b3a5e1ab1897b9d258d1c29273c7770d7407d00f067588dacdbdc6f14f1d5bd4",
    "tests/audit_repair15z_4.py": "2947061cbf4f986e94cf355ad42103adef76396c44f59282faa0612a3b373d65",
    "tests/finish15y_6_integrate.py": "8818cdedade1456167e3103ad6d9552ad454c67356e61a67ed92cf5aef152f3b",
    "tests/test_finish15y_1_release.py": "db4684283662cbfb544c1f49bbc4f28910023432809204e415fc9568de73c1aa",
    "tests/test_finish15y_6_integrate.py": "b91be4665c0695bc0c92d55882f4f24aec20e694eaa47849c82a06e51c473871",
    "tests/test_finish15y_9_1.py": "f53bec99ae16a0ca4a5dc2fbddfc63e7efb037b0cde1a8e31d9fe5c2d2fd51fb",
    "tests/test_finish15y_cycle.py": "31873cf19b7904a430101fb64ce11735388a60d00732d2b1c88eec23aa47cad8",
    "tests/test_finish15y_install.py": "3302c3465ee32e8c900f9a0c8c7b45473428aed2c12d38173386d267ebe3b2e3",
    "tests/test_finish15y_integrity.py": "039c487f41b31058c778c6b717659a101b3a43ebfa4a82cae45c01aef5651fda",
    "tests/test_finish15y_watcher.py": "8dea791cf20644234582b44a5dc94eb916c403bc778eb8b623c41f6ec95a4d15",
    "tests/test_merge15za_2.py": "cff4a98d9368d1c7416f6ec39941bd2ead64f2c29050ac6bb20a6552ad22f4a3",
    "tests/test_merge15za_3.py": "f827c6a77448a3c076fcc225b3abfb1f76c3d2f9aa58f98f6e6d6a2a188e38df",
    "tests/test_merge15za_watcher.py": "345b8b7ec0f199a1b451f4e2bb790682615acfb298ca74629e6a2a1bb88e9ed0",
    "tests/test_repair15z_4.py": "7d5a3167d916ef3c60bde4ed492cf7f7c29761a029e2fd7e55a02930c94a2d13",
    "tests/test_repair15z_a016.py": "0fd5e59a44590631c2516c9a296b4b3335a9e600aa5625fc9b83009702e36956",
    "tests/test_repair15z_preflight.py": "7ac88de444711b0ed989325fc122b363fabb08358ec047b65d2803200afdadfe",
    "tests/test_y9_2_bridge_handoff.py": "cccadb1dc615994ef4c22dd23df7d12ef7ee068a068d9e74d706e2c23bb19e5a",
    "tests/test_y9_3_personal.py": "b3ea88e60640214c325786f13dd665251018070afc4a37b37017a348af590345",
    "tests/test_y9_4_public.py": "7da6539d455824f8ed47841149105f1a5b1cbdd72ca2ba7366b3ae1f42b33252",
    "tests/test_y9_5_hermes.py": "b2a969a6427dd5054bcde8eb1f579479322f227a757a73790c24338fb339cca9",
    "tests/test_y9_6_bridge_tools.py": "9db96f467b671505ee55468049f5b9987af4bdd2286b6362a74381c0ef0790a9",
    "tools/check_merge15za_1.py": "4cc390442878a18072ff3299c7b3ad4b495118a7f4cb0491e05bc9f07585b69a",
    "tools/merge15za_1.sha256": "5d6509eb56310d74496578599d03c863c2719441db109c7cfba079af79b4d2e2",
    "tools/merge15za_1.tsv": "fbeb1521d689208bcd6ed6d759b3c08a1eaffcbf62ae498b961dced831c6eb38",
    "watcher/tests/test_merge15za_queue.py": "aa7a91502c42034427bf4a85c02b298392febc345eee2d0c6b4701f9e4b39050",
    "watcher/tests/test_repair15z_queue.py": "186794f0d412fcfc655140f67b76c5d35886f8665c635545d05aa4c967983c37",
}
LIMIT = 16 * 1024**2
HEX = re.compile(r"[0-9a-f]{64}")
COMPONENT = re.compile(r"[.A-Za-z0-9_][.A-Za-z0-9_+-]{0,254}")
STATE = {".", "..", ".git", ".hg", ".svn", ".venv", ".env", ".pytest_cache",
         "__pycache__", ".mypy_cache", ".tox"}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def digest(data):
    return sha256(data).hexdigest()


def encode(rows):
    return "".join(f"{rows[n]}  {n}\n" for n in sorted(rows)).encode("ascii")


def parse(raw, approved):
    """Only sorted, unique, canonical SHA256SUMS of raw file bytes."""
    require(isinstance(approved, str) and HEX.fullmatch(approved)
            and digest(raw) == approved, "external digest absent or mismatched")
    rows = {}
    for line in raw.decode("ascii").splitlines():
        value, sep, name = line.partition("  ")
        parts = name.split("/")
        require(sep and HEX.fullmatch(value) and len(name) <= 1024 and len(parts) <= 64
                and all(COMPONENT.fullmatch(p) and p not in STATE for p in parts)
                and not name.endswith((".pyc", ".pyo")), "unsafe manifest record")
        require(name not in rows and len(rows) < 4096, "duplicate or excessive manifest")
        rows[name] = value
    require(rows and raw == encode(rows), "noncanonical manifest, including order or LF")
    require(not any(str(p) in rows for n in rows for p in Path(n).parents),
            "file/directory collision")
    return rows


def stamp(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size,
            st.st_mtime_ns, st.st_ctime_ns)


def info(parent, name):
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


@contextmanager
def directory(path):
    """Traverse each component by descriptor; do not resolve linked ancestors."""
    require(path.is_absolute() and ".." not in path.parts, "indirect input path")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    # Ancestors are used only for traversal, never opened for listing.
    fd = os.open("/", os.O_PATH | flags)
    try:
        for part in path.parts[1:]:
            old, fd = fd, os.open(part, os.O_PATH | flags, dir_fd=fd)
            os.close(old)
        old, fd = fd, os.open(".", os.O_RDONLY | flags, dir_fd=fd)
        os.close(old)
        yield fd
    finally:
        os.close(fd)


def regular(parent, name, device=None):
    before = info(parent, name)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
            and before.st_size <= LIMIT and (device is None or before.st_dev == device),
            "unsafe file: " + name)
    key = stamp(before)
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        require(stamp(os.fstat(fd)) == key, "file replaced: " + name)
        data = stream.read(LIMIT + 1)
        require(len(data) == before.st_size and stamp(os.fstat(fd)) == key
                and stamp(info(parent, name)) == key, "file changed: " + name)
    return data, key


def external(path):
    with directory(path.parent) as parent:
        return regular(parent, path.name)


def scan(root, approved):
    """Never read unlisted content. Unexpected empty directories also count."""
    folders = {str(p) for name in approved for p in Path(name).parents}
    observed, history, stamps, extra = {}, {}, {}, []
    total = 0

    def visit(fd, prefix, device):
        nonlocal total
        start = stamp(os.fstat(fd))
        stamps[prefix] = start
        entries = sorted(os.listdir(fd))
        require(len(entries) <= 8192, "excessive entries")
        for entry in entries:
            name = prefix + entry
            if name in folders:
                before = info(fd, entry)
                require(stat.S_ISDIR(before.st_mode) and before.st_dev == device,
                        "unsafe directory: " + name)
                child = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    require(stamp(os.fstat(child)) == stamp(before), "directory replaced")
                    visit(child, name + "/", device)
                    require(stamp(info(fd, entry)) == stamp(before), "directory changed")
                finally:
                    os.close(child)
            elif name in approved:
                data, stamps[name] = regular(fd, entry, device)
                total += len(data)
                require(total <= 128 * 1024**2, "oversize candidate")
                observed[name] = digest(data)
                if name.startswith(HISTORY) and name in ADDITIONS:
                    history[name] = data
            else:
                extra.append(name)
        require(start == stamp(os.fstat(fd)) and entries == sorted(os.listdir(fd)),
                "directory drift: " + prefix)

    with directory(root) as fd:
        visit(fd, "", os.fstat(fd).st_dev)
    return observed, history, stamps, sorted(extra)


def protection(history):
    """Parse historical data only after matching the immutable anchors."""
    def original(name):
        key = HISTORY + name
        require(key in history and digest(history[key]) == ADDITIONS[key],
                "missing or changed history: " + key)
        return history[key]

    source, controls, pins = (parse(original(name), ADDITIONS[HISTORY + name])
                              for name in ("checkout15w.sha256", "j4-controls.sha256",
                                           "review46.sha256"))
    paths = original("j4-input.paths").decode("ascii").splitlines()
    tests = [n for n in paths if n.startswith("tests/")]
    j4 = "".join(f"{n[6:]}\t{controls[n]}\n" for n in tests).encode("ascii")
    protected = {n: v for n, v in source.items()
                 if n.startswith("tests/") or Path(n).name.startswith("test_")}
    require(len(pins) == 31 and len(paths) == 256 and len(tests) == 110
            and len(controls) == 113 and digest(j4) == PROTECTED_J4
            and set(pins) <= set(paths) <= source.keys()
            and controls.items() <= protected.items()
            and len(source) == 319 and len(protected) == 147 and len(ADDITIONS) == 38
            and not source.keys() & ADDITIONS.keys(), "inconsistent historical controls")
    return source.keys() | ADDITIONS.keys(), protected | ADDITIONS, pins, controls


def differences(expected, observed):
    return sorted(n for n, v in expected.items() if observed.get(n) != v)


def repair_aliases(paths):
    """The relocated verifier has one reserved name, never a fallback location."""
    basename = REPAIR15Z.rsplit("/", 1)[1]
    return {path for path in paths if path != REPAIR15Z
            and basename in path.casefold().split("/")}


def compare(expected, observed, extra, history):
    required, protected, pins, controls = protection(history)
    missing = sorted((required | expected.keys()) - observed.keys())
    changed = sorted(n for n in expected.keys() & observed.keys()
                     if expected[n] != observed[n])
    unlisted = sorted(set(extra) | (observed.keys() - expected.keys()))
    damaged = sorted(set(differences(protected, observed))
                     | repair_aliases(expected) | repair_aliases(observed))
    old = differences(pins, observed)
    exact = not (missing or changed or unlisted or damaged)
    return {
        "candidate": "MATCH" if exact else "BLOCKED",
        "expected_files": len(expected), "compared_files": len(observed),
        "missing": missing, "changed": changed, "unlisted": unlisted,
        "protected_mismatches": damaged,
        "additional_paths": sorted(expected.keys() - required),
        "j4_controls_matched": len(controls) - len(differences(controls, observed)),
        "review46": {"bytes": "BLOCKED" if old else "MATCH",
                     "matched": len(pins) - len(old), "mismatches": old,
                     "launcher_pin_matches": "install46.sh" not in old},
    }


def verify(checkout, manifest, approved):
    root, path = checkout.absolute(), manifest.absolute()
    require(".." not in root.parts and ".." not in path.parts
            and root.anchor == "/" and path.anchor == "/", "noncanonical location")
    require(not path.is_relative_to(root), "manifest must be external")
    require(not Path(__file__).resolve(strict=True).is_relative_to(root),
            "run a separately trusted verifier outside the checkout")
    raw, identity = external(path)
    expected = parse(raw, approved)
    require(ADDITIONS.items() <= expected.items(), "required input controls absent or changed")
    require(not repair_aliases(expected), "ambiguous repair15z verifier path")
    first = scan(root, expected)
    observed, history, _, extra = first
    report = compare(expected, observed, extra, history)
    require(first == scan(root, expected), "checkout changed during verification")
    require((raw, identity) == external(path), "external manifest changed")
    return report


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        require(getattr(namespace, self.dest) is None, "repeated " + option_string)
        setattr(namespace, self.dest, values)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, action=Once, required=True)
    cli.add_argument("--manifest", type=Path, action=Once, required=True)
    cli.add_argument("--sha256", action=Once, required=True)
    cli.add_argument("--plan", action="store_true", help="static comparison, always exit 2")
    report = {"scope": "deploy15ze_bytes_only", "candidate": "BLOCKED",
              "review46": {"bytes": "NOT_CHECKED"}, "tests_executed": 0,
              "release_tests": "NOT_RUN", "release_authorized": False,
              "reviewer_identity_verified": False}
    code = 2
    try:
        args = cli.parse_args(argv)
        require(sys.platform == "linux" and sys.version_info >= (3, 11)
                and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
                and not sys.flags.optimize, "requires Linux Python 3.11+ -I -B -S, no -O")
        report.update(verify(args.checkout, args.manifest, args.sha256))
        report.update(manifest_sha256=args.sha256, plan_only=args.plan)
        if not args.plan:
            code = int(report["candidate"] != "MATCH")
    except (ValueError, KeyError, OSError, RuntimeError) as error:
        report["error"] = str(error)
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
