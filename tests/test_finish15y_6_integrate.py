"""Independent, synthetic regressions for the finish15y evidence reader."""
from contextlib import redirect_stdout
import io
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "coverage_helper", Path(__file__).with_name("finish15y_6_integrate.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class Coverage(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 64
        self.groups = {"a": "unit", "b": "review46", "c": "watcher"}

    def raw(self, rows, sha=None):
        return json.dumps({"sha256": sha or self.sha, "cases": rows}).encode()

    def test_examples_watcher_review_and_separate_ci_are_distinct(self):
        for name, group in [
                ("watcher/tests/test_driver15h.py", "watcher"),
                ("watcher/test_r3_failures.py", "watcher"),
                ("tests/review46_6_snapshot.py", "review46"),
                ("tests/test_resume15a_6.py", "unit"),
                ("examples/demo/test_sums.py", "examples"),
                ("tests/project_integration.py", "ci"),
                ("tests/integration.py", None),
                ("watcher/driver.py", None)]:
            self.assertEqual(gate.family(name), group)

    def test_does_not_execute_or_count_embedded_methods(self):
        data = (b'raise AssertionError()\nclass Outer:\n def test_a(self):\n'
                b'  class Fake:\n   def test_b(self): pass\n')
        self.assertEqual(gate.methods("tests/test_new.py", data),
                         ["tests/test_new.py::Outer.test_a"])

    def test_ambiguous_collection_is_not_empty_success(self):
        for data in [b"", b"class A:\n def test(self): pass\n def test(self): pass\n",
                     b"def test_b(): pass", b"def load_tests(): pass",
                     b"class A:\n async def test_x(self): pass\n"]:
            with self.assertRaises(ValueError):
                gate.methods("tests/test_new.py", data)

    def test_dynamic_loader_is_bound_to_reviewed_bytes_not_filename(self):
        data = b"class A:\n def test_valid(self): pass\ndef load_tests(*args): return []\n"
        with self.assertRaisesRegex(ValueError, "dynamic discovery"):
            gate.methods("tests/test_j3_6_recovery.py", data)

    def test_missing_extra_unknown_or_stale_result_rejected(self):
        good = dict.fromkeys(self.groups, "PASS")
        for raw in [self.raw(good, "b" * 64), self.raw(dict(good, x="PASS")),
                    self.raw({"a": "PASS"}), self.raw(dict(good, c="SKIP")),
                    self.raw(dict(good, c=True)), self.raw([]),
                    b'{"a":1,"a":2}', b'{"cases":{"a":"FAIL","a":"PASS"}}']:
            with self.assertRaises(ValueError):
                gate.evidence(raw, self.sha, self.groups)

    def test_no_result_is_an_explicit_plan(self):
        with patch.object(gate, "inventory", return_value=self.groups), \
                redirect_stdout(io.StringIO()) as out:
            code = gate.main(["--checkout", ".", "--sha256", self.sha])
        self.assertEqual(code, 2)
        report = json.loads(out.getvalue())
        self.assertEqual(report["counts"], {"PASS": 0, "FAIL": 0, "NOT_RUN": 3})
        self.assertFalse(report["release_authorized"])

    def test_skipped_cases_never_pass_and_scripts_are_not_claimed(self):
        for status, expected in (("PASS", 0), ("FAIL", 1), ("NOT_RUN", 2)):
            data = self.raw({"a": "PASS", "b": "PASS", "c": status})
            rows = gate.evidence(data, self.sha, self.groups)
            report, code = gate.summary(self.sha, self.groups, rows)
            self.assertEqual(code, expected)
            self.assertEqual(report["groups"]["watcher"][status], 1)
            self.assertEqual(report["counts"]["PASS"], 3 if status == "PASS" else 2)
            self.assertFalse(report["release_authorized"])
            self.assertIn("tests/integration.py", report["scripts_not_checked"])

    def test_duplicate_keys_cannot_replace_failures(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            gate.evidence(self.raw({"a": "FAIL", "b": "PASS", "c": "PASS"}).replace(
                b'"a": "FAIL"', b'"a": "FAIL", "a": "PASS"'), self.sha, self.groups)

    def test_wrong_digest_rejected_before_root_is_opened(self):
        with patch.object(Path, "lstat", side_effect=AssertionError("unexpected read")):
            for digest in ("", "A" * 64, "0" * 63, "0" * 64 + "\n"):
                with self.assertRaises(ValueError):
                    gate.inventory(Path("."), digest)


if __name__ == "__main__":
    unittest.main()
