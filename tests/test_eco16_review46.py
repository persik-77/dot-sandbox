"""Read-only unittest regressions for the history tool; no product imports.

Use a separately trusted merged kit. Optional --source /frozen/base refers to
the original evidence tree; never load the tool from an untrusted target.
"""
import importlib.util
from pathlib import Path
import sys
import unittest


KIT = Path(__file__).resolve().parents[1]
SOURCE = KIT
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    SOURCE = Path(sys.argv[2]).absolute()
    del sys.argv[1:3]
spec = importlib.util.spec_from_file_location("eco16_history", KIT / "tools/audit_eco16_review46.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class ReviewHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = audit.reader()
        cls.files = {name: cls.gate.external(SOURCE / name)[0]
                     for name in (audit.TABLE, audit.REVIEW, audit.CHECKOUT,
                                  audit.SNAPSHOT, audit.CYCLE)}
        cls.raw = cls.files[audit.TABLE]
        cls.pins, cls.table, cls.checkout = audit.history(cls.gate, cls.files.__getitem__)
        cls.seen = {p: cls.gate.digest(cls.gate.external(SOURCE / p)[0]) for p in cls.pins}

    def test_exact_two_cohorts_and_all_observations(self):
        report = audit.classify(self.pins, self.table, self.seen)
        history, current = report["historical_input"], report["observed_review46"]
        self.assertEqual(len(report["details"]), 31)
        self.assertEqual(history["status"], "BLOCKED")
        self.assertEqual(current["status"], "BLOCKED")
        self.assertEqual(current["matched"], 13)
        self.assertEqual(history["matched"], 13)
        self.assertEqual(current["mismatches"], history["mismatches"])
        self.assertEqual(report["changed_since_eco16_input"], [])
        self.assertEqual(len(history["classes"][audit.STABLE]), 10)
        self.assertEqual(history["classes"][audit.LATER], [
            "autopilot/release.py", "autopilot/runtime46/supervisor.py",
            "bridge/README.md", "bridge/_protocol.py", "bridge/_service.py",
            "docs/hermes-tools/README.md", "docs/public-bridge/README.md", "install46.sh",
        ])
        self.assertEqual(sorted(r["line"] for r in self.table.values()), list(range(2, 20)))
        self.assertFalse(current["installer_pin_matches"])

    def test_original_literal_sources_not_imported(self):
        self.assertEqual(self.pins, audit.literal(self.files[audit.SNAPSHOT], "PINS"))
        self.assertEqual(self.pins[audit.INSTALLER], audit.literal(self.files[audit.CYCLE], "PIN"))
        for raw in (b"PIN = 'a'\nPIN = 'b'", b"PIN = not_a_literal()",
                    b"PIN = {'x': 1, 'x': 2}", b"PIN2 = 'ignored'"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                audit.literal(raw, "PIN")

    def test_each_evidence_file_is_anchored(self):
        for path, data in self.files.items():
            altered = self.files | {path: data + b"\n"}
            with self.subTest(path=path), self.assertRaises(ValueError):
                audit.history(self.gate, altered.__getitem__)

    def test_even_a_consistent_three_column_change_cannot_rewrite_the_tsv(self):
        row = self.table[audit.INSTALLER]
        old = row["final"].encode()
        raw = self.raw.replace(old, b"0" * 64)
        self.assertNotEqual(raw, self.raw)
        with self.assertRaisesRegex(ValueError, "changed review46.tsv"):
            audit.history(self.gate, (self.files | {audit.TABLE: raw}).__getitem__)

    def test_missing_extra_reordered_duplicate_traversal_and_framing(self):
        lines = self.raw.splitlines(keepends=True)
        for data in (self.raw[:-1], self.raw + b"\n", self.raw.replace(b"\n", b"\r\n"),
                     self.raw.replace(b"Review46", b"review46"), self.raw + lines[1],
                     self.raw.replace(lines[1], b""), self.raw.replace(lines[1], lines[2]),
                     b"".join(lines[:1] + [lines[2], lines[1]] + lines[3:]),
                     self.raw.replace(b"dot.py\t", b"../dot.py\t"),
                     self.raw.replace(b"dot.py\t", b"README.md\t")):
            with self.subTest(prefix=data[:96]), self.assertRaises(ValueError):
                audit.rows(data, self.pins, self.checkout)

    def test_wrong_digest_stage_format_and_old_bytes_flag(self):
        lines = self.raw.splitlines(keepends=True)
        for column, value in ((1, b"0" * 64), (2, b"0" * 64), (3, b"1" * 64),
                              (4, b"2" * 64), (5, b"3" * 64), (5, b"F" * 64),
                              (5, b"3" * 63), (6, b"True"), (6, b"false"), (6, b"")):
            fields = lines[1][:-1].split(b"\t")
            fields[column] = value
            raw = self.raw.replace(lines[1], b"\t".join(fields) + b"\n")
            with self.subTest(column=column, value=value), self.assertRaises(ValueError):
                audit.rows(raw, self.pins, self.checkout)

    def test_old_digest_under_other_checkout_name_is_a_conflict(self):
        earlier = self.checkout | {"another": self.pins[audit.INSTALLER]}
        self.assertEqual(audit.old_hits(self.checkout, self.pins, self.table), [])
        self.assertEqual(audit.old_hits(earlier, self.pins, self.table), ["another"])
        with self.assertRaisesRegex(ValueError, "old byte evidence"):
            audit.rows(self.raw, self.pins, earlier)

    def test_index_join_and_hidden_old_digest(self):
        # Synthetic in-memory map tests the join only. Never used as INPUT.sha256.
        evidence = {p: self.gate.digest(data) for p, data in self.files.items()}
        index = evidence | self.seen
        index.update({f"dummy-{n}": "0" * 64 for n in range(368 - len(index))})
        audit.check_input(index, self.pins, self.table, evidence)
        for path in (audit.INSTALLER, "README.md", audit.TABLE, "dummy-0"):
            changed = index | {path: self.pins[audit.INSTALLER]}
            with self.subTest(path=path), self.assertRaises(ValueError):
                audit.check_input(changed, self.pins, self.table, evidence)

    def test_input_must_be_original_and_external(self):
        with self.assertRaisesRegex(ValueError, "external"):
            audit.audit(self.gate, SOURCE, SOURCE / "review46.tsv")
        with self.assertRaises(ValueError):
            self.gate.parse(self.files[audit.CHECKOUT], audit.INPUT_SHA)

    def test_equal_counts_cannot_hide_a_changed_set(self):
        changed = self.seen | {audit.INSTALLER: self.pins[audit.INSTALLER],
                               "README.md": "0" * 64}
        result = audit.classify(self.pins, self.table, changed)
        self.assertEqual(result["observed_review46"]["matched"], 13)
        self.assertEqual(result["changed_since_eco16_input"], ["README.md", "install46.sh"])
        self.assertIn("README.md", result["observed_review46"]["mismatches"])
        self.assertNotIn("README.md", result["historical_input"]["mismatches"])
        self.assertIn(audit.INSTALLER, result["historical_input"]["mismatches"])

    def test_further_drift_on_an_already_different_path_is_visible(self):
        result = audit.classify(self.pins, self.table, self.seen | {"dot.py": "0" * 64})
        self.assertEqual(result["changed_since_eco16_input"], ["dot.py"])
        self.assertEqual(result["observed_review46"]["mismatches"],
                         result["historical_input"]["mismatches"])

    def test_missing_extra_and_malformed_measurements_are_not_matches(self):
        fewer = self.seen.copy()
        del fewer[audit.INSTALLER]
        for data in (fewer, self.seen | {"unlisted": "0" * 64},
                     self.seen | {"dot.py": None}, self.seen | {"dot.py": ""}):
            with self.assertRaises(ValueError):
                audit.classify(self.pins, self.table, data)


if __name__ == "__main__":
    unittest.main()
