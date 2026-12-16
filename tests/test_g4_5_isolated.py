"""Selection and fail-closed regression tests. Never start the five fixtures."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "isolated_runner", Path(__file__).with_name("run_g4_5_excluded.py"))
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
HASH = "a" * 64
RUN = ["--run-isolated-fixtures", HASH]


def call(args):
    with redirect_stdout(io.StringIO()) as capture:
        status = runner.main(args)
    return status, json.loads(capture.getvalue())


class ExactFive(unittest.TestCase):
    def setUp(self):
        # Even a regression in the dispatch logic must not trigger real effects.
        self.launch = self.enterContext(patch.object(
            runner.subprocess, "run", side_effect=AssertionError("unexpected child")))
        self.inspect = self.enterContext(patch.object(
            runner, "inspect", return_value={"inventory_sha256": HASH}))
        self.available = self.enterContext(patch.object(runner, "unavailable", return_value=None))
        self.access = self.enterContext(patch.object(runner.os, "access", return_value=True))

    def test_exact_five_and_no_side_effects_by_default(self):
        expected = {
            "review46_2_cycle.LauncherLifecycle.test_foreign_launcher_is_not_replaced_or_removed",
            "review46_2_cycle.LauncherLifecycle.test_install_preview_repeat_remove_and_reinstall",
            "review46_2_cycle.LauncherLifecycle.test_unrelated_data_is_unchanged",
            "test_040_lifecycle.Lifecycle.test_operator_channel",
            "test_040_updates.Update.test_roundtrip",
        }
        code, result = call([])
        self.assertEqual((code, result["selected"], result["mode"]), (0, 5, "plan"))
        self.assertEqual({row["id"] for row in result["cases"]}, expected)
        self.assertEqual(result["counts"]["NOT_RUN"], 5)
        self.available.assert_not_called()
        self.launch.assert_not_called()

    def test_fixed_namespace_mounts_and_no_discovery(self):
        root = Path("/reviewed")
        with patch.object(Path, "is_dir", return_value=True):
            for case in runner.CASES:
                argv = runner.command(root, case)
                self.assertEqual(argv[0], "/usr/bin/bwrap")
                self.assertEqual(argv[-4:], ["-m", "unittest", "-v", case])
                for flag in ("--unshare-user", "--unshare-net", "--unshare-pid",
                             "--unshare-ipc", "--clearenv", "--die-with-parent"):
                    self.assertIn(flag, argv)
                self.assertNotIn("--bind", argv)
                self.assertNotIn("discover", argv)
                self.assertNotIn("-c", argv)
                self.assertNotIn(str(root), argv)
                self.assertIn("/tmp/scratch/checkout/.dockerignore", argv)
                inputs = {argv[i+1] for i, flag in enumerate(argv)
                          if flag == "--ro-bind" and argv[i+1].startswith("/reviewed/tests/")}
                self.assertEqual(inputs, {str(root / p) for p in runner.TESTS})
        with self.assertRaises(ValueError):
            runner.command(root, "test_040_updates.Update.test_incomplete")

    def test_unavailable_isolation_never_falls_back(self):
        self.available.return_value = "bubblewrap missing"
        code, report = call(RUN)
        self.assertEqual((code, report["counts"]["NOT_RUN"]), (2, 5))
        self.launch.assert_not_called()

    def test_unapproved_or_changed_inputs_never_run(self):
        code, report = call(["--run-isolated-fixtures", "b" * 64])
        self.assertEqual((code, report["counts"]["NOT_RUN"]), (2, 5))
        self.inspect.side_effect = [{"inventory_sha256": HASH}, {"inventory_sha256": "new"}]
        code, report = call(RUN)
        self.assertEqual((code, report["counts"]["NOT_RUN"]), (2, 5))
        self.assertIn("drift", report["blocked"])
        self.launch.assert_not_called()

    def test_bubblewrap_refusal_stops_without_retry(self):
        with patch.object(runner, "invoke", return_value=dict(
                id=runner.CASES[0], status="NOT_RUN", diagnostic="bwrap: denied")) as invoke:
            code, report = call(RUN)
        self.assertEqual((code, report["counts"]["NOT_RUN"]), (2, 5))
        invoke.assert_called_once()

    def test_single_dispatch_per_id_and_failure_exit(self):
        def fake(root, case):
            return dict(id=case, status="FAIL" if case.startswith(runner.CYCLE) else "PASS")
        with patch.object(runner, "invoke", side_effect=fake) as invoke:
            code, report = call(RUN)
        self.assertEqual([c.args[1] for c in invoke.call_args_list], list(runner.CASES))
        self.assertEqual(code, 1)
        self.assertEqual(report["counts"], {"PASS": 2, "FAIL": 3, "NOT_RUN": 0})

    def test_missing_openssl_does_not_appear_as_a_pass(self):
        self.access.return_value = False
        with patch.object(runner, "invoke", side_effect=lambda r, c: dict(id=c, status="PASS")):
            code, report = call(RUN)
        self.assertEqual(code, 2)
        self.assertEqual(report["cases"][-1]["status"], "NOT_RUN")
        self.assertIn("openssl", report["cases"][-1]["reason"])

    def test_unittest_evidence_must_match_exactly(self):
        class Probe(unittest.TestCase):
            def test_probe(self):
                pass

        probe = Probe("test_probe")
        stream = io.StringIO()
        unittest.TextTestRunner(stream=stream, verbosity=2).run(probe)
        log = stream.getvalue()
        classify = runner.classify
        self.assertEqual(classify(probe.id(), 0, log), "PASS")
        self.assertEqual(classify(probe.id(), 1, log), "FAIL")
        self.assertEqual(classify(probe.id(), 0, log.replace(" ... ok", " ... skipped 'offline'")),
                         "NOT_RUN")
        for bad in ("", "OK", log + log, log.replace("Ran 1 test", "Ran 2 tests")):
            self.assertEqual(classify(probe.id(), 0, bad), "NOT_RUN")
        self.assertEqual(classify(runner.CASES[0], 0, log), "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
