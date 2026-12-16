"""Read-only explanation of eco16's review46.tsv, not a release validator.

Linux Python 3.11+ -I -B -S. Run this tool beside a separately trusted
validate_deploy15ze.py OUTSIDE the frozen checkout. Supply --checkout and
--input (the original external eco16 INPUT.sha256). No checkout imports.
The two eco16 digests below identify evidence, NOT approved product bytes.
"""
import argparse
import ast
import importlib.util
import json
from hashlib import sha256
from pathlib import Path
import re
import sys


TABLE = "review46.tsv"
REVIEW = "docs/autopilot/sha-history/review46.sha256"
CHECKOUT = "docs/autopilot/sha-history/checkout15w.sha256"
SNAPSHOT = "tests/review46_6_snapshot.py"
CYCLE = "tests/review46_2_cycle.py"
INSTALLER = "install46.sh"
TABLE_SHA = "8538a8adf309e997ca9fa9b6c5aed4bde26574d11096b7d55cd71e534a806d77"
INPUT_SHA = "dadf02f70fd89647168332204fc0a9ab9da21b56a269b3828ebcb0bc4554b36c"
HEADER = "path\tReview46\tcheckout15w\tbaseline\tinput\tfinal\told_bytes_present"
STABLE = "ALREADY_DIFFERENT_AT_15W_STABLE_THROUGH_FINAL"
LATER = "ALREADY_DIFFERENT_AT_15W_CHANGED_AGAIN_BY_BASELINE"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def reader():
    """Reuse the existing checked file reader and canonical SHA256SUMS parser."""
    path = Path(__file__).resolve().with_name("validate_deploy15ze.py")
    require(not path.is_symlink() and path.is_file() and sha256(path.read_bytes()).hexdigest()
            == "676a9b402c72754d48fd156cf1c2dc36096dcd97835857e139edaf0cf48374e5",
            "expected the trusted, unchanged deploy15ze reader beside this tool")
    spec = importlib.util.spec_from_file_location("eco16_trusted_reader", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def literal(raw, name):
    """Only called on the two immutable historical tests, never imported."""
    values = [node.value for node in ast.parse(raw).body
              if isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name]
    require(len(values) == 1, "expected one literal " + name)
    node = values[0]
    value = ast.literal_eval(node)
    if isinstance(node, ast.Dict):
        require(len(value) == len(node.keys), "duplicate literal key")
    return value


def old_hits(index, pins, table):
    """Digest locations anywhere in a stated inventory, not a disk search."""
    lost = {pins[path] for path in table}
    return sorted(path for path, digest in index.items() if digest in lost)


def rows(raw, pins, checkout):
    """The allowed paths come from the old controls, NOT the TSV."""
    lines = raw.decode("ascii").split("\n")
    expected = sorted(p for p in pins if pins[p] != checkout[p])
    require(len(expected) == 18 and len(lines) == len(expected) + 2
            and lines[0] == HEADER and lines[-1] == "", "bad TSV framing or coverage")
    result = {}
    for number, (path, line) in enumerate(zip(expected, lines[1:-1], strict=True), 2):
        fields = line.split("\t")
        require(len(fields) == 7 and fields[0] == path, f"bad TSV path/order at {number}")
        _, old, earlier, baseline, source, final, present = fields
        require(all(re.fullmatch("[0-9a-f]{64}", s) for s in fields[1:6]),
                f"bad TSV digest at {number}")
        require(old == pins[path] and earlier == checkout[path], f"wrong history: {path}")
        require(baseline == source == final and final != old, f"stage conflict: {path}")
        require(present == "False" and old not in checkout.values(),
                f"old byte evidence conflict: {path}")
        result[path] = {
            "line": number, "Review46": old, "checkout15w": earlier,
            "baseline": baseline, "input": source, "final": final,
            "old_bytes_present_tsv": present == "True",
            "class": STABLE if earlier == baseline else LATER,
        }
    return result


def history(gate, read):
    pins = gate.parse(read(REVIEW), gate.ADDITIONS[REVIEW])
    checkout = gate.parse(read(CHECKOUT), gate.ADDITIONS[CHECKOUT])
    require(len(pins) == 31 and len(checkout) == 319 and pins.keys() <= checkout.keys(),
            "incomplete historical inventories")
    for path, key, expected in ((SNAPSHOT, "PINS", pins), (CYCLE, "PIN", pins[INSTALLER])):
        data = read(path)
        require(gate.digest(data) == checkout[path] and literal(data, key) == expected,
                "changed historical source: " + path)
    raw = read(TABLE)
    require(gate.digest(raw) == TABLE_SHA, "changed review46.tsv")
    return pins, rows(raw, pins, checkout), checkout


def check_input(index, pins, table, evidence):
    """Verify links to the supplied inventory, not authorship or a release."""
    require(len(index) == 368 and set(evidence) == {TABLE, REVIEW, CHECKOUT, SNAPSHOT, CYCLE}
            and all(index.get(p) == digest for p, digest in evidence.items()),
            "inconsistent eco16 evidence inventory")
    for path, old in pins.items():
        expected = table[path]["final"] if path in table else old
        require(index.get(path) == expected, "eco16 inventory conflict: " + path)
        if path in table:
            require(old not in index.values(), "old digest listed under another path: " + path)


def classify(pins, table, observed):
    require(pins.keys() == observed.keys() and all(
        isinstance(d, str) and re.fullmatch("[0-9a-f]{64}", d) for d in observed.values()),
        "expected all 31 observations")
    details = []
    for path, old in sorted(pins.items()):
        row = table.get(path)
        expected = old if row is None else row["final"]
        details.append({
            "path": path, "Review46": old, "tsv": row, "observed": observed[path],
            "matches_review46": old == observed[path],
            "changed_since_eco16_input": observed[path] != expected,
        })
    missed = [d["path"] for d in details if not d["matches_review46"]]
    drift = [d["path"] for d in details if d["changed_since_eco16_input"]]
    return {
        "historical_input": {"status": "BLOCKED" if table else "MATCH",
                             "matched": len(pins) - len(table),
                             "mismatches": sorted(table),
                             "classes": {key: [p for p in sorted(table)
                                               if table[p]["class"] == key]
                                         for key in (STABLE, LATER)}},
        "observed_review46": {"status": "BLOCKED" if missed else "MATCH",
                              "matched": len(pins) - len(missed), "mismatches": missed,
                              "installer_pin_matches": INSTALLER not in missed},
        "changed_since_eco16_input": drift,
        "details": details,
    }


def audit(gate, root, manifest):
    root, manifest = root.absolute(), manifest.absolute()
    require(all(p.anchor == "/" and ".." not in p.parts for p in (root, manifest)),
            "indirect location")
    require(not manifest.is_relative_to(root), "INPUT.sha256 must be external")
    original = gate.external(manifest)
    index = gate.parse(original[0], INPUT_SHA)
    records = {}

    def read(path):
        data, identity = gate.external(root / path)
        records[path] = (gate.digest(data), identity)
        return data

    pins, table, checkout = history(gate, read)
    evidence = {path: pair[0] for path, pair in records.items()}
    check_input(index, pins, table, evidence)
    for path in pins:
        read(path)
    observed = {path: records[path][0] for path in pins}
    result = classify(pins, table, observed)
    for path, pair in records.items():
        data, identity = gate.external(root / path)
        require((gate.digest(data), identity) == pair, "file changed: " + path)
    require(gate.external(manifest) == original, "INPUT.sha256 changed")
    result.update(evidence_sha256=evidence, input_sha256=INPUT_SHA,
                  old_digests_listed={"checkout15w_319": old_hits(checkout, pins, table),
                                      "eco16_input_368": old_hits(index, pins, table)})
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, action="append", required=True)
    cli.add_argument("--input", type=Path, action="append", required=True)
    args = cli.parse_args(argv)
    report = {"scope": "eco16_review46_history_only", "history": "NOT_CHECKED",
              "release_authorized": False, "tests": "NOT_RUN",
              "all_checkout_bytes_verified": False, "provenance": "UNKNOWN"}
    try:
        require(sys.platform == "linux" and sys.version_info >= (3, 11)
                and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
                and not sys.flags.optimize, "requires Linux Python 3.11+ -I -B -S without -O")
        require(len(args.checkout) == len(args.input) == 1, "repeated argument")
        root = args.checkout[0]
        require(not Path(__file__).resolve().is_relative_to(root.resolve(strict=True)),
                "use an independent trusted copy outside the checkout")
        report.update(audit(reader(), root, args.input[0]))
        report["history"] = report["historical_input"]["status"]
        code = int(report["history"] != "MATCH" or bool(report["changed_since_eco16_input"]))
    except (OSError, ValueError, KeyError, RuntimeError, SyntaxError, ImportError) as error:
        report["error"] = str(error)
        code = 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
