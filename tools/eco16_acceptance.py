"""Eco16 read-only acceptance ledger. Never approves a release or runs tests.

Trusted, frozen tools/ kit outside the target, with validate_deploy15ze.py.
Input-only and new-candidate modes are explicit; neither repairs old evidence.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


# Retention floor for THIS additive series only, never a new candidate approval.
INPUT_INDEX = "dadf02f70fd89647168332204fc0a9ab9da21b56a269b3828ebcb0bc4554b36c"
VERIFIER = "676a9b402c72754d48fd156cf1c2dc36096dcd97835857e139edaf0cf48374e5"
DRIVER = "tests/run_j4_5_all.py"
J4_NEW = re.compile(r"tests/test_j4_[1-6]_[a-zA-Z0-9_]+\.py")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def load_verifier(checkout):
    # The operator must trust the external kit, not code in the checkout.
    here = Path(__file__).resolve(strict=True).parent
    target = checkout.resolve(strict=True)
    require(not here.is_relative_to(target), "use a trusted external kit")
    source = here / "validate_deploy15ze.py"
    require(not source.is_symlink() and source.is_file()
            and source.stat().st_nlink == 1 and source.stat().st_size <= 1024 * 1024
            and sha256(source.read_bytes()).hexdigest() == VERIFIER
            and not (here / "__pycache__").exists() and sys.pycache_prefix is None
            and "validate_deploy15ze" not in sys.modules
            and list(here.glob("validate_deploy15ze*")) == [source],
            "unexpected verifier or cache")
    sys.path.append(str(here))
    try:
        import validate_deploy15ze as gate
    finally:
        sys.path.pop()
    require(Path(gate.__file__).resolve(strict=True) == source, "wrong verifier")
    return gate


def j4_projection(rows, expected):
    # Match the runner's exclusions exactly. Never prune the actual checkout.
    names = sorted(n for n in rows if n != DRIVER and not J4_NEW.fullmatch(n))
    digest = sha256("".join(n + "\n" for n in names).encode("ascii")).hexdigest()
    return {"paths": "MATCH" if digest == expected else "BLOCKED",
            "count": len(names), "expected_count": 256, "sha256": digest}


def inspect(gate, checkout, index, *, input_only, manifest=None, approved=None):
    """gate is the trusted, unchanged validator. No deserialized PASS reports."""
    require(type(input_only) is bool, "explicit scope required")
    if input_only:
        require(manifest is None and approved is None, "ambiguous input mode")
        manifest, approved = index, INPUT_INDEX
    else:
        require(manifest is not None and approved is not None and approved != INPUT_INDEX,
                "separate candidate manifest and reviewed digest required")
    root, index, manifest = (p.absolute() for p in (checkout, index, manifest))
    require(all(p.anchor == "/" and ".." not in p.parts for p in (root, index, manifest))
            and not index.is_relative_to(root) and not manifest.is_relative_to(root),
            "external canonical evidence required")
    original = gate.external(index)
    base = gate.parse(original[0], INPUT_INDEX)
    require(len(base) == 368, "incomplete eco16 baseline")
    evidence = original if input_only else gate.external(manifest)
    rows = gate.parse(evidence[0], approved)
    # Keep both scans, path/alias checks, 357 required paths, 185 protected
    # entries, J4 controls and independent historical pin comparison intact.
    raw = gate.verify(root, manifest, approved)
    require(original == gate.external(index) and evidence == gate.external(manifest),
            "evidence changed")
    return _separate(gate, base, rows, raw, input_only, approved)


def _separate(gate, base, rows, raw, input_only, approved):
    exact = raw["candidate"] == "MATCH"
    lost = sorted(base.keys() - rows.keys())
    altered = sorted(n for n in base.keys() & rows.keys() if base[n] != rows[n])
    retained = exact and not lost and not altered
    current = {
        "input_retained": "MATCH" if retained else "BLOCKED",
        "omitted_from_manifest": lost, "repinned_in_manifest": altered,
        "additions_to_input": sorted(rows.keys() - base.keys()),
        "candidate_bytes": "NOT_RUN" if input_only else "MATCH" if retained else "BLOCKED",
        "reviewer_identity_verified": False, "delivery_completeness": "UNVERIFIED",
    }
    # Both the frozen test and the recipe are unchanged whenever retained.
    # This is a static contradiction, not an observed unittest failure.
    conflict = retained and {"rc-lifecycle.py", "release_pack.py",
                             "tests/test_finish15nextzf_relocation.py"} <= base.keys()
    current["root_glob_conflict"] = "rc-lifecycle.py" if conflict else None
    current["acceptance"] = "BLOCKED" if not retained or conflict else "NOT_RUN"
    projection = (j4_projection(rows, gate.ADDITIONS[gate.HISTORY + "j4-input.paths"])
                  if exact else {"paths": "NOT_CHECKED", "count": None})
    history = {"review46": raw["review46"], "j4_projection": projection,
               "j4_controls_matched": raw["j4_controls_matched"],
               "snapshot_test": "NOT_RUN", "launcher_cycles": "NOT_RUN",
               "j4_runner": "NOT_RUN"}
    blocks = []
    if raw["review46"]["bytes"] != "MATCH":
        blocks.append("history.review46")
    if not raw["review46"]["launcher_pin_matches"]:
        blocks.append("history.launcher_pin")
    if projection["paths"] == "BLOCKED":
        blocks.append("history.j4_paths")
    if raw["j4_controls_matched"] != 113:
        blocks.append("current.j4_controls")
    if not retained:
        blocks.append("current.input_retention_or_comparison")
    if conflict:
        blocks.append("current.root_glob_conflict")
    if input_only:
        blocks.append("current.no_candidate_review")
    return {"comparison_scope": "input" if input_only else "candidate",
            "manifest_sha256": approved, "validator_bytes_only": raw,
            "history": history, "current": current, "blocks": blocks}


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        require(getattr(namespace, self.dest) is None, "repeated option")
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, action=Once, required=True)
    cli.add_argument("--input-index", type=Path, action=Once, required=True)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--input-only", action=Once, nargs=0)
    group.add_argument("--manifest", type=Path, action=Once)
    cli.add_argument("--sha256", action=Once)
    result = {"scope": "eco16_static_only", "release": "HOLD",
              "release_authorized": False, "tests_executed": 0,
              "not_run": ["release_tests", "package_verification", "preflight",
                          "clean", "switch", "core", "deployment", "live"]}
    try:
        args = cli.parse_args(argv)
        require(sys.platform == "linux" and sys.version_info >= (3, 11)
                and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
                and not sys.flags.optimize, "requires Linux Python 3.11+ -I -B -S without -O")
        input_only = args.input_only is True
        require(input_only == (args.sha256 is None), "invalid digest mode")
        gate = load_verifier(args.checkout)
        result.update(inspect(gate, args.checkout, args.input_index, input_only=input_only,
                              manifest=args.manifest, approved=args.sha256))
    except (ValueError, KeyError, OSError, RuntimeError, ImportError) as exc:
        result.update(error=str(exc), comparison_scope="NOT_CHECKED")
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 1  # A completed HOLD is not a successful release gate.


if __name__ == "__main__":
    sys.exit(main())
