"""Read-only relocation regressions; no product import or archive extraction.

Run from the merged trusted kit, or pass --validator <trusted replacement>
and --source <frozen tree> under python3 -I -B -S.  MATCH below is only
about a synthetic fixture.  It never authorizes or approves the checkout.
"""
import argparse
import ast
from hashlib import sha256
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


KIT = Path(__file__).resolve().parents[1]
SOURCE = KIT
VALIDATOR = KIT / "tools/validate_deploy15ze.py"
if __name__ == "__main__":
    cli = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    cli.add_argument("--source", type=Path, default=SOURCE)
    cli.add_argument("--validator", type=Path, default=VALIDATOR)
    args, sys.argv[1:] = cli.parse_known_args()
    SOURCE, VALIDATOR = args.source.absolute(), args.validator.absolute()

spec = importlib.util.spec_from_file_location("relocation_validator", VALIDATOR)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

OLD = "verify_repair15z_1.py"
NEW = "qa/repair15z/1/out/files/verify_repair15z_1.py"
PIN = "95ed4dc11e344ccae4b8d9ebdad470eb26968e708db6219b6c0ebb4cf7330377"
WRONG = sha256(b"not the retained verifier\n").hexdigest()
HISTORY = "docs/autopilot/sha-history/"


def sums(data):
    return {name: digest for digest, name in
            (line.split("  ", 1) for line in data.decode("ascii").splitlines())}


def manifest(rows):
    return "".join(f"{rows[n]}  {n}\n" for n in sorted(rows)).encode("ascii")


class Relocation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = {HISTORY + n: gate.external(SOURCE / HISTORY / n)[0]
                       for n in ("checkout15w.sha256", "j4-controls.sha256",
                                 "j4-input.paths", "review46.sha256")}
        cls.fixture = sums(cls.history[HISTORY + "checkout15w.sha256"]) | gate.ADDITIONS

    def reject_before_scan(self, rows):
        # Even a matching external digest cannot legitimize an alias or repin.
        raw = manifest(rows)
        with (patch.object(gate, "external", return_value=(raw, (1,))),
              patch.object(gate, "scan", side_effect=AssertionError) as scan,
              self.assertRaises(ValueError)):
            gate.verify(Path("/fixture"), Path("/manifest"), sha256(raw).hexdigest())
        scan.assert_not_called()

    def test_retained_bytes_at_the_only_supported_path(self):
        self.assertEqual(len(gate.ADDITIONS), 38)
        self.assertEqual(gate.ADDITIONS.get(NEW), PIN)
        self.assertNotIn(OLD, gate.ADDITIONS)
        self.assertEqual(len(self.fixture), 357)
        self.assertEqual(sha256(gate.external(SOURCE / NEW)[0]).hexdigest(), PIN)
        self.assertFalse(any(p.name.casefold() == OLD for p in SOURCE.iterdir()))
        actual, history, _, extra = gate.scan(SOURCE, self.fixture)
        self.assertEqual(actual.get(NEW), PIN)
        self.assertEqual(actual.keys(), self.fixture.keys())
        self.assertFalse(any(Path(p).name.casefold() == OLD for p in extra))
        report = gate.compare(self.fixture, actual, extra, history)
        self.assertEqual(report["protected_mismatches"], [])
        self.assertEqual(report["j4_controls_matched"], 113)
        raw = history[HISTORY + "review46.sha256"]
        self.assertEqual(sha256(raw).hexdigest(),
                         "776dee899672fd0014963657c650ce8a82faacaa3c353469beb6e7a384ecedab")
        pins = sums(raw)
        self.assertEqual(len(pins), 31)
        different = sorted(n for n, digest in pins.items() if actual.get(n) != digest)
        self.assertIn("install46.sh", different)
        self.assertEqual(report["review46"], {
            "bytes": "BLOCKED", "matched": 31 - len(different),
            "mismatches": different, "launcher_pin_matches": False,
        })

    def test_only_the_synthetic_manifest_matches(self):
        rows = self.fixture | {"tests/test_verify_repair15z_1.py": WRONG}
        raw = manifest(rows)
        with (patch.object(gate, "external", return_value=(raw, (1,))),
              patch.object(gate, "scan", return_value=(rows, self.history, {}, [])) as scan):
            report = gate.verify(Path("/fixture"), Path("/manifest"), sha256(raw).hexdigest())
        self.assertEqual(scan.call_count, 2)
        self.assertEqual(report["candidate"], "MATCH")
        self.assertEqual(report["review46"]["bytes"], "BLOCKED")
        self.assertEqual(report["additional_paths"], ["tests/test_verify_repair15z_1.py"])

    def test_missing_or_moved_again_is_not_a_fallback(self):
        absent = self.fixture.copy()
        del absent[NEW]
        for alternative in ({}, {OLD: PIN}, {"qa/other/" + OLD: PIN}, {NEW.upper(): PIN}):
            with self.subTest(alternative=alternative):
                rows = absent | alternative
                self.reject_before_scan(rows)
                result = gate.compare(rows, rows, [], self.history)
                self.assertEqual(result["candidate"], "BLOCKED")
                self.assertIn(NEW, result["missing"])

    def test_matching_manifest_cannot_approve_a_second_location(self):
        for alias in (OLD, OLD.upper(), "other/" + OLD, NEW.upper(), OLD + "/nested.py"):
            for digest in (PIN, WRONG):
                with self.subTest(alias=alias, digest=digest):
                    rows = self.fixture | {alias: digest}
                    self.reject_before_scan(rows)
                    result = gate.compare(rows, rows, [], self.history)
                    self.assertEqual(result["candidate"], "BLOCKED")
                    self.assertIn(alias, result["protected_mismatches"])

    def test_wrong_bytes_even_if_repinned(self):
        damaged = self.fixture | {NEW: WRONG}
        self.reject_before_scan(damaged)
        for expected in (self.fixture, damaged):
            with self.subTest(repinned=expected is damaged):
                result = gate.compare(expected, damaged, [], self.history)
                self.assertEqual(result["candidate"], "BLOCKED")
                self.assertEqual(result["protected_mismatches"], [NEW])
                self.assertEqual(result["changed"], [] if expected is damaged else [NEW])

    def test_unlisted_copy_blocks_the_checkout(self):
        for alias in (OLD, "qa/other/" + OLD):
            with self.subTest(alias=alias):
                result = gate.compare(self.fixture, self.fixture, [alias], self.history)
                self.assertEqual(result["candidate"], "BLOCKED")
                self.assertEqual(result["unlisted"], [alias])


class PackageBoundary(unittest.TestCase):
    def test_source_glob_and_release_exclude_the_qa_verifier(self):
        # Inspect the packer's literal allowlist without importing product code.
        tree = ast.parse(gate.external(SOURCE / "release_pack.py")[0])
        (files,) = [node.value for node in tree.body if isinstance(node, ast.Assign)
                    and getattr(node.targets[0], "id", None) == "FILES"]
        self.assertEqual(files.func.id, "frozenset")
        self.assertEqual(files.args[0].func.attr, "split")
        release = set(ast.literal_eval(files.args[0].func.value).split())
        self.assertEqual(len(release), 50)
        self.assertIn("install.sh", release)
        self.assertFalse(any(Path(n).name.casefold() == OLD for n in release))
        source_py = {p.name for p in SOURCE.glob("*.py")}
        release_py = {n for n in release if "/" not in n and n.endswith(".py")}
        self.assertEqual(source_py, release_py | {"release_pack.py"})
        self.assertNotIn(OLD, source_py)


if __name__ == "__main__":
    unittest.main()
