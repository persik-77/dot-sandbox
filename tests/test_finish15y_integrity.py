"""Read-only additive regressions. Never update or skip the old snapshot tests."""
import ast
import importlib.util
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    SOURCE = Path(sys.argv[2]).resolve(strict=True)
    del sys.argv[1:3]

spec = importlib.util.spec_from_file_location("audit_finish15y", HERE / "audit_finish15y.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def literal(name, target):
    value, = (node.value for node in ast.parse(audit.read(SOURCE / "tests" / name)).body
              if isinstance(node, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == target for t in node.targets))
    return ast.literal_eval(value)


class ManifestHistory(unittest.TestCase):
    def setUp(self):
        self.pins, self.controls, self.source = audit.history()
        self.candidate = {**self.source, **{audit.HISTORY + name: value
                                            for name, value in audit.ANCHORS.items()}}

    def test_pins_are_original_literals_not_checkout_values(self):
        self.assertEqual(self.pins, literal("review46_6_snapshot.py", "PINS"))
        self.assertEqual(self.pins["install46.sh"], literal("review46_2_cycle.py", "PIN"))
        self.assertEqual(audit.ANCHORS["j4-input.paths"], literal("run_j4_5_all.py", "PATHS"))
        self.assertEqual(audit.J4_PROTECTED, literal("run_j4_5_all.py", "PROTECTED"))
        self.assertEqual(audit.ANCHORS["j4-controls.sha256"],
                         literal("test_j4_3_integrity.py", "ANCHOR"))

    def test_controls_preserved_in_physical_checkout(self):
        protected = {n: v for n, v in self.source.items()
                     if n.startswith("tests/") or Path(n).name.startswith("test_")}
        self.assertEqual(len(protected), 147)
        for name, expected in protected.items():
            with self.subTest(path=name):
                path = SOURCE / name
                self.assertEqual(path.resolve(strict=True), path)
                self.assertEqual(audit.digest(audit.read(path)), expected)

    def test_exact_input_is_not_the_old_release(self):
        row = audit.compare(self.source, self.source, False)
        self.assertEqual(row["manifest_mismatches"], [])
        self.assertEqual(row["j4_controls_matched"], 113)
        self.assertEqual(row["review46_matched"], 13)
        self.assertEqual(len(row["review46_mismatches"]), 18)
        self.assertFalse(row["launcher_pin_matches"])
        self.assertEqual(row["byte_check"], "BLOCKED")
        self.assertEqual(row["release_tests"], "NOT_RUN")

    def test_candidate_cannot_repin_tests_or_history(self):
        for name in ("tests/review46_6_snapshot.py", "tests/review46_2_cycle.py",
                     "tests/test_j4_3_integrity.py", "watcher/tests/test_coordinator_queue.py",
                     audit.HISTORY + "review46.sha256"):
            with self.subTest(path=name):
                replaced = {**self.candidate, **self.pins, name: "0" * 64}
                row = audit.compare(replaced, replaced, True)
                self.assertEqual(row["protected_mismatches"], [name])
                self.assertEqual(row["byte_check"], "BLOCKED")

    def test_even_an_exact_manifest_cannot_drop_input_files(self):
        claimed = {**self.candidate, **self.pins}
        del claimed["watcher/coordinator/__init__.py"]
        row = audit.compare(claimed, claimed, True)
        self.assertEqual(row["missing_source_files"], ["watcher/coordinator/__init__.py"])
        self.assertEqual(row["byte_check"], "BLOCKED")

    def test_replacing_history_with_the_input_is_not_a_pass(self):
        row = audit.compare(self.candidate, self.candidate, True)
        self.assertEqual(row["protected_mismatches"], [])
        self.assertEqual(row["byte_check"], "BLOCKED")
        self.assertIn("install46.sh", row["review46_mismatches"])

    def test_observed_has_to_match_external_inventory_too(self):
        claimed = {**self.candidate, **self.pins}
        self.assertEqual(audit.compare(claimed, claimed, True)["byte_check"], "MATCH")
        for actual in ({**claimed, "dot.py": "0" * 64}, {**claimed, "extra.py": "1" * 64}):
            self.assertEqual(audit.compare(claimed, actual, True)["byte_check"], "BLOCKED")

    def test_canonical_bytes_and_external_digest_required(self):
        line = b"f" * 64 + b"  a.py\n"
        self.assertEqual(audit.parse(line, audit.digest(line)), {"a.py": "f" * 64})
        with self.assertRaises(ValueError):
            audit.parse(line, "0" * 64)
        for raw in (b"", line.rstrip(), line.replace(b"\n", b"\r\n"), line * 2,
                    line.upper(), line.replace(b"a.py", b"b.py") + line):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                audit.parse(raw, audit.digest(raw))

    def test_alias_paths_are_refused(self):
        for path in ("/a", "../a", "a/../b", "a//b", "./a", "a b", "a\\b", "a\tb", "."):
            raw = audit.encode({path: "a" * 64})
            with self.subTest(path=path), self.assertRaises(ValueError):
                audit.parse(raw, audit.digest(raw))

    def test_unlisted_content_not_opened(self):
        with patch.object(audit, "read", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "unlisted"):
                audit.inventory(HERE, {})

    def test_unsafe_inputs_rejected_before_open(self):
        for mode, links, size in ((stat.S_IFLNK, 1, 0), (stat.S_IFIFO, 1, 0),
                                  (stat.S_IFREG, 2, 0), (stat.S_IFREG, 1, audit.LIMIT + 1)):
            with self.subTest(mode=mode, links=links, size=size), \
                    patch.object(audit.os, "stat") as info, \
                    patch.object(audit.os, "open", side_effect=AssertionError):
                info.return_value.st_mode = mode
                info.return_value.st_nlink = links
                info.return_value.st_size = size
                with self.assertRaises(ValueError):
                    audit.read("fixture")


if __name__ == "__main__":
    unittest.main()
