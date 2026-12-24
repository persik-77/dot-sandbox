"""Offline checks for the A027 path boundary; no workspace fixtures are written."""

import os
from pathlib import Path
import stat
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import patch

from autopilot.contracts import PolicyError
from autopilot.target_paths import (
    InvalidPathError, PathDeniedError, PathError, UnsafePathError,
    validate_path, validate_paths,
)


ROOT = Path(__file__).resolve().parents[1]
MODULE = "autopilot/target_paths.py"
TEST = "tests/test_target_paths.py"
NEW = "tests/target_paths not created — файл.txt"


def policy(*targets, **overrides):
    return {
        "mode": "Standard",
        "readable": targets,
        "editable": targets,
        "creatable": targets,
        "protected": [],
    } | overrides


class PathValidationTests(unittest.TestCase):
    def test_exact_files_and_deterministic_repeats(self):
        rules = policy(TEST, MODULE)
        grants = MappingProxyType(rules)
        for paths in ([TEST, MODULE], (MODULE, TEST), {MODULE, TEST},
                      frozenset([TEST, MODULE])):
            with self.subTest(paths=paths):
                self.assertEqual(validate_paths(ROOT, "read", paths, grants), (MODULE, TEST))
        self.assertEqual(validate_path(str(ROOT), "edit", MODULE, rules), MODULE)
        self.assertEqual(rules, policy(TEST, MODULE))
        self.assertTrue(issubclass(PathError, PolicyError))

    def test_create_requires_only_leaf_missing_and_never_touches_it(self):
        for _ in range(2):
            self.assertEqual(validate_path(ROOT, "create", NEW, policy(NEW)), NEW)
            self.assertFalse((ROOT / NEW).exists())
        for op, path in (("read", NEW), ("edit", NEW), ("create", MODULE),
                         ("create", NEW + "/child"), ("create", MODULE + "/child"),
                         ("read", "tests"), ("edit", "autopilot")):
            with self.subTest(op=op, path=path), self.assertRaises(UnsafePathError):
                validate_path(ROOT, op, path, policy(path))

    def test_invalid_operation_collection_and_duplicates(self):
        for op in ("", "write", "delete", [], True, None):
            with self.subTest(op=op), self.assertRaises(InvalidPathError):
                validate_path(ROOT, op, MODULE, policy(MODULE))
        for paths in (None, False, [], (), set(), MODULE, b"file", {MODULE: None},
                      iter([MODULE]), [MODULE, MODULE], [""], [1], [False], [None],
                      [Path(MODULE)], [type("Text", (str,), {})(MODULE)]):
            with self.subTest(paths=paths), self.assertRaises(InvalidPathError):
                validate_paths(ROOT, "read", paths, policy(MODULE))

    def test_no_root_fallback_or_path_in_error(self):
        for root in ("", "/", "//", ".", "not-absolute", "./tmp", "/tmp/..",
                     "//tmp/home", "/tmp//home", "/tmp/.", "/tmp/\0data", "/tmp/",
                     False, b"/workspace", [], object(), ROOT / MODULE, ROOT / NEW):
            with self.subTest(root=root), self.assertRaises(PathError) as exc:
                validate_path(root, "read", MODULE, policy(MODULE))
            self.assertNotIn(str(ROOT), str(exc.exception))
            self.assertNotIn(MODULE, str(exc.exception))

    def test_malformed_spelling_even_when_granted(self):
        for path in (".", "..", "/", "/absolute", "//server/file", "drive/D:x",
                     "C:/file", "./a", "a//b", "a/../b", "a/./b", "a/", "a\\b",
                     "a/\nb", "a/\0b", "a/\ud800", " a", "a/ b", "a /b", "a "):
            with self.subTest(path=path), self.assertRaises(PathDeniedError):
                validate_path(ROOT, "create", path, policy(path))

    def test_scope_and_protection_are_checked_before_any_filesystem_access(self):
        with patch("os.open", side_effect=AssertionError("unexpected file access")):
            for rules in (None, {}, policy(), policy("autopilot", "tests/*"),
                          policy(MODULE, editable=[]),
                          policy(MODULE, protected=[MODULE]),
                          policy(MODULE, mode="Research", readonly_verified=True)):
                with self.subTest(rules=rules), self.assertRaises(PathDeniedError):
                    validate_path(ROOT, "edit", MODULE, rules)
            with self.assertRaises(PathDeniedError):
                validate_paths(ROOT, "read", [MODULE, TEST], policy(MODULE))

    def test_batch_uses_one_policy_snapshot_without_mixing_grants(self):
        class Rules(dict):
            reads = 0

            def items(self):
                self.reads += 1
                return super().items()

        rules = Rules(policy(TEST, MODULE, protected=[TEST], editable=[MODULE, TEST]))
        self.assertEqual(validate_paths(ROOT, "read", [TEST, MODULE], rules), (MODULE, TEST))
        self.assertEqual(rules.reads, 1)
        with self.assertRaises(PathDeniedError):
            validate_paths(ROOT, "edit", [MODULE, TEST], rules)
        self.assertEqual(rules.reads, 2)
        self.assertEqual(rules["protected"], [TEST])
        self.assertEqual(rules["editable"], [MODULE, TEST])
        self.assertEqual(validate_path(ROOT, "edit", MODULE, rules), MODULE)

    def test_protected_read_and_research_require_explicit_permission(self):
        rules = policy(MODULE, protected=[MODULE], mode="Research")
        with self.assertRaises(PathDeniedError):
            validate_path(ROOT, "read", MODULE, rules)
        rules["readonly_verified"] = True
        self.assertEqual(validate_path(ROOT, "read", MODULE, rules), MODULE)
        with self.assertRaises(PathDeniedError):
            validate_path(ROOT, "create", NEW, policy(NEW, protected=[NEW]))

    def test_workspace_and_export_exclusions(self):
        for path in (".GIT/config", "lib/.env.local", "src/Secrets/value",
                     "config/.ssh/state", "src/backup.PEM", "db.sqlite/test",
                     "src/__pycache__/x"):
            for op in ("read", "create"):
                with self.subTest(path=path, op=op), self.assertRaises(PathDeniedError):
                    validate_path(ROOT, op, path, policy(path))
        for path in ("src/.ci/x", ".project", "OUTPUT/data", "Task.MD"):
            with self.subTest(path=path), self.assertRaises(PathDeniedError):
                validate_path(ROOT, "create", path, policy(path))

    def test_mapping_failure_is_sanitized(self):
        class BrokenRules(dict):
            def items(self):
                raise RuntimeError("private diagnostic")

        with self.assertRaises(PathDeniedError) as exc:
            validate_path(ROOT, "read", MODULE, BrokenRules(policy(MODULE)))
        self.assertNotIn("private diagnostic", str(exc.exception))

    def test_no_follow_directory_walk_and_no_leaf_open(self):
        real_open = os.open
        with patch("os.open", wraps=real_open) as opened:
            validate_path(ROOT, "read", MODULE, policy(MODULE))
        self.assertEqual([call.args[0] for call in opened.call_args_list],
                         [*ROOT.parts, "autopilot"])
        for index, call in enumerate(opened.call_args_list):
            flags = call.args[1]
            self.assertTrue(flags & os.O_DIRECTORY)
            self.assertTrue(flags & os.O_NOFOLLOW)
            if index:
                self.assertIsInstance(call.kwargs["dir_fd"], int)

    def test_link_or_unavailable_parent_is_not_a_missing_leaf(self):
        real_open = os.open

        def guarded_open(name, flags, **kwargs):
            if name == "blocked-parent":
                self.assertTrue(flags & os.O_DIRECTORY)
                self.assertTrue(flags & os.O_NOFOLLOW)
                raise NotADirectoryError("private diagnostic")
            return real_open(name, flags, **kwargs)

        with patch("os.open", side_effect=guarded_open):
            for root, path in ((ROOT / "blocked-parent", NEW),
                               (ROOT / "blocked-parent" / "workspace", NEW),
                               (ROOT, "blocked-parent/new")):
                with self.subTest(root=root), self.assertRaises(UnsafePathError) as exc:
                    validate_path(root, "create", path, policy(path))
                self.assertNotIn("private diagnostic", str(exc.exception))

    def test_symlink_special_hardlink_and_other_device_never_pass(self):
        # Model lstat results, including the identical mode of dangling links.
        dev = ROOT.stat().st_dev
        for mode, links, device in (
            (stat.S_IFLNK, 1, dev), (stat.S_IFIFO, 1, dev), (stat.S_IFSOCK, 1, dev),
            (stat.S_IFBLK, 1, dev), (stat.S_IFREG, 2, dev), (stat.S_IFREG, 1, dev + 1),
        ):
            entry = SimpleNamespace(st_mode=mode, st_nlink=links, st_dev=device)
            for op in ("read", "edit", "create"):
                with self.subTest(mode=mode, links=links, device=device, op=op):
                    with patch("os.stat", return_value=entry) as check:
                        with self.assertRaises(UnsafePathError):
                            validate_path(ROOT, op, MODULE, policy(MODULE))
                    self.assertEqual(check.call_args.args, ("target_paths.py",))
                    self.assertIs(check.call_args.kwargs["follow_symlinks"], False)
                    self.assertIsInstance(check.call_args.kwargs["dir_fd"], int)

    def test_mounted_subdirectory_is_rejected_before_leaf_check(self):
        devices = [SimpleNamespace(st_dev=n) for n in (1, 2)]
        with patch("os.fstat", side_effect=devices), patch("os.stat") as leaf:
            with self.assertRaises(UnsafePathError):
                validate_path(ROOT, "create", NEW, policy(NEW))
            leaf.assert_not_called()

    def test_stat_failures_deny_create_and_release_descriptors(self):
        for error in (PermissionError("private diagnostic"), NotImplementedError()):
            with self.subTest(error=error):
                with patch("os.stat", side_effect=error) as check:
                    with self.assertRaises(UnsafePathError) as exc:
                        validate_path(ROOT, "create", NEW, policy(NEW))
                self.assertNotIn("private diagnostic", str(exc.exception))
                with self.assertRaises(OSError):
                    os.fstat(check.call_args.kwargs["dir_fd"])


if __name__ == "__main__":
    unittest.main()
