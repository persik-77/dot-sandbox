"""Offline checks for A023: raw Git observations only, no checkout or writes."""

from dataclasses import FrozenInstanceError
import hashlib
import unittest
from unittest.mock import Mock, call

from autopilot.contracts import ConflictError, ContractError, PolicyError
from autopilot.source_pin import (
    SnapshotConflict, SnapshotDenied, SnapshotError, SnapshotUnavailable,
    SourceSnapshot, snapshot_source,
)


COMMIT = "0123456789abcdef" * 2 + "12345678"
TREE = "abcdef01" * 5


def line(value):
    return value.encode("ascii") + b"\n"


def evidence(commit=COMMIT, tree=TREE):
    return [line(commit), b"commit\n", line(tree), b"tree\n", line(commit)]


class UntrustedText(str):
    def __eq__(self, other):
        raise AssertionError("Unexpected user equality")

    def __str__(self):
        raise AssertionError("Unexpected user formatting")


class SourceSnapshotTests(unittest.TestCase):
    def test_exact_ref_and_only_pinned_objects_are_read(self):
        reader = Mock(side_effect=evidence())
        pin = snapshot_source("my-bot", "release/1.2", git=reader)
        self.assertEqual(pin, SourceSnapshot("my-bot", "release/1.2", COMMIT, TREE))
        tip = call("my-bot", "show-ref", "--verify", "--hash", "--", "refs/heads/release/1.2")
        self.assertEqual(reader.call_args_list, [
            tip,
            call("my-bot", "cat-file", "-t", COMMIT),
            call("my-bot", "rev-parse", "--verify", "--end-of-options", COMMIT + "^{tree}"),
            call("my-bot", "cat-file", "-t", TREE),
            tip,
        ])

    def test_sha256_repository_and_pinned_retry(self):
        commit, tree = "a" * 64, "b" * 64
        reader = Mock(side_effect=evidence(commit, tree) * 2)
        first = snapshot_source("app", "main", git=reader)
        again = snapshot_source("app", "main", git=reader, expected_commit=first.source_commit)
        self.assertEqual(first, again)
        self.assertEqual(first.source_tree, tree)
        self.assertEqual(first.source_commit, commit)
        self.assertEqual(first.snapshot_digest, again.snapshot_digest)
        self.assertEqual(reader.call_count, 10)  # No cached success on replay.

    def test_detached_payload_and_independent_digest(self):
        pin = snapshot_source("app", "main", git=Mock(side_effect=evidence()))
        payload = pin.as_dict()
        self.assertEqual(payload, {
            "branch": "main", "project_id": "app", "source_commit": COMMIT, "source_tree": TREE,
        })
        canonical = ('{"branch":"main","project_id":"app","source_commit":"' + COMMIT
                     + '","source_tree":"' + TREE + '"}')
        expected = hashlib.sha256(canonical.encode()).hexdigest()
        payload.clear()
        self.assertEqual(pin.snapshot_digest, expected)
        with self.assertRaises(FrozenInstanceError):
            pin.source_commit = TREE
        for other in (SourceSnapshot("other", "main", COMMIT, TREE),
                      SourceSnapshot("app", "next", COMMIT, TREE),
                      SourceSnapshot("app", "main", "f" * 40, TREE),
                      SourceSnapshot("app", "main", COMMIT, "f" * 40)):
            self.assertNotEqual(other.snapshot_digest, expected)

    def test_bad_arguments_are_rejected_before_io(self):
        reader = Mock()
        for project in ("", None, True, 4, "a/b", "/private", "App", "a" * 49,
                        "app\n", UntrustedText("app")):
            with self.subTest(project=repr(project)), self.assertRaises(SnapshotError):
                snapshot_source(project, "main", git=reader)
        for branch in ("", False, None, b"main", "HEAD", "refs/heads/main", "--help",
                       "main~1", "main^", "a..b", "main:other", "a//b", "a/.x",
                       "a.lock/b", "main.", "/main", "main/", "main\n", "a b",
                       "main@{1}", "x;run", "a" * 256, UntrustedText("main")):
            with self.subTest(branch=repr(branch)), self.assertRaises(SnapshotError):
                snapshot_source("app", branch, git=reader)
        for expected in ("", False, b"abc", COMMIT[:7], COMMIT.upper(), COMMIT + "\n",
                         "0" * 40, "0" * 64, "g" * 40, UntrustedText(COMMIT)):
            with self.subTest(pin=repr(expected)), self.assertRaises(SnapshotError):
                snapshot_source("app", "main", git=reader, expected_commit=expected)
        reader.assert_not_called()
        with self.assertRaises(SnapshotError):
            snapshot_source("app", "main", git=None)

    def test_invalid_reconstructed_metadata(self):
        for commit, tree in ((COMMIT, COMMIT), (COMMIT, "f" * 64), ("0" * 40, TREE),
                             (COMMIT, None), (COMMIT, "0" * 40), ("HEAD", TREE)):
            with self.subTest(commit=commit, tree=tree), self.assertRaises(SnapshotError):
                SourceSnapshot("app", "main", commit, tree)

    def test_no_empty_evidence_or_absent_branch_fallback(self):
        for index in range(5):
            for bad in (b"", None, b"\n", "", bytearray(b"commit\n")):
                with self.subTest(index=index, bad=bad):
                    rows = evidence()
                    rows[index] = bad
                    reader = Mock(side_effect=rows)
                    with self.assertRaises(SnapshotUnavailable):
                        snapshot_source("app", "main", git=reader)
                    self.assertEqual(reader.call_count, index + 1)

    def test_malformed_object_output_is_not_trimmed_or_executed(self):
        for bad in (line("0" * 40), line("0" * 64), line(COMMIT[:10]), line(COMMIT.upper()),
                    line("g" * 40), b"\xff" * 40 + b"\n", COMMIT.encode(), line(COMMIT) * 2,
                    line(COMMIT + "\r"), b" " + line(COMMIT), b"--help\n", b"cat /private\n"):
            for index in (0, 2, 4):
                with self.subTest(index=index, bad=bad):
                    rows = evidence()
                    rows[index] = bad
                    reader = Mock(side_effect=rows)
                    with self.assertRaises(SnapshotUnavailable):
                        snapshot_source("app", "main", git=reader)
                    self.assertEqual(reader.call_count, index + 1)

    def test_ref_must_name_commit_and_tree_must_exist(self):
        for index, bad in ((1, b"tag\n"), (1, b"tree\n"), (1, b"commit\nextra"),
                           (2, line(COMMIT)), (2, line("a" * 64)), (3, b"blob\n"),
                           (3, b"commit\n"), (3, b"tree \n")):
            with self.subTest(index=index, bad=bad):
                rows = evidence()
                rows[index] = bad
                reader = Mock(side_effect=rows)
                with self.assertRaises(SnapshotUnavailable):
                    snapshot_source("app", "main", git=reader)
                self.assertEqual(reader.call_count, index + 1)

    def test_denial_and_read_failures_are_sanitized_and_not_retried(self):
        for original, public in ((PermissionError, SnapshotDenied), (PolicyError, SnapshotDenied),
                                 (FileNotFoundError, SnapshotUnavailable),
                                 (TimeoutError, SnapshotUnavailable), (ValueError, SnapshotUnavailable)):
            for index in range(5):
                with self.subTest(failure=original, index=index):
                    rows = evidence()
                    rows[index] = original("/internal/repo")
                    reader = Mock(side_effect=rows)
                    with self.assertRaises(public) as raised:
                        snapshot_source("app", "main", git=reader)
                    self.assertIsInstance(raised.exception, ContractError)
                    self.assertIsInstance(raised.exception, SnapshotError)
                    if public is SnapshotDenied:
                        self.assertIsInstance(raised.exception, PolicyError)
                    self.assertNotIn("/internal", str(raised.exception))
                    self.assertIsNone(raised.exception.__context__)
                    self.assertEqual(reader.call_count, index + 1)

    def test_stale_replay_and_race_do_not_repin(self):
        reader = Mock(side_effect=evidence() + [line("f" * 40)])
        old = snapshot_source("app", "main", git=reader)
        with self.assertRaises(SnapshotConflict) as stale:
            snapshot_source("app", "main", git=reader, expected_commit=old.source_commit)
        self.assertIsInstance(stale.exception, ConflictError)
        self.assertEqual(reader.call_count, 6)
        self.assertEqual(old.source_commit, COMMIT)

        rows = evidence()
        rows[-1] = line("e" * 40)
        moved = Mock(side_effect=rows)
        with self.assertRaises(SnapshotConflict):
            snapshot_source("app", "main", git=moved, expected_commit=COMMIT)
        self.assertEqual(moved.call_count, 5)


if __name__ == "__main__":
    unittest.main()
