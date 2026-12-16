"""Read-only regressions. Use the trusted kit, never the candidate's imports.

python3 -I -B -S /trusted/tests/test_deploy15ze_validator.py --source /frozen/input
No subprocesses/installs, writes, synthetic approval of the input or release run.
"""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch


KIT = Path(__file__).resolve().parents[1]
SOURCE = KIT
if __name__ == "__main__" and sys.argv[1:2] == ["--source"]:
    SOURCE = Path(sys.argv[2]).absolute()
    del sys.argv[1:3]
spec = importlib.util.spec_from_file_location("deploy15ze_validator",
                                             KIT / "tools/validate_deploy15ze.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class Canonical(unittest.TestCase):
    def setUp(self):
        self.row = b"a" * 64 + b"  a.py\n"

    def test_digest_required_exact_and_independent(self):
        good = gate.digest(self.row)
        self.assertEqual(gate.parse(self.row, good), {"a.py": "a" * 64})
        for bad in (None, "", "0" * 64, good.upper(), good + "\n", 0):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gate.parse(self.row, bad)

    def test_reject_noncanonical_records_even_with_matching_digest(self):
        other = self.row.replace(b"a.py", b"b.py")
        for raw in (b"", self.row * 2, self.row.upper(), self.row[:-1],
                    self.row[:-1] + b"\r\n", self.row + b"\n", other + self.row,
                    self.row.replace(b"  ", b" "), self.row + b"\xff\n",
                    self.row + self.row.replace(b"a.py", b"a.py/child")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                gate.parse(raw, gate.digest(raw))

    def test_paths_and_local_state(self):
        for name in ("/a", "../a", "a/..", ".", "./a", "a//b", "a b", "a\\b", "a\nb",
                     "a\tb", ".git/config", "x/__pycache__/c", ".venv/token", "a.pyc"):
            raw = gate.encode({name: "1" * 64})
            with self.subTest(name=name), self.assertRaises(ValueError):
                gate.parse(raw, gate.digest(raw))
        good = gate.encode({".gitignore": "a" * 64, ".github/workflows/ci.yml": "1" * 64})
        self.assertEqual(len(gate.parse(good, gate.digest(good))), 2)

    def test_reject_special_file_link_hardlink_size_mount_before_open(self):
        for mode, links, size, dev in ((stat.S_IFLNK, 1, 0, 1), (stat.S_IFIFO, 1, 0, 1),
                                       (stat.S_IFREG, 2, 0, 1), (stat.S_IFREG, 1, 0, 2),
                                       (stat.S_IFREG, 1, gate.LIMIT + 1, 1)):
            with (self.subTest(mode=mode, links=links, size=size, dev=dev),
                  patch.object(gate, "info") as info,
                  patch.object(gate.os, "open", side_effect=AssertionError),
                  self.assertRaises(ValueError)):
                st = info.return_value
                st.st_mode, st.st_nlink, st.st_size, st.st_dev = mode, links, size, dev
                gate.regular(9, "entry", 1)

    def test_do_not_open_unlisted_content_or_descend_unlisted_dirs(self):
        with patch.object(gate, "regular", side_effect=AssertionError):
            seen, _, _, extra = gate.scan(KIT, {})
        self.assertEqual(seen, {})
        self.assertTrue({"tests", "tools"} <= set(extra))

    def test_indirect_ancestors_refused_by_directory_traversal(self):
        with (patch.object(gate.os, "open", side_effect=[100, NotADirectoryError]) as opened,
              patch.object(gate.os, "close") as closed, self.assertRaises(NotADirectoryError)):
            with gate.directory(Path("/link/dir")):
                self.fail("followed directory symlink")
        self.assertTrue(opened.call_args.args[1] & gate.os.O_NOFOLLOW)
        closed.assert_called_once_with(100)

    def test_no_in_tree_approval_or_verifier(self):
        for root, manifest in ((Path("/example"), Path("/example/sums")),
                               (Path("/example"), Path("/x/../sums")),
                               (KIT, KIT.parent / "sums")):
            with (self.subTest(root=root), patch.object(gate, "external", side_effect=AssertionError),
                  self.assertRaises(ValueError)):
                gate.verify(root, manifest, "a" * 64)

    def test_cli_no_implicit_or_ambiguous_approval(self):
        args = ["--checkout", "input", "--manifest", "sums"]
        with (redirect_stderr(io.StringIO()), patch.object(gate, "verify", side_effect=AssertionError),
              self.assertRaises(SystemExit) as failure):
            gate.main(args)
        self.assertEqual(failure.exception.code, 2)
        with (redirect_stdout(io.StringIO()) as output,
              patch.object(gate, "verify", side_effect=AssertionError)):
            self.assertEqual(gate.main(args + ["--sha256", "a" * 64] * 2), 2)
        self.assertEqual(json.loads(output.getvalue())["candidate"], "BLOCKED")


class HistoricalBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = {n: gate.external(SOURCE / n)[0] for n in gate.ADDITIONS
                       if n.startswith(gate.HISTORY)}
        gate.protection(cls.history)
        name = gate.HISTORY + "checkout15w.sha256"
        # Deliberately hypothetical fixture: archived source + retained controls.
        # This is NOT a digest of SOURCE, and never an external review of it.
        cls.fixture = gate.parse(cls.history[name], gate.ADDITIONS[name]) | gate.ADDITIONS

    def test_source_controls_only_without_approving_product(self):
        actual, history, _, extra = gate.scan(SOURCE, self.fixture)
        report = gate.compare(self.fixture, actual, extra, history)
        self.assertFalse(report["missing"])
        self.assertFalse(report["protected_mismatches"])
        self.assertEqual(report["j4_controls_matched"], 113)
        self.assertEqual(len(actual), 357)

    def test_separate_candidate_and_historical_verdicts(self):
        result = gate.compare(self.fixture, self.fixture, [], self.history)
        self.assertEqual(result["candidate"], "MATCH")
        self.assertEqual(result["review46"]["bytes"], "BLOCKED")
        self.assertEqual(result["review46"]["matched"], 13)
        self.assertEqual(len(result["review46"]["mismatches"]), 18)
        self.assertFalse(result["review46"]["launcher_pin_matches"])

    def test_neither_repins_nor_omissions_are_accepted_by_matching_manifest(self):
        for name in ("tests/run_j4_5_all.py", "tests/review46_6_snapshot.py",
                     "tests/review46_2_cycle.py", "tests/test_merge15za_2.py",
                     "watcher/tests/test_repair15z_queue.py"):
            altered = self.fixture | {name: "b" * 64}
            with self.subTest(name=name):
                result = gate.compare(altered, altered, [], self.history)
                self.assertEqual(result["candidate"], "BLOCKED")
                self.assertEqual(result["protected_mismatches"], [name])
        reduced = self.fixture.copy()
        del reduced["watcher/coordinator/__init__.py"]
        result = gate.compare(reduced, reduced, [], self.history)
        self.assertEqual(result["candidate"], "BLOCKED")
        self.assertEqual(result["missing"], ["watcher/coordinator/__init__.py"])

    def test_history_cannot_be_substituted(self):
        for key in self.history:
            with self.subTest(key=key), self.assertRaises(ValueError):
                gate.protection(self.history | {key: self.history[key] + b"\n"})

    def test_full_path_and_byte_equality_not_a_subset(self):
        approved = self.fixture | {"new.py": "f" * 64}
        for actual, extra in ((self.fixture, []), (approved | {"dot.py": "f" * 64}, []),
                              (approved, [".hidden"]), (approved, ["empty-directory"]),
                              (approved | {"unlisted": "d" * 64}, [])):
            with self.subTest(extra=extra):
                result = gate.compare(approved, actual, extra, self.history)
                self.assertEqual(result["candidate"], "BLOCKED")
        self.assertEqual(gate.compare(approved, approved, [], self.history)["candidate"], "MATCH")

    def test_reject_wrong_digest_before_scanning(self):
        with (patch.object(gate, "external", return_value=(gate.encode(self.fixture), (1,))),
              patch.object(gate, "scan", side_effect=AssertionError), self.assertRaises(ValueError)):
            gate.verify(Path("/example"), Path("/external"), "c" * 64)

    def test_no_fallback_after_checkout_or_manifest_identity_changes(self):
        raw = gate.encode(self.fixture)
        first = self.fixture, self.history, {"": (1,)}, []
        second = self.fixture, self.history, {"": (2,)}, []
        for later, token in ((second, 1), (first, 2)):
            with (self.subTest(token=token), self.assertRaises(ValueError),
                  patch.object(gate, "external", side_effect=[(raw, (1,)), (raw, (token,))]),
                  patch.object(gate, "scan", side_effect=[first, later])):
                gate.verify(Path("/example"), Path("/external"), gate.digest(raw))

    def test_static_cli_never_claims_release(self):
        raw = gate.encode(self.fixture)
        args = ["--checkout", "/example", "--manifest", "/external", "--sha256", gate.digest(raw)]
        ready = (sys.platform == "linux" and sys.version_info >= (3, 11)
                 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
                 and not sys.flags.optimize)
        for opts, extra, code in (([], [], 0), (["--plan"], [], 2), ([], ["extra"], 1)):
            scan = self.fixture, self.history, {}, extra
            with (self.subTest(opts=opts, extra=extra), redirect_stdout(io.StringIO()) as stdout,
                  patch.object(gate, "external", return_value=(raw, (1,))),
                  patch.object(gate, "scan", return_value=scan)):
                self.assertEqual(gate.main(args + opts), code if ready else 2)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["release_tests"], "NOT_RUN")
            self.assertEqual(result["tests_executed"], 0)
            self.assertFalse(result["release_authorized"])
            self.assertFalse(result["reviewer_identity_verified"])
            self.assertEqual(result["review46"]["bytes"], "BLOCKED" if ready else "NOT_CHECKED")
            if not ready:
                self.assertEqual(result["candidate"], "BLOCKED")
                self.assertIn("requires Linux", result["error"])


if __name__ == "__main__":
    unittest.main()
