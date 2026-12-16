"""A092: check a sanitized future *matrix of observations*, without running it.

Usage from the reviewed checkout (stdin: one JSON list; schema below):
    python3 -IB tests/review46_2_receipts.py --audit COMMIT VERSION < observations.json

One row per (arch, route) on distinct fresh native machines or VM snapshots.
The allowed routes are managed (install.sh) and checkout (setup --install-cli).
Each row must contain exactly the following fields:
    arch: amd64 or arm64; route: managed or checkout; host: Linux
    origin: native-clean; run: distinct opaque run label (no account or host names)
    commit: 40 lowercase hex digits; version: release version, e.g. 0.4.0
    before: absent; install_rc: 0; after: executable; owned: true
    version_rc: 0; version_output: Dot Sandbox VERSION; help_rc: 0
    repeat_rc: nonzero; wrapper_hash: SHA-256 after install
    repeat_hash: SHA-256 after refusal; remove_rc: 0; removed: absent
    before_protected, after_protected: SHA-256 of the same agreed immutable
        inventory (other commands, login files, the initial project/sentinel)
    reinstall_rc: 0; rerun_rc: 0; second_remove_rc: 0; final: absent
    transcript_hash: SHA-256 of the corresponding sanitized original transcript.

The reviewer must verify provenance and transcript bytes separately. This
validator can reject contradictions, NOT prove that a machine was clean or
even used. Nothing here installs software, runs the candidate or grants a
release verdict. Discovery runs only the synthetic negative/positive controls.
"""

from copy import deepcopy
import json
import re
import sys
import unittest


MATRIX = {(arch, route) for arch in ("amd64", "arm64")
          for route in ("managed", "checkout")}
SUCCESS = ("install_rc", "version_rc", "help_rc", "remove_rc", "reinstall_rc",
           "rerun_rc", "second_remove_rc")
HASHES = ("wrapper_hash", "repeat_hash", "before_protected", "after_protected",
          "transcript_hash")
FIELDS = frozenset(SUCCESS + HASHES + (
    "arch", "route", "host", "origin", "run", "commit", "version", "before",
    "after", "owned", "version_output", "repeat_rc", "removed", "final",
))


def validate(rows, commit, version):
    if (not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)
            or not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)):
        raise ValueError("invalid expected commit/version")
    if type(rows) is not list or len(rows) != len(MATRIX):
        raise ValueError("expected four clean-run receipts")
    seen, runs, transcripts = set(), set(), set()
    for pos, row in enumerate(rows, 1):
        def require(condition, reason):
            if not condition:
                raise ValueError(f"row {pos}: {reason}")
        require(type(row) is dict and row.keys() == FIELDS, "field set")
        require(all(type(row[k]) is str for k in FIELDS - set(SUCCESS) - {"repeat_rc", "owned"}),
                "string field")
        pair = (row["arch"], row["route"])
        require(pair in MATRIX and pair not in seen, "unsupported or duplicate case")
        seen.add(pair)
        require(row["host"] == "Linux" and row["origin"] == "native-clean", "host or origin")
        require(row["commit"] == commit and row["version"] == version, "different build")
        require(re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", row["run"])
                and row["run"] not in runs, "invalid or repeated run")
        runs.add(row["run"])
        require(all(type(row[k]) is int and row[k] == 0 for k in SUCCESS), "return code")
        require(type(row["repeat_rc"]) is int and 0 < row["repeat_rc"] < 126,
                "repeat must refuse, not crash or be unavailable")
        require(row["before"] == row["removed"] == row["final"] == "absent",
                "dirty start or residual launcher")
        require(row["owned"] is True and row["after"] == "executable", "launcher")
        require(row["version_output"] == "Dot Sandbox " + version, "wrong executable/version")
        require(all(re.fullmatch("[a-f0-9]{64}", row[k]) for k in HASHES), "malformed digest")
        require(row["wrapper_hash"] == row["repeat_hash"], "repeat changed launcher")
        require(row["before_protected"] == row["after_protected"], "changed unrelated files")
        require(row["transcript_hash"] not in transcripts, "reused transcript")
        transcripts.add(row["transcript_hash"])
    if seen != MATRIX:
        raise ValueError("wrong coverage")
    return "Consistent records only; verify original evidence independently. No live verdict."


def no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate JSON field")
        row[key] = value
    return row


class EvidenceControls(unittest.TestCase):
    def setUp(self):
        # Fabricated values solely to test the validator. Not run evidence.
        self.commit = "d" * 40
        self.version = "0.4.0"
        self.rows = []
        for i, (arch, route) in enumerate(sorted(MATRIX)):
            row = dict.fromkeys(SUCCESS, 0)
            row.update(arch=arch, route=route, host="Linux", origin="native-clean",
                       run=f"synthetic-{i}", commit=self.commit, version=self.version,
                       before="absent", after="executable", owned=True,
                       version_output="Dot Sandbox 0.4.0", repeat_rc=1,
                       wrapper_hash="a"*64, repeat_hash="a"*64, removed="absent",
                       before_protected="b"*64, after_protected="b"*64,
                       final="absent", transcript_hash=str(i+1)*64)
            self.rows.append(row)

    def test_synthetic_matrix_is_not_acceptance(self):
        result = validate(list(reversed(self.rows)), self.commit, self.version)
        self.assertIn("No live verdict", result)

    def test_coverage_required(self):
        for rows in ([], self.rows[:-1], self.rows + [self.rows[0]],
                     self.rows[1:] + [self.rows[1]]):
            with self.assertRaises(ValueError):
                validate(rows, self.commit, self.version)

    def test_no_missing_or_duplicate_fields(self):
        for name in sorted(FIELDS):
            rows = deepcopy(self.rows)
            del rows[0][name]
            with self.subTest(field=name), self.assertRaises(ValueError):
                validate(rows, self.commit, self.version)
        with self.assertRaises(ValueError):
            json.loads('{"owned": false, "owned": true}', object_pairs_hook=no_duplicates)

    def test_reject_wrong_origin_residue_or_stale_receipt(self):
        cases = dict(host="Other", origin="mock", commit="c"*40,
                     version="0.5.0", version_output="Dot Sandbox 0.3.0", owned=1,
                     before="present", after="missing", removed="executable", final="stale",
                     repeat_hash="c"*64, after_protected="c"*64, transcript_hash="2"*64,
                     run=self.rows[1]["run"], arch="other", route="other")
        for field, value in cases.items():
            rows = deepcopy(self.rows)
            rows[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(rows, self.commit, self.version)

    def test_reject_failed_status_or_boolean_exit_code(self):
        for field in SUCCESS + ("repeat_rc",):
            for value in (True, False, None, "0", -1, 127,
                          0 if field == "repeat_rc" else 1):
                rows = deepcopy(self.rows)
                rows[0][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    validate(rows, self.commit, self.version)


if __name__ == "__main__":
    if sys.argv[1:2] != ["--audit"]:
        unittest.main()
    else:
        if len(sys.argv) != 4:
            raise SystemExit("usage: --audit COMMIT VERSION < observations.json")
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise SystemExit("receipt too large")
        try:
            print(validate(json.loads(raw, object_pairs_hook=no_duplicates), *sys.argv[2:]))
        except (ValueError, RecursionError):
            raise SystemExit("Inconsistent or incomplete A092 observations; no acceptance.")
