"""Offline release A065–A076, using inert byte fixtures and independent local ports."""

from dataclasses import replace
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from autopilot.contracts import CheckStatus as Status
from autopilot.workspace_tree import prepare_workspace
from autopilot.verification import (
    Applied, Receipt, Snapshot, VerificationError, Verifier, validate_export,
)


BASE = {"src/value.txt": (b"before\n", False), "ref.txt": (b"constant\n", False)}
PROTECTED = {"checks/suite.txt": (b"pinned suite\n", False)}
SUITES = {"unit": ("case1", "case2"), "smoke": ("case3",)}
PATCH = (b"diff --git a/src/value.txt b/src/value.txt\n"
         b"--- a/src/value.txt\n+++ b/src/value.txt\n"
         b"@@ -1 +1 @@\n-before\n+after\n")
FIX = PATCH.replace(b"+after", b"+repaired")
ADD = (b"diff --git a/new.txt b/new.txt\nnew file mode 100644\n"
       b"--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+new\n"
       b"\\ No newline at end of file\n")


def tree(value=b"after\n"):
    return BASE | {"src/value.txt": (value, False)}


def workspace(attempt):
    return prepare_workspace(
        task_id="task1", stage_id="stage1", attempt_id=attempt,
        source_commit="a" * 40, expected_commit="a" * 40,
        blobs=[(p, b, x) for p, (b, x) in BASE.items()],
        baseline_files={p: {"sha256": sha256(b).hexdigest(), "executable": x}
                        for p, (b, x) in BASE.items()},
        workspace_bytes=4096, editable=("src/value.txt",), creatable=("new.txt",),
        policy={"mode": "Standard", "readable": tuple(BASE), "editable": ["src/value.txt"],
                "creatable": ["new.txt"], "protected": list(PROTECTED)})


def replay(request):
    # Oracle for these exact fixtures, not a copy of the observed candidate.
    bodies = {PATCH: tree(), FIX: tree(b"repaired\n"),
              PATCH + ADD: tree() | {"new.txt": (b"new", False)}}
    assert request.baseline == tuple((p, *BASE[p]) for p in sorted(BASE))
    return Applied(request.request_id, request.binding_digest, True, bodies[request.patch])


def receipt(request, failed=False):
    cases = tuple((name, Status.FAILED if failed and name == "case2" else Status.PASSED)
                  for name in SUITES[request.check_id])
    return Receipt(request.request_id, request.binding_digest, request.check_id,
                   int(failed), len(cases), 0, cases)


class Verify46(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name).absolute()
        info = self.store.stat()
        self.workspace = workspace("attempt1")
        self.snap = Snapshot(self.workspace.workspace_id, self.workspace.source_commit,
                             BASE.copy(), tree(), PROTECTED.copy(),
                             True, True, True, True, True, False, (info.st_dev, info.st_ino))
        self.runs = []
        self.feedback = []

    def make(self, **overrides):
        def run(request):
            self.runs.append(request)
            return receipt(request)

        kwargs = dict(executor_id="writer", required=SUITES, protected=PROTECTED,
                      plan_digest="b" * 64, image_id="sha256:" + "d" * 64,
                      verifier_digest="e" * 64, max_attempts=2, observe=lambda: self.snap,
                      replay=replay, runner=run,
                      feedback=lambda f: self.feedback.append(f) is None)
        return Verifier(**(kwargs | overrides))

    def verify(self, verifier, data=PATCH):
        return verifier.verify(self.workspace, executor_id="writer", patch=data)

    def publish(self):
        verifier = self.make()
        result = self.verify(verifier)
        return verifier.export(self.store, binding=result.binding), result.binding

    def test_A065_A066_A068_commit_freeze_original_and_protected(self):
        invalid = [
            {"source_commit": "f" * 40}, {"workspace_id": "f" * 64},
            {"original": tree()}, {"original": BASE | {"ref.txt": (b"constant\n", True)}},
            {"protected": {}}, {"protected": {"checks/suite.txt": (b"changed", False)}},
            {"protected": {"checks/suite.txt": (b"pinned suite\n", True)}},
            {"isolated": False}, {"original_read_only": 1}, {"protected_read_only": False},
            {"writers_stopped": False}, {"frozen": 1}, {"cancelled": True},
        ]
        for change in invalid:
            with self.subTest(field=next(iter(change))), self.assertRaises(VerificationError):
                self.verify(self.make(observe=lambda: replace(self.snap, **change)))
        self.assertEqual(self.runs, [])
        self.assertEqual(self.snap.original, BASE)

    def test_A067_A068_only_explicit_regular_file_changes(self):
        invalid = [BASE, {"ref.txt": BASE["ref.txt"]}, tree() | {"ref.txt": (b"other", False)},
                   tree() | {"src/value.txt": (b"after\n", True)}, tree() | PROTECTED,
                   tree() | {"new.txt": (bytearray(b"new"), False)}]
        for name in ("../escape", "/absolute", "REF.txt", "REF.txt/sub", "src\\name",
                     "other.txt", "new.txt/file", ".git/config", "checks/SUITE.txt"):
            invalid.append(tree() | {name: (b"new", False)})
        for candidate in invalid:
            with self.subTest(index=invalid.index(candidate)), self.assertRaises(VerificationError):
                self.verify(self.make(observe=lambda: replace(self.snap, candidate=candidate)))
        self.assertFalse(self.runs)

    def test_A067_A071_creation_and_missing_newline(self):
        self.snap.candidate["new.txt"] = (b"new", False)
        result = self.verify(self.make(), PATCH + ADD)
        self.assertTrue(result.passed)
        self.assertEqual(result.binding.patch_digest, sha256(PATCH + ADD).hexdigest())

    def test_A069_independent_both_passes_are_fresh(self):
        verifier = self.make()
        result = self.verify(verifier)
        self.assertTrue(result.passed)
        self.assertEqual([r.phase for r in self.runs], ["candidate"] * 2 + ["replay"] * 2)
        self.assertEqual([r.check_id for r in self.runs], ["smoke", "unit"] * 2)
        self.assertEqual(len({r.request_id for r in self.runs}), 4)
        self.assertTrue(all(r.protected == (("checks/suite.txt", b"pinned suite\n", False),)
                            for r in self.runs))
        self.assertTrue(all(r.files != r.protected for r in self.runs))
        self.assertNotIn("before", repr(self.runs))
        self.assertEqual(self.snap.original, BASE)

    def test_A069_A070_no_commands_or_empty_required_sets(self):
        for required in ({}, {"a": ()}, {"test; run": ("id",)}, {"unit": ("test", "test")},
                         {"unit": ("../path",)}, {"unit": ("",)}):
            with self.assertRaises(ValueError):
                self.make(required=required)
        with self.assertRaises(ValueError):
            self.make(protected={})

    def test_A070_missing_skipped_empty_duplicate_and_inconsistent_results(self):
        for mutation in ({"test_count": 0, "cases": ()}, {"test_count": 1},
                         {"test_count": True}, {"skipped_count": 1}, {"skipped_count": False},
                         {"cases": (("case1", Status.PASSED), ("case1", Status.PASSED))},
                         {"cases": (("case1", Status.PASSED), ("other", Status.PASSED))},
                         {"cases": (("case1", "PASSED"), ("case2", Status.PASSED))},
                         {"cases": (("case1", Status.NOT_RUN), ("case2", Status.PASSED))},
                         {"exit_code": 1}, {"exit_code": False}, {"exit_code": 127},
                         {"request_id": "stale"}, {"binding_digest": "0" * 64},
                         {"check_id": "replacement"}):
            def run(request):
                row = receipt(request)
                return replace(row, **mutation) if request.check_id == "unit" else row
            with self.subTest(field=next(iter(mutation))):
                verifier = self.make(runner=run)
                result = self.verify(verifier)
                self.assertIs(dict(result.results)["unit"], Status.INCONCLUSIVE)
                self.assertFalse(result.passed)
                with self.assertRaises(VerificationError):
                    verifier.export(self.store, binding=result.binding)
        self.assertFalse(self.feedback)

    def test_A069_unavailable_not_run_and_cancelled_during_test(self):
        def broken(request):
            raise OSError("sensitive harness diagnostic")

        def cancel(request):
            self.snap = replace(self.snap, cancelled=True)
            return receipt(request)

        for run, status in ((broken, Status.UNAVAILABLE), (lambda _: None, Status.NOT_RUN)):
            result = self.verify(self.make(runner=run))
            self.assertTrue(all(s is status for _, s in result.results))
            self.assertNotIn("sensitive", repr(result))
        with self.assertRaises(VerificationError):
            self.verify(self.make(runner=cancel))
        self.assertFalse(self.feedback)

    def test_A071_patch_content_integrity_even_if_port_would_accept(self):
        for data in (b"", b"not a patch", PATCH + PATCH, PATCH[:-1],
                     PATCH.replace(b"+after", b"+wrong"), PATCH.replace(b"-before", b"-wrong"),
                     PATCH.replace(b"@@ -1", b"@@ -2"), PATCH.replace(b"+++ b/", b"+++ b/../"),
                     PATCH.replace(b"--- a/", b"new file mode 120000\n--- a/"),
                     PATCH.replace(b"--- a/", b"rename from elsewhere\n--- a/"),
                     PATCH + b"GIT binary patch\n"):
            with self.assertRaises(VerificationError):
                self.verify(self.make(replay=lambda r: Applied(r.request_id, r.binding_digest,
                                                             True, tree())), data)
        self.assertFalse(self.runs)

    def test_A071_clean_replay_proof_is_mandatory(self):
        for change in ({"clean_apply": 1}, {"request_id": "stale"},
                       {"binding_digest": "c" * 64}, {"files": BASE}):
            with self.assertRaises(VerificationError):
                self.verify(self.make(replay=lambda r: replace(replay(r), **change)))
        self.assertFalse(self.runs)

    def test_A072_A073_A074_same_executor_new_attempt_all_checks_rerun(self):
        def run(request):
            self.runs.append(request)
            return receipt(request, request.phase == "replay" and request.check_id == "unit"
                           and len(self.feedback) == 0)

        verifier = self.make(runner=run)
        bad = self.verify(verifier)
        self.assertFalse(bad.passed)
        self.assertEqual(self.feedback[0].executor_id, "writer")
        self.assertEqual(self.feedback[0].failures, (("replay", "unit", "case2"),))
        self.assertEqual(self.feedback[0].remaining_attempts, 1)
        self.assertEqual(self.feedback[0].attempt, bad)
        with self.assertRaises(VerificationError):
            self.verify(verifier)
        self.workspace = workspace("attempt2")
        self.snap = replace(self.snap, workspace_id=self.workspace.workspace_id,
                            candidate=tree(b"repaired\n"))
        with self.assertRaises(VerificationError):
            verifier.verify(self.workspace, executor_id="someone-else", patch=FIX)
        good = self.verify(verifier, FIX)
        self.assertTrue(good.passed)
        self.assertNotEqual(bad.binding, good.binding)
        self.assertNotEqual(bad.tests_digest, good.tests_digest)
        self.assertEqual(len(self.runs), 8)
        self.assertEqual(len({r.request_id for r in self.runs}), 8)
        with self.assertRaises(VerificationError):
            verifier.export(self.store, binding=bad.binding)
        directory = verifier.export(self.store, binding=good.binding)
        with self.assertRaises(VerificationError):
            validate_export(directory, binding=bad.binding)

    def test_A073_budget_or_unconfirmed_delivery_blocks_retry(self):
        def fail(request):
            return receipt(request, request.check_id == "unit")

        verifier = self.make(max_attempts=1, runner=fail)
        self.assertFalse(self.verify(verifier).passed)
        self.assertFalse(self.feedback)
        with self.assertRaises(VerificationError):
            self.verify(verifier)
        verifier = self.make(runner=fail, feedback=lambda _: 1)
        with self.assertRaises(VerificationError):
            self.verify(verifier)
        with self.assertRaises(VerificationError):
            self.verify(verifier)

    def test_A074_no_unchanged_repair_and_no_old_receipts(self):
        verifier = self.make(runner=lambda r: receipt(r, r.check_id == "unit"))
        self.assertFalse(self.verify(verifier).passed)
        self.workspace = workspace("attempt2")
        self.snap = replace(self.snap, workspace_id=self.workspace.workspace_id)
        with self.assertRaises(VerificationError):
            self.verify(verifier)
        previous = {}

        def stale(request):
            return previous.setdefault(request.check_id, receipt(request))

        self.assertFalse(self.verify(self.make(runner=stale)).passed)

    def test_A072_A075_final_drift_or_wrong_destination(self):
        for change in ({"candidate": tree(b"other\n")}, {"original": tree()},
                       {"cancelled": True}, {"protected": {}}, {"store_id": (0, 0)}):
            verifier = self.make()
            binding = self.verify(verifier).binding
            before = self.snap
            self.snap = replace(before, **change)
            with self.assertRaises(VerificationError):
                verifier.export(self.store, binding=binding)
            self.snap = before
            with self.assertRaises(VerificationError):
                verifier.export(self.store, binding=binding)
        self.assertFalse(list(self.store.iterdir()))
        other = self.store / "original"
        other.mkdir(mode=0o700)
        verifier = self.make()
        binding = self.verify(verifier).binding
        with self.assertRaises(VerificationError):
            verifier.export(other, binding=binding)
        self.assertFalse(list(other.iterdir()))

    def test_A075_drift_while_staging_and_store_identity_swap(self):
        def observe():
            if any(self.store.glob(".pending-*")):
                return replace(self.snap, frozen=False)
            return self.snap

        verifier = self.make(observe=observe)
        binding = self.verify(verifier).binding
        with self.assertRaisesRegex(VerificationError, "freeze"):
            verifier.export(self.store, binding=binding)
        self.assertFalse(list(self.store.iterdir()))

        directory, binding = self.publish()
        fstat = os.fstat

        def swapped(fd):
            info = fstat(fd)
            if stat.S_ISDIR(info.st_mode):
                values = list(info)
                values[stat.ST_INO] += 1
                return os.stat_result(values)
            return info

        with patch("autopilot.verification._export.os.fstat", side_effect=swapped):
            with self.assertRaisesRegex(VerificationError, "directory changed"):
                validate_export(directory, binding=binding)

    def test_A075_interrupted_export_no_visible_partial_set(self):
        for operation in ("os.rename", "os.fsync"):
            verifier = self.make()
            binding = self.verify(verifier).binding
            with patch("autopilot.verification._export." + operation, side_effect=OSError("private")):
                with self.assertRaises(VerificationError) as failed:
                    verifier.export(self.store, binding=binding)
            self.assertNotIn("private", str(failed.exception))
            self.assertFalse(list(self.store.iterdir()))

    def test_A075_A076_revalidate_exact_set_and_digest_pins(self):
        directory, binding = self.publish()
        self.assertEqual({p.name for p in directory.iterdir()},
                         {"changes.patch", "tests.log", "result.json"})
        result = validate_export(directory, binding=binding)
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual((result["task_id"], result["stage_id"], result["attempt_id"]),
                         ("task1", "stage1", "attempt1"))
        self.assertEqual(result["test_count_per_pass"], 3)
        self.assertEqual(result["skipped_count"], 0)
        self.assertTrue(result["replay_passed"])
        for name in ("changes.patch", "tests.log", "result.json"):
            file = directory / name
            data = file.read_bytes()
            file.write_bytes(data + b"\n")
            with self.assertRaises(ValueError):
                validate_export(directory, binding=binding)
            file.unlink()
            with self.assertRaises(ValueError):
                validate_export(directory, binding=binding)
            file.write_bytes(data)
            file.chmod(0o600)
        for key in ("task_id", "stage_id", "attempt_id", "source_commit", "plan_digest",
                    "policy_digest", "verifier_digest", "checks_digest", "candidate_digest",
                    "baseline", "patch_digest"):
            with self.assertRaises(ValueError):
                validate_export(directory, binding=replace(binding, **{key: "9" * 64}))
        (directory / "other").write_bytes(b"unexpected")
        with self.assertRaises(ValueError):
            validate_export(directory, binding=binding)

    def test_A076_even_rehashed_forged_test_log_cannot_change_approved_suite(self):
        directory, binding = self.publish()
        log = directory / "tests.log"
        fake = json.loads(log.read_bytes())
        fake["runs"][0]["skipped_count"] = 1
        data = (json.dumps(fake, sort_keys=True, separators=(",", ":")) + "\n").encode()
        log.write_bytes(data)
        report = directory / "result.json"
        record = json.loads(report.read_bytes())
        record["artifacts"]["tests.log"] = sha256(data).hexdigest()
        data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        report.write_bytes(data)
        forged = directory.rename(self.store / ("result-" + sha256(data).hexdigest()))
        with self.assertRaises(ValueError):
            validate_export(forged, binding=binding)

    def test_A075_A076_refuse_links_and_nonprivate_artifacts(self):
        directory, binding = self.publish()
        link = self.store / "alias"
        link.symlink_to(directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            validate_export(link, binding=binding)
        file = directory / "tests.log"
        file.chmod(0o644)
        with self.assertRaises(ValueError):
            validate_export(directory, binding=binding)
        file.chmod(0o600)
        copy = self.store / "alias-log"
        # Some sandbox filesystems forbid hardlink creation (EXDEV). Pass
        # a two-link kernel observation to the real reader on every platform.
        fstat = os.fstat

        def aliased(fd):
            info = fstat(fd)
            if stat.S_ISREG(info.st_mode):
                values = list(info)
                values[stat.ST_NLINK] = 2
                return os.stat_result(values)
            return info

        with patch("autopilot.verification._export.os.fstat", side_effect=aliased):
            with self.assertRaisesRegex(VerificationError, "unsafe artifact"):
                validate_export(directory, binding=binding)
        copy.write_bytes(file.read_bytes())
        copy.chmod(0o600)
        file.unlink()
        file.symlink_to(copy)
        with self.assertRaises(ValueError):
            validate_export(directory, binding=binding)
