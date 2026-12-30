"""Offline G3 #5: an otherwise valid export must not postdate its actual start."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from autopilot.contracts import CheckStatus
from autopilot.verification import VerificationError, _flow, validate_export
import test_regression_release as integration
import test_verify as fixture


_MS = 1_000_000


class VerificationWindow(unittest.TestCase):
    def timed_export(self, offset_ns, extra_wall_ms=0):
        # Exercise the actual ledger/receipt gate, not a local imitation of it.
        case = integration.ReleaseReview()
        self.addCleanup(case.doCleanups)
        case.begin()
        phase = case.at
        start = phase * _MS + offset_ns
        check = integration.check_files
        runs = []

        def run(request):
            runs.append((request.phase, request.check_id))
            return check(request)

        # Only the verifier's clocks are synthetic. Cross a millisecond
        # boundary in 200 us, optionally with a forward wall-clock step.
        with patch.object(_flow, "time") as clock, patch.object(integration, "check_files", run):
            clock.time_ns.side_effect = lambda: start + (200_000 + extra_wall_ms * _MS if runs else 0)
            clock.monotonic_ns.side_effect = lambda: 200_000 if runs else 0
            case.export()
        self.assertEqual(runs, [(p, c) for p in ("candidate", "replay") for c in ("smoke", "unit")])
        meta = validate_export(case.directory, binding=case.binding)["metadata"]
        self.assertEqual(meta["verified_at_ms"], (start + 200_000) // _MS + extra_wall_ms)
        case.at = meta["verified_at_ms"] + 1
        return case, phase, meta

    def test_pre_verifying_run_is_not_rounded_into_the_current_phase(self):
        case, phase, meta = self.timed_export(-100_000)
        case.rejected()
        self.assertLess(meta["verified_at_ms"] - meta["elapsed_ms"], phase)

    def test_forward_wall_step_cannot_make_old_evidence_current(self):
        case, phase, meta = self.timed_export(-100_000, extra_wall_ms=25)
        case.rejected()
        self.assertLess(meta["verified_at_ms"] - meta["elapsed_ms"], phase)

    def test_fresh_run_crossing_same_boundary_is_reviewable(self):
        case, phase, meta = self.timed_export(900_000)
        self.assertEqual(case.review()["status"], "PASSED")
        self.assertEqual(meta["verified_at_ms"] - meta["elapsed_ms"], phase)

    def test_failure_goes_back_once_and_repair_uses_its_own_window(self):
        case = fixture.Verify46()
        self.addCleanup(case.doCleanups)
        case.setUp()

        def run(request):
            case.runs.append(request)
            failed = not case.feedback and request.phase == "replay" and request.check_id == "unit"
            return fixture.receipt(request, failed)

        verifier = case.make(runner=run)
        with patch.object(_flow, "time") as clock:
            clock.time_ns.return_value = 10 * _MS
            clock.monotonic_ns.return_value = _MS
            bad = case.verify(verifier)
            self.assertFalse(bad.passed)
            self.assertIs(dict(bad.results)["unit"], CheckStatus.FAILED)
            with self.assertRaises(VerificationError):
                verifier.export(case.store, binding=bad.binding)
            message, = case.feedback
            self.assertEqual((message.executor_id, message.failures, message.remaining_attempts),
                             ("writer", (("replay", "unit", "case2"),), 1))
            case.workspace = fixture.workspace("attempt2")
            case.snap = replace(case.snap, workspace_id=case.workspace.workspace_id,
                                candidate=fixture.tree(b"repaired\n"))
            clock.time_ns.return_value = 20 * _MS
            clock.monotonic_ns.return_value = 11 * _MS
            good = case.verify(verifier, fixture.FIX)
        self.assertTrue(good.passed)
        self.assertEqual(len(case.feedback), 1)
        self.assertEqual(len({r.request_id for r in case.runs}), 8)
        directory = verifier.export(case.store, binding=good.binding)
        with self.assertRaises(VerificationError):
            validate_export(directory, binding=bad.binding)
        meta = validate_export(directory, binding=good.binding)["metadata"]
        self.assertEqual((meta["attempt_number"], meta["verified_at_ms"], meta["elapsed_ms"]),
                         (2, 20, 0))
