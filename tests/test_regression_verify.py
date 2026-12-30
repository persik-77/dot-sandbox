"""A065–A076: offline regression tests on inert blobs and private temporary files."""

from dataclasses import replace
from hashlib import sha1, sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from autopilot.workspace_tree import prepare_workspace
from autopilot.verification import (
    Applied, Snapshot, VerificationError, Verifier, validate_export,
)
from autopilot.verification import _export, _patch
import test_verify as fixture


def _index(before, after, data=fixture.PATCH):
    line = b"index " + before + b".." + after + b"\n"
    return data.replace(b"--- ", line + b"--- ", 1)


def _blob(body, algorithm=sha1):
    raw = b"blob %d\0" % len(body) + body
    return algorithm(raw, usedforsecurity=False).hexdigest().encode()


class VerificationRegressions(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).absolute()
        info = self.store.stat()
        self.workspace = fixture.workspace("attempt1")
        self.snap = Snapshot(self.workspace.workspace_id, self.workspace.source_commit,
                             fixture.BASE.copy(), fixture.tree(), fixture.PROTECTED.copy(),
                             True, True, True, True, True, False, (info.st_dev, info.st_ino))

    def verifier(self, **overrides):
        options = dict(executor_id="writer", required=fixture.SUITES, protected=fixture.PROTECTED,
                       plan_digest="b" * 64, image_id="sha256:" + "d" * 64,
                       verifier_digest="e" * 64, max_attempts=2, observe=lambda: self.snap,
                       replay=fixture.replay, runner=fixture.receipt, feedback=lambda _: False)
        return Verifier(**(options | overrides))

    def verify(self, verifier, data=fixture.PATCH):
        return verifier.verify(self.workspace, executor_id="writer", patch=data)

    def publish(self, verifier, data=fixture.PATCH):
        result = self.verify(verifier, data)
        self.assertTrue(result.passed)
        return verifier.export(self.store, binding=result.binding), result.binding

    def test_A065_A067_inconsistent_workspace_cannot_claim_a_grant(self):
        first, second = self.workspace._entries
        original = self.workspace
        for changes in ({"total_bytes": 1}, {"editable": "src/value.txt.suffix"},
                        {"editable": ("src/value.txt", "src/value.txt")},
                        {"creatable": ("../new.txt",)},
                        {"_entries": (replace(first, sha256="0" * 64), second)}):
            with self.subTest(field=next(iter(changes))):
                self.workspace = replace(original, **changes)
                self.snap = replace(self.snap, workspace_id=self.workspace.workspace_id)
                with self.assertRaises(VerificationError):
                    self.verify(self.verifier())

    def test_A071_index_must_describe_the_actual_preimage_and_postimage(self):
        old = _blob(b"before\n")
        new = _blob(b"after\n")
        replays = []

        def accept(request):
            replays.append(request)
            return Applied(request.request_id, request.binding_digest, True, fixture.tree())

        for before, after in ((b"0000000", new), (old, b"0000000"), (new, old),
                              (old, new + b"0"), (_blob(b"before\n", sha256), new)):
            with self.subTest(before=before, after=after), self.assertRaises(VerificationError):
                self.verify(self.verifier(replay=accept), _index(before, after))
        self.assertFalse(replays)

    def test_A071_creation_cannot_reference_an_existing_blob(self):
        candidate = fixture.tree() | {"new.txt": (b"new", False)}
        self.snap = replace(self.snap, candidate=candidate)
        data = fixture.PATCH + _index(_blob(b"before\n")[:7], _blob(b"new")[:7], fixture.ADD)
        with self.assertRaises(VerificationError):
            self.verify(self.verifier(replay=lambda r: Applied(
                r.request_id, r.binding_digest, True, candidate.copy())), data)

    def test_A071_full_and_abbreviated_git_blob_ids(self):
        for size, algorithm in ((40, sha1), (64, sha256)):
            self.workspace = replace(self.workspace, source_commit="a" * size)
            self.snap = replace(self.snap, workspace_id=self.workspace.workspace_id,
                                source_commit=self.workspace.source_commit)
            for width in (7, size):
                data = _index(_blob(b"before\n", algorithm)[:width],
                              _blob(b"after\n", algorithm)[:width])

                def replay(request):
                    self.assertEqual(request.patch, data)
                    return Applied(request.request_id, request.binding_digest, True, fixture.tree())

                with self.subTest(size=size, width=width):
                    self.assertTrue(self.verify(self.verifier(replay=replay), data).passed)

    def test_A072_duplicate_challenge_is_not_a_passing_attempt(self):
        verifier = self.verifier()
        with patch("autopilot.verification._flow.new_id", return_value="b" * 32):
            with self.assertRaises(VerificationError):
                self.verify(verifier)

    def test_A069_A073_port_error_text_never_crosses_verifier_boundary(self):
        def broken(*args):
            raise VerificationError("internal observer detail")

        for options in ({"observe": broken}, {"replay": broken},
                        {"runner": lambda r: fixture.receipt(r, r.check_id == "unit"),
                         "feedback": broken}):
            with self.subTest(port=tuple(options)):
                with self.assertRaises(VerificationError) as error:
                    self.verify(self.verifier(**options))
                self.assertNotIn("internal observer detail", str(error.exception))

    def test_A075_recheck_private_directories_before_rename(self):
        for target in ("store", "pending"):
            with self.subTest(target=target), tempfile.TemporaryDirectory(dir=".") as scratch:
                self.store = Path(scratch).absolute()
                info = self.store.stat()
                self.snap = replace(self.snap, store_id=(info.st_dev, info.st_ino))

                def observe():
                    for pending in self.store.glob(".pending-*"):
                        (pending if target == "pending" else self.store).chmod(0o755)
                    return self.snap

                with self.assertRaises(VerificationError):
                    self.publish(self.verifier(observe=observe))
                self.assertEqual(list(self.store.iterdir()), [])

    def test_A075_late_destination_collision_does_not_replace_empty_directory(self):
        collisions = []

        def observe():
            for pending in self.store.glob(".pending-*"):
                result = (pending / "result.json").read_bytes()
                other = self.store / ("result-" + sha256(result).hexdigest())
                if not collisions:
                    other.mkdir(mode=0o700)
                    collisions.append((other, other.stat().st_ino))
            return self.snap

        with self.assertRaises(VerificationError):
            self.publish(self.verifier(observe=observe))
        self.assertEqual(len(collisions), 1)
        directory, inode = collisions[0]
        self.assertEqual(directory.stat().st_ino, inode)
        self.assertEqual(list(directory.iterdir()), [])

    def test_A075_cancelled_during_commit_is_not_announced_as_current(self):
        def observe():
            return replace(self.snap, cancelled=any(self.store.glob("result-*")))

        verifier = self.verifier(observe=observe)
        binding = self.verify(verifier).binding
        with self.assertRaises(VerificationError):
            verifier.export(self.store, binding=binding)
        # A committed but unacknowledged set requires reconciliation, not a retry.
        with self.assertRaises(VerificationError):
            verifier.export(self.store, binding=binding)

    def test_A076_evidence_changed_between_reads_is_not_a_valid_set(self):
        directory, binding = self.publish(self.verifier())
        read = _export._read

        def changed(fd, name):
            if name == "tests.log":
                (directory / "changes.patch").write_bytes(b"modified during validation\n")
            return read(fd, name)

        with patch.object(_export, "_read", side_effect=changed):
            with self.assertRaises(VerificationError):
                validate_export(directory, binding=binding)

    def test_A067_A076_project_only_canonical_paths_from_verified_bytes(self):
        self.snap.candidate["new.txt"] = (b"new", False)
        directory, binding = self.publish(self.verifier(), fixture.PATCH + fixture.ADD)
        report = validate_export(directory, binding=binding)
        self.assertEqual(report["changed_paths"], ["new.txt", "src/value.txt"])
        self.assertEqual(report["artifacts"]["changes.patch"], binding.patch_digest)
        # Derived data must not require rewriting a v1 artifact or trusting a new field.
        self.assertNotIn("changed_paths", json.loads((directory / "result.json").read_bytes()))

    def test_A067_paths_with_spaces_and_header_like_payload_are_unambiguous(self):
        path = "src/part b/same file.txt"
        before, after = b"before\n", b"diff --git a/no.txt b/no.txt\n"
        self.workspace = prepare_workspace(
            task_id="task1", stage_id="stage1", attempt_id="attempt1",
            source_commit="a" * 40, expected_commit="a" * 40, blobs=[(path, before, False)],
            baseline_files={path: {"sha256": sha256(before).hexdigest(), "executable": False}},
            workspace_bytes=4096, editable=(path,),
            policy={"mode": "Standard", "readable": [path], "editable": [path],
                    "creatable": [], "protected": list(fixture.PROTECTED)})
        self.snap = replace(self.snap, workspace_id=self.workspace.workspace_id,
                            original={path: (before, False)}, candidate={path: (after, False)})
        data = fixture.PATCH.replace(b"src/value.txt", path.encode()).replace(b"+after\n", b"+" + after)

        def replay(request):
            self.assertEqual(request.patch, data)
            return Applied(request.request_id, request.binding_digest, True, {path: (after, False)})

        directory, binding = self.publish(self.verifier(replay=replay), data)
        self.assertEqual(validate_export(directory, binding=binding)["changed_paths"], [path])

    def test_A067_projected_paths_must_agree_with_both_file_headers(self):
        for line in (b"--- a/", b"+++ b/"):
            data = fixture.PATCH.replace(line + b"src/value.txt", line + b"other.txt")
            with self.subTest(line=line), self.assertRaises(VerificationError):
                _patch.patch_paths(data)

    def test_A075_failed_staging_never_removes_replacement_files(self):
        retained = []

        def observe():
            for pending in self.store.glob(".pending-*"):
                original = pending / "changes.patch"
                original.rename(pending / "moved")
                original.write_bytes(b"independent entry\n")
                retained.append(original)
                return replace(self.snap, frozen=False)
            return self.snap

        with self.assertRaises(VerificationError):
            self.publish(self.verifier(observe=observe))
        self.assertEqual(len(retained), 1)
        self.assertTrue(retained[0].is_file())
        self.assertEqual(retained[0].read_bytes(), b"independent entry\n")
        self.assertFalse(any(self.store.glob("result-*")))
