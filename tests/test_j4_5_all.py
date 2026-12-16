"""Independent, side-effect-free regressions for the combined offline gate."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "j45_gate", Path(__file__).with_name("run_j4_5_all.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class OfflineGate(unittest.TestCase):
    def setUp(self):
        self.launch = self.enterContext(patch.object(
            gate.subprocess, "run", side_effect=AssertionError("unexpected child")))
        self.load = self.enterContext(patch.object(
            gate, "collect", side_effect=AssertionError("unexpected target import")))
        self.ids = list(gate.FIVE) + ["test_extra.C.test_ok"]
        self.inv = dict(sha256="b" * 64, ids=self.ids,
                        modules={"test_extra": self.ids}, separate={}, files=[gate.DRIVER, gate.REGRESSION])

    def call(self, args):
        with patch.object(gate, "inventory", return_value=self.inv), redirect_stdout(io.StringIO()) as stream:
            code = gate.main(args)
        return code, json.loads(stream.getvalue())

    def test_explicit_five(self):
        prefix = "review46_2_cycle.LauncherLifecycle."
        expected = {prefix + "test_foreign_launcher_is_not_replaced_or_removed",
                    prefix + "test_install_preview_repeat_remove_and_reinstall",
                    prefix + "test_unrelated_data_is_unchanged",
                    "test_040_lifecycle.Lifecycle.test_operator_channel",
                    "test_040_updates.Update.test_roundtrip"}
        self.assertEqual(len(gate.FIVE), 5)
        self.assertEqual(set(gate.FIVE), expected)

    def test_plan_and_wrong_hash_are_not_success(self):
        for args in ([], ["--plan"], ["--run-isolated", "a" * 64]):
            code, report = self.call(args)
            self.assertEqual(code, 2)
            self.assertEqual(report["result"], "NOT_RUN")
            self.assertEqual(report["counts"], {"PASS": 0, "FAIL": 0, "NOT_RUN": 6})
            self.assertEqual(report["review46"], 3)
        self.load.assert_not_called()
        self.launch.assert_not_called()

    def test_no_fallback_after_isolation_failure(self):
        self.launch.side_effect = OSError("isolation unavailable")
        with patch.object(gate, "guard"):
            code, report = self.call(["--run-isolated", self.inv["sha256"]])
        self.assertEqual(code, 2)
        self.assertEqual(report["counts"]["NOT_RUN"], len(self.ids))
        self.launch.assert_called_once()
        self.load.assert_not_called()

    def test_namespace_argv(self):
        root = Path("/candidate")
        with patch.object(Path, "is_dir", return_value=True):
            cmd = gate.command(root, self.inv)
        for flag in ("--unshare-user", "--unshare-net", "--unshare-pid", "--unshare-ipc",
                     "--clearenv", "--die-with-parent"):
            self.assertIn(flag, cmd)
        self.assertNotIn("--bind", cmd)
        self.assertNotIn("-c", cmd)
        self.assertNotIn(str(root), cmd)
        for name in self.inv["files"]:
            pos = cmd.index(str(root / name))
            self.assertEqual(cmd[pos - 1], "--ro-bind")
            self.assertEqual(cmd[pos + 1], str(gate.GUEST / name))

    def test_static_index_ignores_embedded_examples_not_methods(self):
        source = b"raise AssertionError()\nclass A:\n def test_cli(self): pass\n"
        self.assertEqual(gate.methods("review46_1", source), ["review46_1.A.test_cli"])
        for bad in (b"", source + b" def test_cli(self): pass\n",
                    source + b"def load_tests(*args): pass\n",
                    source + b"def test_function(): pass\n"):
            with self.assertRaises(ValueError):
                gate.methods("review46_1", bad)

    def test_genuine_unittest_outcomes(self):
        class Probe(unittest.TestCase):
            def test_positive(self):
                pass

            def test_missing(self):
                self.skipTest("capability unavailable")

            def test_broken(self):
                raise ValueError("boom")

            def test_subfailure(self):
                with self.subTest(case=0):
                    self.fail("not green")
                with self.subTest(case=1):
                    pass

            def test_subskip(self):
                with self.subTest(case=2):
                    self.skipTest("unsupported")

            @unittest.expectedFailure
            def test_expected(self):
                self.fail("known defect")

            @unittest.expectedFailure
            def test_unexpected(self):
                pass

        result = gate.Evidence()
        suite = unittest.TestLoader().loadTestsFromTestCase(Probe)
        ids = [t.id() for t in suite]
        suite.run(result)
        rows = result.records(ids)
        self.assertEqual(gate.validate(ids, rows), {"PASS": 1, "FAIL": 4, "NOT_RUN": 2})
        self.assertEqual(rows[Probe("test_positive").id()]["status"], "PASS")
        self.assertEqual(rows[Probe("test_subfailure").id()]["status"], "FAIL")

    def test_duplicate_or_incomplete_events(self):
        case = unittest.FunctionTestCase(lambda: None)
        result = gate.Evidence()
        result.addSuccess(case)
        with self.assertRaises(ValueError):
            result.records([case.id()])
        result = gate.Evidence()
        case.run(result)
        case.run(result)
        with self.assertRaises(ValueError):
            result.records([case.id()])

    def test_dropped_extra_duplicate_or_unknown_records(self):
        with self.assertRaises(ValueError):
            json.loads('{"same":1,"same":2}', object_pairs_hook=gate.unique)
        for rows in ({}, {"a": {"status": "OK"}}, {"b": {"status": "PASS"}},
                     {"a": {"status": "PASS"}, "b": {"status": "PASS"}}):
            with self.assertRaises(ValueError):
                gate.validate(["a"], rows)
        with self.assertRaises(ValueError):
            gate.validate([], {})

    def test_guest_exit_must_agree_with_inventory_and_evidence(self):
        rows = {key: {"status": "PASS"} for key in self.ids}
        rows[self.ids[0]]["status"] = "FAIL"
        self.launch.side_effect = None
        with patch.object(gate, "inventory", return_value=self.inv):
            for code, sha in ((0, self.inv["sha256"]), (1, "wrong")):
                out = json.dumps({"sha256": sha, "cases": rows})
                self.launch.return_value = gate.subprocess.CompletedProcess([], code, out, "")
                with self.assertRaises(ValueError):
                    gate.run(Path("/candidate"), self.inv)
            out = json.dumps({"sha256": self.inv["sha256"], "cases": rows})
            self.launch.return_value = gate.subprocess.CompletedProcess([], 1, out, "")
            self.assertEqual(gate.run(Path("/candidate"), self.inv), rows)

    def test_only_complete_success_returns_zero(self):
        args = ["--run-isolated", self.inv["sha256"]]
        for state, expected in (("PASS", 0), ("FAIL", 1), ("NOT_RUN", 2)):
            rows = {key: {"status": "PASS"} for key in self.ids}
            rows[self.ids[0]]["status"] = state
            with patch.object(gate, "guard"), patch.object(gate, "run", return_value=rows):
                code, report = self.call(args)
            self.assertEqual(code, expected)
            self.assertEqual(report["result"] == "PASS_OFFLINE_ONLY", expected == 0)


if __name__ == "__main__":
    unittest.main()
