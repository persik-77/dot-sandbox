"""Data-only separation tests. Run from a trusted assembled kit; no product imports."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import unittest


KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "tools"))
try:
    import eco16_acceptance as ledger
    import validate_deploy15ze as gate
finally:
    sys.path.pop(0)


class Separation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for module in (gate, ledger):
            if Path(module.__file__).resolve().parent != KIT / "tools":
                raise ValueError("unexpected module source")
        if sha256(Path(gate.__file__).read_bytes()).hexdigest() != ledger.VERIFIER:
            raise ValueError("wrong trusted verifier")
        cls.history = {n: gate.external(KIT / n)[0] for n in gate.ADDITIONS
                       if n.startswith(gate.HISTORY)}
        gate.protection(cls.history)
        archived = gate.HISTORY + "checkout15w.sha256"
        # Deliberately hypothetical. No synthetic manifest is submitted as INPUT
        # or trusted for a real checkout. No existing PINS or test code changed.
        fixture = gate.parse(cls.history[archived], gate.ADDITIONS[archived]) | gate.ADDITIONS
        tail = ("docs/hermes-tools/finish15nextzf-operator.md",
                "qa-kit/qa/finish15nextzf/README.md", "qa-kit/qa/finish15nextzf/lifecycle.py",
                "qa/deploy15ze_copy.py", "rc-lifecycle.py", "review46.tsv",
                "tests/test_deploy15ze_2.py", "tests/test_deploy15ze_validator.py",
                "tests/test_finish15nextzf_2.py", "tests/test_finish15nextzf_relocation.py",
                "tools/validate_deploy15ze.py")
        cls.base = fixture | {n: gate.digest(n.encode()) for n in tail}
        cls.rows = cls.base | {"tools/new_fixture.py": gate.digest(b"example")}

    def split(self, rows, observed=None, *, input_only=False, extra=()):
        observed = rows if observed is None else observed
        raw = gate.compare(rows, observed, extra, self.history)
        before = json.dumps(raw, sort_keys=True)
        result = ledger._separate(gate, self.base, rows, raw, input_only,
                                  gate.digest(gate.encode(rows)))
        self.assertEqual(json.dumps(result["validator_bytes_only"], sort_keys=True), before)
        return result

    def test_input_only_never_counts_as_current_candidate(self):
        self.assertEqual(len(self.base), 368)
        report = self.split(self.base, input_only=True)
        self.assertEqual(report["current"]["input_retained"], "MATCH")
        self.assertEqual(report["current"]["candidate_bytes"], "NOT_RUN")
        self.assertIn("current.no_candidate_review", report["blocks"])
        self.assertEqual(report["history"]["j4_projection"]["count"], 361)

    def test_fresh_bytes_do_not_repair_history_or_issue_permission(self):
        report = self.split(self.rows)
        old, current = report["history"], report["current"]
        self.assertEqual(current["candidate_bytes"], "MATCH")
        self.assertFalse(current["reviewer_identity_verified"])
        self.assertEqual(current["delivery_completeness"], "UNVERIFIED")
        self.assertEqual(current["acceptance"], "BLOCKED")
        self.assertEqual(current["root_glob_conflict"], "rc-lifecycle.py")
        self.assertIn("current.root_glob_conflict", report["blocks"])
        self.assertEqual(old["review46"]["matched"], 13)
        self.assertEqual(len(old["review46"]["mismatches"]), 18)
        self.assertIn("history.review46", report["blocks"])
        self.assertIn("history.launcher_pin", report["blocks"])
        self.assertEqual(old["launcher_cycles"], "NOT_RUN")
        self.assertEqual(old["snapshot_test"], "NOT_RUN")

    def test_j4_controls_are_not_the_path_gate_or_a_test_run(self):
        old = self.split(self.rows)["history"]
        self.assertEqual(old["j4_controls_matched"], 113)
        self.assertEqual(old["j4_projection"]["paths"], "BLOCKED")
        self.assertEqual(old["j4_projection"]["count"], 362)
        self.assertEqual(old["j4_runner"], "NOT_RUN")

    def test_projection_excludes_only_runner_and_its_original_pattern(self):
        key = gate.HISTORY + "j4-input.paths"
        paths = set(self.history[key].decode("ascii").splitlines())
        paths.update((ledger.DRIVER, "tests/test_j4_2_compat.py"))
        expected = gate.ADDITIONS[key]
        self.assertEqual(ledger.j4_projection(paths, expected)["paths"], "MATCH")
        for extra in ("tests/test_j4_7_more.py", "tests/test_j4_1_a-b.py", ".hidden"):
            with self.subTest(extra=extra):
                self.assertEqual(ledger.j4_projection(paths | {extra}, expected)["paths"],
                                 "BLOCKED")

    def test_omitting_any_new_input_control_fails_even_with_matching_bytes(self):
        for name in ("tests/test_finish15nextzf_relocation.py", "review46.tsv",
                     "tools/validate_deploy15ze.py", "rc-lifecycle.py"):
            rows = self.rows.copy()
            del rows[name]
            with self.subTest(name=name):
                report = self.split(rows)
                self.assertEqual(report["validator_bytes_only"]["candidate"], "MATCH")
                self.assertEqual(report["current"]["candidate_bytes"], "BLOCKED")
                self.assertEqual(report["current"]["omitted_from_manifest"], [name])

    def test_current_repin_rejected_even_where_legacy_floor_would_match(self):
        for name in ("tests/test_deploy15ze_2.py", "tests/test_deploy15ze_validator.py",
                     "tests/test_finish15nextzf_2.py", "tests/test_finish15nextzf_relocation.py",
                     "install46.sh", "qa-kit/qa/finish15nextzf/lifecycle.py"):
            with self.subTest(name=name):
                report = self.split(self.rows | {name: gate.digest(b"other")})
                self.assertEqual(report["validator_bytes_only"]["candidate"], "MATCH")
                self.assertEqual(report["current"]["candidate_bytes"], "BLOCKED")
                self.assertEqual(report["current"]["repinned_in_manifest"], [name])

    def test_matching_original_installer_is_not_modern_acceptance(self):
        _, _, pins, _ = gate.protection(self.history)
        report = self.split(self.rows | {"install46.sh": pins["install46.sh"]})
        self.assertTrue(report["history"]["review46"]["launcher_pin_matches"])
        self.assertEqual(report["history"]["launcher_cycles"], "NOT_RUN")
        self.assertEqual(report["current"]["candidate_bytes"], "BLOCKED")

    def test_legacy_protected_change_cannot_be_overridden(self):
        name = "tests/review46_6_snapshot.py"
        report = self.split(self.rows | {name: gate.digest(b"other")})
        self.assertIn(name, report["validator_bytes_only"]["protected_mismatches"])
        self.assertEqual(report["current"]["candidate_bytes"], "BLOCKED")
        self.assertIn("current.j4_controls", report["blocks"])

    def test_actual_drift_does_not_inherit_the_manifest_path_count(self):
        for actual, extra in ((self.base, ()), (self.rows, (".unexpected",)),
                              (self.rows | {"dot.py": gate.digest(b"changed")}, ())):
            with self.subTest(extra=extra, count=len(actual)):
                report = self.split(self.rows, actual, extra=extra)
                self.assertEqual(report["current"]["candidate_bytes"], "BLOCKED")
                self.assertEqual(report["history"]["j4_projection"]["paths"], "NOT_CHECKED")
                self.assertIsNone(report["history"]["j4_projection"]["count"])

    def test_ambiguous_or_missing_manifest_is_not_input_mode(self):
        for mode, name, pin in ((True, Path("/m"), None), (True, None, "a" * 64),
                                (False, None, None), (False, Path("/m"), None),
                                (False, Path("/m"), ledger.INPUT_INDEX), (1, None, None)):
            with self.subTest(mode=mode, name=name, pin=pin), self.assertRaises(ValueError):
                ledger.inspect(None, Path("/target"), Path("/index"), input_only=mode,
                               manifest=name, approved=pin)

    def test_external_evidence_required_before_read(self):
        for index, manifest in (("/target/index", "/manifest"), ("/index", "/target/list"),
                                ("/x/../index", "/manifest")):
            with self.subTest(index=index), self.assertRaises(ValueError):
                ledger.inspect(None, Path("/target"), Path(index), input_only=False,
                               manifest=Path(manifest), approved="a" * 64)

    def test_no_in_tree_verifier(self):
        with self.assertRaisesRegex(ValueError, "external kit"):
            ledger.load_verifier(KIT)

    def test_cli_mixed_scope_and_repeated_digest_both_hold(self):
        base = ["--checkout", "/target", "--input-index", "/index"]
        for opts in (["--input-only", "--sha256", "a" * 64], ["--input-only", "--input-only"],
                     ["--manifest", "/m", "--sha256", "a" * 64, "--sha256", "b" * 64]):
            with self.subTest(opts=opts), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ledger.main(base + opts), 2)
                result = json.loads(output.getvalue())
                self.assertEqual(result["release"], "HOLD")
                self.assertFalse(result["release_authorized"])
                self.assertEqual(result["tests_executed"], 0)
                self.assertEqual(result["comparison_scope"], "NOT_CHECKED")


if __name__ == "__main__":
    unittest.main()
