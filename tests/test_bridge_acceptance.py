"""A048: stateful in-memory doubles only. No package or client is executed."""

from dataclasses import replace
from hashlib import sha256
import unittest

from autopilot.bridge_acceptance import (
    InstallConflict, InstallError, InstallRefused, InstallTimeout, Models,
    Release, Snapshot, check_clean_install,
)


ARTIFACT = b"synthetic distribution bytes"
FILES = (("bridge/__init__.py", sha256(b"fixture contents").hexdigest()),)
RELEASE = Release("fixture-bridge", "1.0", sha256(ARTIFACT).hexdigest(), FILES)
SIGNATURE = b"fixture approval"  # opaque marker, not cryptographic material
STEPS = ("baseline", "install", "installed", "start", "started", "denied_models",
         "models", "reconcile", "stop", "stopped", "uninstall", "removed")


class Local:
    """Observe mutable state independently of mutation acknowledgements."""

    def __init__(self):
        self.target = Snapshot(
            request_id="", target_id="trial1", isolated=True, offline=True,
            settled=True, private_state=False, draft_present=False, owner=None,
            installed=None, files=(), running=False, bind=None, auth_required=None,
        )
        self.calls = []
        self.claims = {}
        self.before = {}
        self.after = {}
        self.t = 10

    def reserve(self, run_id, pin):
        if run_id in self.claims:
            return False
        self.claims[run_id] = pin
        return True

    def run(self, **changes):
        def approved(message, signature):
            return message == RELEASE.signed_message() and signature == SIGNATURE

        inputs = dict(run_id="trial1", release=RELEASE, artifact=ARTIFACT,
                      signature=SIGNATURE, verify_signature=approved,
                      reserve=self.reserve, adapter=self, clock_ms=lambda: self.t)
        return check_clean_install(**(inputs | changes))

    def enter(self, request):
        self.calls.append(request)
        self.t += 1
        if request.step in self.before:
            raise self.before[request.step]

    def reply(self, request, evidence):
        if request.step in self.after:
            return self.after[request.step](evidence)
        return evidence

    def inspect(self, request):
        self.enter(request)
        return self.reply(request, replace(self.target, request_id=request.request_id))

    def install(self, request, artifact):
        self.enter(request)
        if artifact != ARTIFACT or self.target.installed is not None:
            raise PermissionError
        self.target = replace(self.target, owner=request.run_id, files=FILES,
                              installed=("fixture-bridge", "1.0", sha256(artifact).hexdigest()))
        return self.reply(request, request.request_id)

    def start(self, request):
        self.enter(request)
        self.target = replace(self.target, running=True, bind=request.bind,
                              auth_required=request.auth_required)
        return self.reply(request, request.request_id)

    def models(self, request, *, authorized):
        self.enter(request)
        if not self.target.running:
            raise PermissionError
        response = Models(request.request_id, 200, ("fixture",)) if authorized else (
            Models(request.request_id, 401, ()))
        return self.reply(request, response)

    def stop(self, request):
        self.enter(request)
        self.target = replace(self.target, running=False, bind=None, auth_required=None)
        return self.reply(request, request.request_id)

    def uninstall(self, request):
        self.enter(request)
        if self.target.running or self.target.owner != request.run_id:
            raise PermissionError
        self.target = replace(self.target, owner=None, installed=None, files=())
        return self.reply(request, request.request_id)

    @property
    def steps(self):
        return tuple(r.step for r in self.calls)


def lost(_):
    raise TimeoutError("do not echo /private/workspace")


class CleanInstallTests(unittest.TestCase):
    def failure(self, fake, kind=InstallError, **changes):
        with self.assertRaises(kind) as caught:
            fake.run(**changes)
        error = caught.exception
        self.assertNotIn("/private", str(error) + str(error.cleanup_error))
        self.assertEqual(error.steps, fake.steps)
        return error

    def test_isolated_lifecycle_with_negative_and_positive_smoke(self):
        f = Local()
        initial = f.target
        report = f.run()
        self.assertEqual((report.status, report.cleanup, report.model_count),
                         ("PASSED", "PASSED", 1))
        self.assertEqual(f.target, initial)
        self.assertEqual(report.steps, STEPS)
        self.assertEqual(f.steps, STEPS)
        self.assertEqual(report.release_digest, f.claims["trial1"])
        self.assertEqual(len({r.request_id for r in f.calls}), len(STEPS))
        self.assertTrue(all(r.offline is True and r.auth_required is True
                            and r.bind == "127.0.0.1" for r in f.calls))
        self.assertNotIn("bridge/", repr(f.calls) + repr(report))
        self.assertNotIn("fixture approval", repr(f.calls))

    def test_same_fixture_is_deterministic(self):
        a, b = Local(), Local()
        self.assertEqual(a.run(), b.run())
        self.assertEqual(a.calls, b.calls)

    def test_replay_never_installs_twice(self):
        f = Local()
        f.run()
        with self.assertRaises(InstallConflict) as caught:
            f.run()
        self.assertEqual(caught.exception.step, "reserve")
        self.assertEqual(caught.exception.steps, ())
        self.assertEqual(f.steps, STEPS)

    def test_bad_signature_or_truthy_non_boolean_cannot_claim(self):
        for opts in (dict(signature=b"wrong"), dict(verify_signature=lambda *_: 1),
                     dict(verify_signature=lambda *_: None)):
            f = Local()
            self.assertEqual(self.failure(f, InstallRefused, **opts).step, "signature")
            self.assertFalse(f.calls or f.claims)

    def test_signature_covers_distribution_version_and_files(self):
        for changes in (dict(distribution="another"), dict(version="2.0"),
                        dict(files=(("different.py", "a" * 64),))):
            f = Local()
            self.failure(f, InstallRefused, release=replace(RELEASE, **changes))
            self.assertFalse(f.calls or f.claims)

    def test_wrong_artifact_before_signature_and_reservation(self):
        f = Local()
        error = self.failure(f, InstallConflict, artifact=b"modified", verify_signature=None)
        self.assertEqual(error.step, "artifact")
        self.assertFalse(f.calls or f.claims)

    def test_invalid_budget_ids_and_missing_data(self):
        for opts in (dict(timeout_ms=True), dict(cleanup_ms=0), dict(timeout_ms=60_001),
                     dict(run_id="/private/target"), dict(signature=b""),
                     dict(artifact=bytearray(ARTIFACT)), dict(release=None)):
            f = Local()
            self.assertEqual(self.failure(f, **opts).step, "input")
            self.assertFalse(f.calls or f.claims)

    def test_reject_unsafe_or_ambiguous_inventory_before_ports(self):
        bad_paths = ("../leaf", "/private/item", "a\\b", "c:/file", ".env",
                     "a//b", "profiles/a", "a/session.key", "x.session", "a./b")
        bad = [((p, "a" * 64),) for p in bad_paths]
        bad.extend([(), FILES + FILES, (("x", "z" * 64),),
                    (("A", "a" * 64), ("a", "b" * 64)),
                    (("a", "a" * 64), ("a/b", "b" * 64))])
        for files in bad:
            f = Local()
            self.assertEqual(self.failure(f, release=replace(RELEASE, files=files)).step, "release")
            self.assertFalse(f.calls or f.claims)

    def test_refused_claim(self):
        f = Local()
        self.assertEqual(self.failure(f, InstallConflict, reserve=lambda *_: 1).step, "reserve")
        self.assertFalse(f.calls)

    def test_missing_teardown_or_probe_port_blocks_all_mutations(self):
        for name in ("stop", "uninstall", "models", "inspect"):
            f = Local()
            setattr(f, name, None)
            self.assertEqual(self.failure(f, InstallRefused).step, "adapter")
            self.assertFalse(f.calls or f.claims)

    def test_foreign_draft_is_never_touched(self):
        f = Local()
        f.target = replace(f.target, draft_present=True)
        error = self.failure(f, InstallRefused)
        self.assertEqual((f.steps, error.cleanup), (("baseline",), "NOT_RUN"))
        self.assertIs(f.target.draft_present, True)

    def test_dirty_shared_or_unknown_baseline_has_no_mutation(self):
        for attrs in (dict(owner="someone"), dict(files=FILES), dict(private_state=True),
                      dict(settled=1), dict(offline=False), dict(isolated=None),
                      dict(target_id="different"), dict(running=True), dict(bind="127.0.0.1"),
                      dict(installed=("fixture-bridge", "1.0", RELEASE.artifact_sha256))):
            f = Local()
            f.target = replace(f.target, **attrs)
            self.failure(f)
            self.assertEqual(f.steps, ("baseline",))

    def test_install_refusal_never_starts_or_uninstalls(self):
        f = Local()
        f.before["install"] = PermissionError("/private/forbidden")
        error = self.failure(f, InstallRefused)
        self.assertEqual(f.steps, ("baseline", "install", "reconcile", "removed"))
        self.assertEqual(error.cleanup, "PASSED")
        self.assertIsNone(error.__context__)

    def test_lost_mutation_ack_reconciles_without_resend(self):
        for step in ("install", "start"):
            f = Local()
            f.after[step] = lost
            error = self.failure(f, InstallTimeout)
            self.assertEqual(error.step, step)
            self.assertEqual(error.cleanup, "PASSED")
            self.assertEqual(f.steps.count(step), 1)
            self.assertEqual(f.steps.count("stop"), int(step == "start"))
            self.assertEqual(f.steps.count("uninstall"), 1)
            self.assertNotIn("models", f.steps)
            with self.assertRaises(InstallConflict):
                f.run()
            self.assertEqual(f.steps.count("install"), 1)

    def test_deadline_even_when_adapter_returns_success(self):
        f = Local()
        error = self.failure(f, InstallTimeout, timeout_ms=4, cleanup_ms=9)
        self.assertEqual((error.step, error.cleanup), ("start", "PASSED"))
        self.assertEqual([r.timeout_ms for r in f.calls], [4, 3, 2, 1, 9, 8, 7, 6, 5])

    def test_clock_is_not_optional_or_allowed_to_regress(self):
        for values in ((True,), (1, 0), (1, None)):
            f = Local()
            ticks = iter(values)
            self.assertEqual(self.failure(f, clock_ms=lambda: next(ticks)).step, "clock")
            self.assertFalse(f.calls)

    def test_no_blind_cleanup_for_unsettled_or_foreign_target(self):
        for attrs in (dict(settled=False), dict(owner="other"), dict(target_id="different"),
                      dict(draft_present=True), dict(files=()), dict(private_state=True)):
            f = Local()
            f.after["start"] = lost
            f.after["reconcile"] = lambda s: replace(s, **attrs)
            error = self.failure(f, InstallTimeout)
            self.assertEqual(error.cleanup, "INCONCLUSIVE")
            self.assertIn("reconcile", error.cleanup_error)
            self.assertEqual(f.steps[-1], "reconcile")

    def test_receipt_without_actual_installation_is_not_enough(self):
        f = Local()
        f.install = lambda r, _: (f.enter(r), r.request_id)[1]
        error = self.failure(f, InstallConflict)
        self.assertEqual(error.step, "installed")
        self.assertNotIn("start", f.steps)
        self.assertNotIn("uninstall", f.steps)

    def test_wrong_version_unexpected_files_and_bad_digest_block_start(self):
        for attrs in (dict(installed=("fixture-bridge", "2.0", RELEASE.artifact_sha256)),
                      dict(files=(("unexpected.py", "a" * 64),)),
                      dict(files=(("bridge/__init__.py", "a" * 64),)),
                      dict(installed=("fixture-bridge", "1.0", "b" * 64))):
            f = Local()
            f.after["installed"] = lambda s: replace(s, **attrs)
            error = self.failure(f, InstallConflict)
            self.assertEqual(error.step, "installed")
            self.assertNotIn("start", f.steps)

    def test_wrong_request_is_not_proof_at_any_stage(self):
        for step in STEPS:
            f = Local()
            f.after[step] = lambda v: "old" if type(v) is str else replace(v, request_id="old")
            error = self.failure(f, InstallConflict)
            self.assertEqual(error.step, step)
            self.assertEqual(f.steps.count(step), 1)

    def test_unsafe_owned_service_stops_without_a_probe(self):
        for attrs in (dict(bind="0.0.0.0"), dict(bind="localhost"), dict(auth_required=1),
                      dict(auth_required=False)):
            f = Local()

            def change_defaults(receipt):
                f.target = replace(f.target, **attrs)
                return receipt

            f.after["start"] = change_defaults
            self.assertEqual(self.failure(f, InstallConflict).step, "started")
            self.assertNotIn("denied_models", f.steps)
            self.assertEqual(f.steps[-4:], ("stop", "stopped", "uninstall", "removed"))

    def test_public_model_list_or_denial_leak_fails_before_authorized_call(self):
        for status, ids in ((200, ()), (401, ("unexpected",)), (403, ())):
            f = Local()
            f.after["denied_models"] = lambda v: replace(v, status_code=status, model_ids=ids)
            self.failure(f, InstallRefused)
            self.assertNotIn("models", f.steps)

    def test_model_list_must_be_nonempty_well_formed_and_authenticated(self):
        for status, ids in ((401, ()), (200, ()), (200, ("x", "x")), (200, ("",)),
                            (200, ("/private/model",)), (200, ("x",) * 257), (200, ["x"])):
            f = Local()
            f.after["models"] = lambda v: replace(v, status_code=status, model_ids=ids)
            self.assertEqual(self.failure(f).cleanup, "PASSED")
            self.assertEqual(f.steps, STEPS)

    def test_missing_and_faulty_adapter_evidence_is_sanitized(self):
        f = Local()
        f.before["models"] = OSError("/private/file")
        error = self.failure(f)
        self.assertIsNone(error.__context__)
        self.assertEqual(error.cleanup, "PASSED")
        f = Local()
        f.after["baseline"] = lambda _: None
        self.assertEqual(self.failure(f).step, "baseline")

    def test_lost_stop_or_uninstall_not_repeated(self):
        for step in ("stop", "uninstall"):
            f = Local()
            f.after[step] = lost
            error = self.failure(f, InstallTimeout)
            self.assertEqual((error.step, error.cleanup), (step, "INCONCLUSIVE"))
            self.assertEqual(f.steps[-2:], (step, "audit_cleanup"))
            self.assertEqual(f.steps.count(step), 1)
            state = "installed" if step == "stop" else "empty"
            self.assertIn("observed " + state, error.cleanup_error)

    def test_failed_cleanup_audit_never_retries_or_resets_deadline(self):
        f = Local()
        f.after["stop"] = lost
        f.before["audit_cleanup"] = OSError("/private/audit")
        error = self.failure(f, InstallTimeout, cleanup_ms=12)
        self.assertIn("audit_cleanup", error.cleanup_error)
        self.assertEqual(f.steps[-3:], ("reconcile", "stop", "audit_cleanup"))
        self.assertEqual([r.timeout_ms for r in f.calls[-3:]], [12, 11, 10])

    def test_primary_error_survives_cleanup_failure(self):
        f = Local()
        f.before["models"] = PermissionError("/private/denied")
        f.before["stop"] = OSError("/private/path")
        error = self.failure(f, InstallRefused)
        self.assertEqual((error.step, error.cleanup), ("models", "INCONCLUSIVE"))
        self.assertIn("stop", error.cleanup_error)
        self.assertNotIn("uninstall", f.steps)

    def test_positive_uninstall_ack_with_residue_cannot_pass(self):
        f = Local()
        f.after["removed"] = lambda s: replace(s, files=FILES)
        error = self.failure(f, InstallConflict)
        self.assertEqual((error.step, error.cleanup), ("removed", "INCONCLUSIVE"))

    def test_service_disappearing_before_teardown_is_not_a_pass(self):
        f = Local()

        def crash(reply):
            f.target = replace(f.target, running=False, bind=None, auth_required=None)
            return reply

        f.after["models"] = crash
        error = self.failure(f, InstallConflict)
        self.assertEqual((error.step, error.cleanup), ("reconcile", "PASSED"))
        self.assertNotIn("stop", f.steps)

    def test_cleanup_deadline_cannot_hide_a_timeout(self):
        f = Local()
        error = self.failure(f, InstallTimeout, cleanup_ms=1)
        self.assertEqual(error.step, "reconcile")
        self.assertEqual(error.cleanup, "INCONCLUSIVE")
        self.assertNotIn("uninstall", f.steps)


if __name__ == "__main__":
    unittest.main()
