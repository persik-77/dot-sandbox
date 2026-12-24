"""Offline A032 controls. No checkout, subprocess, Git or source execution."""

from dataclasses import FrozenInstanceError
from hashlib import sha256
import json
from pathlib import PurePosixPath
import unittest

from autopilot.contracts import ConflictError, PolicyError, digest
from autopilot.workspace_tree import (
    WorkspaceConflict, WorkspaceDenied, WorkspaceError, prepare_workspace,
)


def request(blobs=None):
    if blobs is None:
        blobs = [
            (PurePosixPath("src/main.py"), b"print('inert data')\r\n", True),
            ("docs/notes.txt", "текст\n".encode(), False),
        ]
    baseline = {
        str(path): {"sha256": sha256(data).hexdigest(), "executable": executable}
        for path, data, executable in blobs
    }
    return {
        "task_id": "job1", "stage_id": "S1", "attempt_id": "try1",
        "source_commit": "a" * 40, "expected_commit": "a" * 40,
        "blobs": blobs, "baseline_files": baseline, "workspace_bytes": 4096,
        "policy": {
            "mode": "Standard", "readable": list(baseline),
            "editable": ["src/main.py"], "creatable": ["tests/new.py"],
            "protected": ["tests/locked.py"],
        },
    }


class WorkspaceTests(unittest.TestCase):
    def test_core_triples_and_pinned_metadata(self):
        args = request()
        work = prepare_workspace(**args, editable=["src/main.py"], creatable=["tests/new.py"])
        self.assertEqual(work.files, ("docs/notes.txt", "src/main.py"))
        self.assertEqual(work.total_bytes, sum(len(b) for _, b, _ in args["blobs"]))
        self.assertEqual(work.blobs[1], args["blobs"][0])
        self.assertEqual(work.blobs[0][0], PurePosixPath("docs/notes.txt"))
        self.assertEqual(work.baseline_digest, digest(args["baseline_files"]))
        metadata = work.manifest()
        self.assertEqual(metadata["baseline_files"], args["baseline_files"])
        self.assertEqual(metadata["scopes"], {"editable": ["src/main.py"], "new": ["tests/new.py"]})
        self.assertNotIn("tests/new.py", work.contents())
        self.assertNotIn("tests/locked.py", work.contents())
        self.assertNotIn("inert data", json.dumps(metadata))
        self.assertNotIn("inert data", repr(work))
        self.assertRegex(work.workspace_id, "^[0-9a-f]{64}$")

    def test_copy_and_views_do_not_mutate_source_or_one_another(self):
        args = request()
        work = prepare_workspace(**args)
        original = args["blobs"][0][1]
        tree = work.contents()
        tree["src/main.py"] = b"changed"
        tree.clear()
        self.assertEqual(args["blobs"][0][1], original)
        metadata = work.manifest()
        metadata["baseline_files"].clear()
        metadata["scopes"]["new"].append("other.txt")
        args["blobs"].clear()
        args["policy"]["readable"].clear()
        args["baseline_files"].clear()
        self.assertEqual(work.contents()["src/main.py"], original)
        self.assertEqual(len(work.manifest()["baseline_files"]), 2)
        self.assertEqual(work.manifest()["scopes"], {"editable": [], "new": []})
        with self.assertRaises(FrozenInstanceError):
            work.attempt_id = "other"

    def test_permutations_and_repeated_preparation_are_identical(self):
        args = request()
        first = prepare_workspace(**args)
        args["blobs"].reverse()
        args["baseline_files"] = dict(reversed(list(args["baseline_files"].items())))
        args["policy"]["readable"] = set(args["policy"]["readable"])
        args["policy"] = dict(reversed(list(args["policy"].items())))
        again = prepare_workspace(**args, expected_workspace_id=first.workspace_id)
        self.assertEqual(first, again)
        self.assertIsNot(first, again)
        self.assertEqual(json.dumps(first.manifest()), json.dumps(again.manifest()))

    def test_replay_rejects_changed_inputs_or_scope(self):
        args = request()
        old_id = prepare_workspace(**args).workspace_id
        for changes in ({"task_id": "other"}, {"stage_id": "S2"}, {"attempt_id": "try2"},
                        {"workspace_bytes": 100}, {"editable": ["src/main.py"]},
                        {"policy": args["policy"] | {"mode": "Deep"}},
                        {"source_commit": "b" * 64, "expected_commit": "b" * 64},
                        request([("src/main.py", b"different", False)])):
            with self.subTest(changed=tuple(changes)), self.assertRaises(WorkspaceConflict):
                prepare_workspace(**(args | changes), expected_workspace_id=old_id)

    def test_empty_selection_fails_but_empty_regular_file_is_valid(self):
        with self.assertRaises(WorkspaceError):
            prepare_workspace(**request([]))
        empty = prepare_workspace(**request([("pkg/__init__.py", b"", False)]))
        self.assertEqual(empty.total_bytes, 0)
        self.assertEqual(empty.contents(), {"pkg/__init__.py": b""})

    def test_malformed_binding_and_budget(self):
        for key, bad in (("stage_id", ""), ("task_id", "/private/task"),
                         ("attempt_id", True), ("expected_workspace_id", "x" * 64),
                         ("source_commit", "HEAD"), ("source_commit", "0" * 40),
                         ("expected_commit", "A" * 40), ("expected_commit", "a" * 39),
                         ("workspace_bytes", 0), ("workspace_bytes", None),
                         ("workspace_bytes", True), ("workspace_bytes", 1.0)):
            with self.subTest(key=key, bad=bad), self.assertRaises(WorkspaceError):
                prepare_workspace(**(request() | {key: bad}))

    def test_commit_and_baseline_drift(self):
        for change in ({"source_commit": "b" * 40}, {"baseline_files": {}},
                       {"blobs": [("src/main.py", b"one", True)]},
                       {"blobs": [("src/main.py", b"two", False)]}):
            args = request([("src/main.py", b"one", False)]) | change
            with self.subTest(change=change), self.assertRaises(WorkspaceConflict) as error:
                prepare_workspace(**args)
            self.assertIsInstance(error.exception, ConflictError)

    def test_malformed_baseline_is_not_equivalent_to_a_pin(self):
        for override in ({"sha256": "g" * 64}, {"executable": 1}, {"symlink": True}):
            args = request()
            args["baseline_files"]["src/main.py"].update(override)
            with self.subTest(change=override), self.assertRaises(WorkspaceError):
                prepare_workspace(**args)

    def test_only_plain_regular_blobs_without_link_or_mode_metadata(self):
        for bad in (None, {}, "text", [("a", b"")], [("a", bytearray(), False)],
                    [("a", b"", 0)], [("a", b"target", "120000")],
                    [("a", b"", False, "symlink")], [("a", b"", False)] * 2):
            with self.subTest(blobs=bad), self.assertRaises(WorkspaceError):
                prepare_workspace(**(request() | {"blobs": bad}))

    def test_budget_counts_exact_bytes_and_never_partially_prepares(self):
        args = request([("a", "я".encode(), False), ("b", b"\n", False)])
        args["workspace_bytes"] = 3
        self.assertEqual(prepare_workspace(**args).total_bytes, 3)
        args["workspace_bytes"] = 2
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args)
        self.assertEqual(len(args["blobs"]), 2)
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**request([(str(i), b"", False) for i in range(257)]))

    def test_preflight_refusal_never_echoes_content_or_paths(self):
        for data in (b"a\x00b", b"\xff", b"-----BEGIN " + b"PRIVATE KEY-----"):
            args = request([("private/name.py", data, False)])
            with self.subTest(size=len(data)), self.assertRaises(WorkspaceDenied) as err:
                prepare_workspace(**args)
            self.assertNotIn("private", str(err.exception))
            self.assertNotIn("KEY", str(err.exception))
            self.assertIsInstance(err.exception, PolicyError)

    def test_unsafe_paths_refused_even_when_granted(self):
        for name in ("", "/root/private/file.py", "a/../b", "a/./b", "a//b", "a/",
                     "a\\b", "C:/file", "a:stream", "a\x00b", "a\nb", "a/\ud800",
                     " x", "x/ ", "x.", "NUL.txt", "src/*.py", "src/．git/config",
                     ".git/config", ".env.prod", "secrets/a", "a/key.PEM",
                     "credentials.json", "id_ed25519.old", "secrets.yaml",
                     "root/docker.sock", "output/result.txt", "TASK.md"):
            with self.subTest(name=name), self.assertRaises(WorkspaceDenied) as err:
                prepare_workspace(**request([(name, b"data", False)]))
            self.assertNotIn("/root/private", str(err.exception))

    def test_path_aliases_and_file_directory_conflicts(self):
        for first, second in (("foo", "Foo"), ("src", "src/main.py"), ("DOC", "doc/a")):
            args = request([(first, b"one", False), (second, b"two", False)])
            with self.subTest(pair=(first, second)), self.assertRaises(WorkspaceDenied):
                prepare_workspace(**args)
        args = request([("tests", b"text", False)])
        args["policy"]["protected"] = []
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args, creatable=["tests/new.py"])

    def test_reads_edits_and_creates_are_independent_exact_grants(self):
        for op, kwargs in (("readable", {}), ("editable", {"editable": ["src/main.py"]}),
                           ("creatable", {"creatable": ["tests/new.py"]})):
            args = request()
            args["policy"][op] = ["src", "tests"]
            with self.subTest(op=op), self.assertRaises(WorkspaceDenied):
                prepare_workspace(**args, **kwargs)
        work = prepare_workspace(**request())
        self.assertEqual((work.editable, work.creatable), ((), ()))

    def test_protected_checks_stay_outside_even_when_explicitly_granted(self):
        for path in ("tests/locked.py", "TESTS/Locked.py", "tests/locked.py/x", "tests"):
            with self.subTest(path=path), self.assertRaises(WorkspaceDenied):
                prepare_workspace(**request([(path, b"check", False)]))
        args = request()
        args["policy"]["protected"] = ["TESTS/new.py"]
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args, creatable=["tests/new.py"])

    def test_research_requires_proof_and_rejects_writes(self):
        args = request()
        args["policy"]["mode"] = "Research"
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args)
        args["policy"]["readonly_verified"] = True
        self.assertEqual(prepare_workspace(**args).editable, ())
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args, editable=["src/main.py"])
        with self.assertRaises(WorkspaceDenied):
            prepare_workspace(**args, creatable=["tests/new.py"])

    def test_bad_scope_or_policy_does_not_grant_permissions(self):
        for change in ({"editable": ["missing.py"]}, {"creatable": ["src/main.py"]},
                       {"creatable": [".git/config"]}, {"editable": "src/main.py"},
                       {"editable": ["src/main.py"] * 2}, {"policy": None},
                       {"policy": {}}, {"policy": request()["policy"] | {"extra": True}}):
            with self.subTest(fields=tuple(change)), self.assertRaises(WorkspaceError):
                prepare_workspace(**(request() | change))


if __name__ == "__main__":
    unittest.main()
