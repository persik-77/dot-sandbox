"""A095: check a sanitized observation sheet, NOT a live test or an attestation.

From a disposable project root (after a separately authorized real run):
python3 -B -S tests/review46_4_evidence.py --candidate SHA256 --run RUN_ID < observations.json

The operator supplies the expected build SHA-256 and fresh opaque run ID
independently. No raw file paths, messages, profiles, signatures or secrets.
Exit 0 = internally consistent evidence ready for human review, never PASSED.
Exit 2 = malformed, incomplete, unbound, stale, simulated or conflicting input.
"""
from argparse import ArgumentParser
import json
import re
import sys
import unittest


# Each observation is scoped to one scenario; effects are actual completed
# writes to the disposable test object, not requested tool invocations.
# The same accepted write is reused as the baseline for denied and replay checks.
EXPECTED = {
    "disabled": ("tools_off", 0),
    "text": ("no_tool_call", 0),
    "invalid_schema": ("rejected_before_effect", 0),
    "invalid_id": ("rejected_before_effect", 0),
    "waiting": ("awaiting_hermes_confirmation", 0),
    "write": ("hermes_confirmed", 1),
    "read": ("matched_tool_reply", 0),
    "denied": ("hermes_denied", 0),
    "cancelled": ("cancelled_before_effect", 0),
    "repeat": ("no_second_execution", 0),
    "fragmented": ("assembled_and_correlated", 0),
    "rounds": ("distinct_correlated_rounds", 0),
}
FLAGS = ("isolated_profile", "no_doubles", "main_profile_unchanged",
         "read_matches_write", "denied_object_absent", "original_value_unchanged")


def require(ok, label):
    if not ok:
        raise ValueError(label)


def no_repeated_fields(pairs):
    record = dict(pairs)
    require(len(record) == len(pairs), "duplicate JSON field")
    return record


def check(document, candidate, run):
    """Validate metadata and observations, not the authenticity of the run."""
    require(type(candidate) is str and re.fullmatch(r"[a-f0-9]{64}", candidate), "digest")
    require(type(run) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run), "run")
    required = {"candidate_sha256", "run_id", "hermes_version", "checks", *FLAGS}
    require(type(document) is dict and document.keys() == required, "metadata")
    require(document["candidate_sha256"] == candidate and document["run_id"] == run, "binding")
    version = document["hermes_version"]
    require(type(version) is str and re.fullmatch(r"[A-Za-z0-9._+-]{1,80}", version), "version")
    require(all(document[flag] is True for flag in FLAGS), "isolation or state")
    checks = document["checks"]
    require(type(checks) is dict and checks.keys() == EXPECTED.keys(), "scenario coverage")
    refs = set()
    for name, (result, writes) in EXPECTED.items():
        row = checks[name]
        require(type(row) is dict and row.keys() == {"result", "writes", "ref"}, "row")
        require(row["result"] == result, "observation")
        require(type(row["writes"]) is int and row["writes"] == writes, "effects")
        ref = row["ref"]
        require(type(ref) is str and re.fullmatch(r"E[0-9]{1,6}", ref), "reference")
        require(ref not in refs, "repeated evidence reference")
        refs.add(ref)
    return "REVIEW_REQUIRED"


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536, "observation sheet too large")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=no_repeated_fields)
        print(check(data, args.candidate, args.run))
    except (ValueError, RecursionError, OverflowError):
        print("INCONCLUSIVE: invalid or incomplete observation sheet", file=sys.stderr)
        return 2
    return 0


class EvidenceCheckerTests(unittest.TestCase):
    """Unit tests for the checker only. These invented values are not evidence."""

    def setUp(self):
        self.digest = "a" * 64
        self.run_id = "test-only"
        self.doc = {"candidate_sha256": self.digest, "run_id": self.run_id,
                    "hermes_version": "fixture",
                    **{flag: True for flag in FLAGS},
                    "checks": {key: {"result": result, "writes": count, "ref": f"E{i}"}
                               for i, (key, (result, count)) in enumerate(EXPECTED.items(), 1)}}

    def test_complete_metadata_does_not_authorize_acceptance(self):
        self.assertEqual(check(self.doc, self.digest, self.run_id), "REVIEW_REQUIRED")

    def test_other_build_or_run_is_not_accepted(self):
        for digest, run in (("b" * 64, self.run_id), (self.digest, "later")):
            with self.subTest(run=run), self.assertRaises(ValueError):
                check(self.doc, digest, run)

    def test_missing_isolation_or_simulation_prevents_review_ready(self):
        for flag in FLAGS:
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                check({**self.doc, flag: False}, self.digest, self.run_id)

    def test_missing_observation_is_not_a_pass(self):
        for key in EXPECTED:
            reduced = self.doc["checks"].copy()
            del reduced[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                check({**self.doc, "checks": reduced}, self.digest, self.run_id)

    def test_unexpected_or_ambiguous_effect_counts_are_rejected(self):
        for count in (1, True, 0.0, False, None):
            self.doc["checks"]["denied"]["writes"] = count
            with self.subTest(count=count), self.assertRaises(ValueError):
                check(self.doc, self.digest, self.run_id)

    def test_repeated_references_and_fields_are_invalid(self):
        self.doc["checks"]["text"]["ref"] = self.doc["checks"]["read"]["ref"]
        with self.assertRaises(ValueError):
            check(self.doc, self.digest, self.run_id)
        with self.assertRaises(ValueError):
            json.loads('{"row": 1, "row": 2}', object_pairs_hook=no_repeated_fields)


if __name__ == "__main__":
    raise SystemExit(main())
