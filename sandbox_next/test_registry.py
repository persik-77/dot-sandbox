"""Offline owner-registry acceptance tests. Only operate on private temp fixtures."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from sandbox_next.registry import Denied, Registry, authorize


@unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "POSIX descriptor backend")
class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.state = self.top / "state"
        self.state.mkdir(mode=0o700)
        self.root = self.top / "source"
        self.root.mkdir()
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "core.py").write_bytes(b"x = 1\n")
        (self.root / "check.py").write_bytes(b"assert 1\n")
        self.paths = ["pkg/core.py", "check.py"]
        self.check_calls = []
        self.gate_result = True

        def check(g, r, now):
            self.check_calls.append((g, r, now))
            return self.gate_result

        self.adapters = dict(sanitizer=lambda path, data: b"PRIVATE_FIXTURE" not in data,
                             copy_gate=check)
        self.reg = Registry.initialize(self.state, "owner1", **self.adapters)
        self.public = self.reg.register("alpha", self.root, self.paths, kind="folder")
        self.rev = self.public["revision"]
        self.args = dict(actor="worker1", task="job1", project="alpha", revision=self.rev,
                         expires=120, operations=["write", "read"], paths=self.paths, now=100)

    def issue(self, **diff):
        return self.reg.issue(**(self.args | diff))

    def req(self, g, **diff):
        return ({k: g[k] for k in ("owner", "actor", "task", "project", "revision")} |
                {"operation": "read", "path": g["paths"][0]} | diff)

    def secondary_args(self):
        root = self.top / "other"
        root.mkdir()
        (root / "reference.py").write_bytes(b"reference = 7\n")
        pub = self.reg.register("other", root, ["reference.py"], kind="folder")
        return dict(actor="worker1", task="job1", project="other", revision=pub["revision"],
                    expires=115, paths=["reference.py"], now=103)

    def test_exact_manifest_and_detached_owner_view(self):
        expect = {p: hashlib.sha256((self.root / p).read_bytes()).hexdigest() for p in self.paths}
        canonical = json.dumps(expect, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        self.assertEqual(self.public, {"project": "alpha", "revision": hashlib.sha256(canonical).hexdigest()})
        view = self.reg.manifest("alpha")
        self.assertEqual(view, expect)
        view.clear()
        self.assertEqual(self.reg.manifest("alpha"), expect)

    def test_valid_json_roundtrip_and_module_gate(self):
        g = json.loads(json.dumps(self.issue()))
        self.assertEqual(set(g), {"owner", "actor", "project", "task", "revision", "expires",
                                  "operations", "paths"})
        self.assertEqual(self.reg.list_projects(), ("alpha",))
        self.assertNotIn(str(self.root), json.dumps(g))
        r = self.req(g, operation="write")
        self.assertFalse(authorize(g, r, 100))
        self.assertTrue(authorize(g, self.reg.bind_request(r), 100))
        self.assertEqual(self.check_calls, [(g, r, 100)])

    def test_expiry_and_issued_boundaries(self):
        g = self.issue()
        r = self.req(g)
        for t in (99, 120, 121, True, 100.0, "100", 2**63):
            with self.subTest(t=t):
                self.assertFalse(self.reg.authorize(g, r, t))
        self.assertTrue(self.reg.authorize(g, r, 119))

    def test_reject_unmatched_request_before_copy_gate(self):
        g = self.issue(paths=["check.py"], operations=["read"])
        for diff in ({"actor": "worker2"}, {"owner": "nobody"}, {"project": "beta"},
                     {"task": "job2"}, {"revision": "0"*64}, {"path": "pkg/core.py"},
                     {"operation": "write"}, {"path": "../check.py"}, {"extra": True}):
            with self.subTest(diff=diff):
                self.assertFalse(self.reg.authorize(g, self.req(g, **diff), 100))
        self.assertEqual(self.check_calls, [])

    def test_edited_or_unissued_grant_is_not_authority(self):
        g = self.issue(paths=["check.py"], operations=["read"])
        for diff in ({"expires": 999}, {"task": "never"}, {"operations": ["read", "write"]},
                     {"paths": ["check.py", "pkg/core.py"]}, {"approved": True},
                     {"paths": ("check.py",)}, {"actor": "worker2"}, {"owner": "other"}):
            with self.subTest(diff=diff):
                forged = g | diff
                self.assertFalse(self.reg.authorize(forged, self.req(forged), 110))

    def test_missing_fields_never_default(self):
        g = self.issue()
        r = self.req(g)
        for k in g:
            self.assertFalse(self.reg.authorize({f: v for f, v in g.items() if f != k}, r, 100))
        for k in r:
            self.assertFalse(self.reg.authorize(g, {f: v for f, v in r.items() if f != k}, 100))
        self.assertFalse(self.reg.authorize(g, None, 100))

    def test_all_selected_bytes_checked_not_only_requested_file(self):
        g = self.issue(paths=["check.py"])
        r = self.req(g)
        (self.root / "pkg" / "core.py").write_bytes(b"x = 2\n")
        self.assertFalse(self.reg.authorize(g, r, 101))
        with self.assertRaises(Denied):
            self.reg.manifest("alpha")

    def test_same_bytes_in_replaced_project_directory_denied(self):
        g = self.issue()
        self.root.rename(self.top / "old")
        self.root.mkdir()
        (self.root / "pkg").mkdir()
        for p in self.paths:
            (self.root / p).write_bytes((self.top / "old" / p).read_bytes())
        self.assertFalse(self.reg.authorize(g, self.req(g), 101))

    def test_state_owner_and_database_required_on_restart(self):
        g = self.issue()
        r = self.req(g)
        reopened = Registry(self.state, "owner1", **self.adapters)
        self.assertTrue(reopened.authorize(g, r, 100))
        self.assertFalse(Registry(self.state, "owner2", **self.adapters).authorize(g, r, 100))
        db_file = self.state / "registry.sqlite"
        db_file.rename(self.state / "detached")
        self.assertFalse(reopened.authorize(g, r, 100))
        self.assertFalse(db_file.exists())

    def test_revocation_survives_restart_and_task_is_never_reused(self):
        g = self.issue()
        self.reg.revoke(g["task"])
        again = Registry(self.state, "owner1", **self.adapters)
        self.assertFalse(again.authorize(g, self.req(g), 110))
        with self.assertRaises(Denied):
            again.issue(**self.args)
        with self.assertRaises(FileExistsError):
            Registry.initialize(self.state, "owner1", **self.adapters)

    def test_one_primary_even_after_expiry(self):
        self.issue()
        for diff in ({}, {"actor": "worker2"}, {"expires": 150, "now": 120}):
            with self.subTest(diff=diff), self.assertRaises(Denied):
                self.issue(**diff)

    def test_secondary_separate_read_only_and_tied_to_primary(self):
        primary = self.issue()
        args = self.secondary_args()
        sec = self.reg.issue_secondary(**args)
        self.assertEqual(sec["operations"], ["read"])
        self.assertTrue(self.reg.authorize(sec, self.req(sec), 103))
        self.assertFalse(self.reg.authorize(sec, self.req(sec, operation="write"), 103))
        self.assertFalse(self.reg.authorize(primary, self.req(sec), 103))
        self.reg.revoke("job1")
        self.assertFalse(self.reg.authorize(sec, self.req(sec), 103))

    def test_secondary_cannot_outlive_enlarge_or_replace(self):
        args = self.secondary_args()
        with self.assertRaises(Denied):
            self.reg.issue_secondary(**args)
        self.issue()
        for diff in ({"task": "unknown"}, {"expires": 130}, {"actor": "worker2"},
                     {"project":"alpha", "revision":self.rev, "paths":["check.py"]}):
            with self.subTest(diff=diff), self.assertRaises(Denied):
                self.reg.issue_secondary(**(args | diff))
        self.reg.issue_secondary(**args)
        with self.assertRaises(Denied):
            self.reg.issue_secondary(**args)

    def test_secondary_retirement_leaves_primary_active(self):
        g = self.issue()
        args = self.secondary_args()
        sec = self.reg.issue_secondary(**args)
        self.reg.revoke_secondary("job1")
        self.assertTrue(self.reg.authorize(g, self.req(g), 110))
        self.assertFalse(self.reg.authorize(sec, self.req(sec), 110))
        with self.assertRaises(Denied):
            self.reg.issue_secondary(**args)

    def test_primary_drift_also_invalidates_secondary(self):
        self.issue()
        sec = self.reg.issue_secondary(**self.secondary_args())
        (self.root / "check.py").write_bytes(b"assert 2\n")
        self.assertFalse(self.reg.authorize(sec, self.req(sec), 105))

    def test_explicit_canonical_paths_no_wildcards_duplicates_or_hidden(self):
        for p in ("", "pkg/", "/etc", "./check.py", "../pkg", "pkg//core.py",
                  "pkg\\core.py", "*.py", "a\x00b", ".git/config", "C:/file",
                  "NUL.txt", "a.", "q\nz"):
            with self.subTest(path=p), self.assertRaises(Denied):
                self.issue(paths=[p])
        for options in ({"paths":[]}, {"paths":["check.py","check.py"]},
                        {"operations":["exec"]}, {"operations":["read","read"]},
                        {"revision":"0"*64}, {"project":"unknown"}, {"expires":100},
                        {"paths":["unselected.py"]}):
            with self.subTest(options=options), self.assertRaises(Denied):
                self.issue(**options)

    def test_no_alias_reregistration_or_overlapping_project(self):
        for alias, root in (("alpha", self.root), ("other", self.root), ("nested", self.root/"pkg"),
                            ("state", self.state), ("ancestor", self.top)):
            with self.subTest(alias=alias), self.assertRaises(Denied):
                self.reg.register(alias, root, ["core.py"], kind="folder")

    def test_links_rejected_at_source_root_parent_and_leaf(self):
        alias = self.top / "linked"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(Denied):
            self.reg.register("other", alias, self.paths, kind="folder")
        g = self.issue()
        pkg = self.root / "pkg"
        pkg.rename(self.root / "real")
        pkg.symlink_to(self.root / "real", target_is_directory=True)
        self.assertFalse(self.reg.authorize(g, self.req(g), 103))
        pkg.unlink()
        (self.root / "real").rename(pkg)
        leaf = pkg / "core.py"
        leaf.rename(self.root / "copy.py")
        leaf.symlink_to(self.root / "copy.py")
        self.assertFalse(self.reg.authorize(g, self.req(g), 103))

    def test_nonregular_and_hardlinked_members_rejected(self):
        g = self.issue()
        leaf = self.root / "check.py"
        os.link(leaf, self.root / "other.py")
        self.assertFalse(self.reg.authorize(g, self.req(g), 105))
        leaf.unlink()
        os.mkfifo(leaf)
        self.assertFalse(self.reg.authorize(g, self.req(g), 105))

    def test_oversized_member_is_rejected_before_gate(self):
        g = self.issue()
        with (self.root / "check.py").open("wb") as stream:
            stream.truncate(16 * 1024**2 + 1)
        self.assertFalse(self.reg.authorize(g, self.req(g), 103))
        self.assertEqual(self.check_calls, [])

    def test_only_selected_worktree_files_no_git_metadata_export(self):
        worktree = self.top / "checkout"
        worktree.mkdir()
        (worktree / ".git").mkdir()
        (worktree / "mod.py").write_bytes(b"module = 1\n")
        (worktree / ".git" / "private").write_bytes(b"PRIVATE_FIXTURE")
        reg = self.reg.register("checkout", worktree, ["mod.py"], kind="git")
        g = self.issue(project="checkout", revision=reg["revision"], paths=["mod.py"])
        self.assertTrue(self.reg.authorize(g, self.req(g), 100))
        self.assertEqual(list(self.reg.manifest("checkout")), ["mod.py"])
        (worktree / ".git").rename(worktree / "old")
        (worktree / ".git").symlink_to(worktree / "old", target_is_directory=True)
        self.assertFalse(self.reg.authorize(g, self.req(g), 100))

    def test_sanitization_refusal_and_unattested_copy_block(self):
        for v in (False, None, 1, "verified"):
            with self.subTest(gate=v):
                g = self.issue(task="task"+str(len(str(v)))+type(v).__name__)
                self.gate_result = v
                self.assertFalse(self.reg.authorize(g, self.req(g), 105))
        unsafe = self.top / "unsafe"
        unsafe.mkdir()
        (unsafe / "bad.py").write_bytes(b"PRIVATE_FIXTURE")
        with self.assertRaises(Denied):
            self.reg.register("unsafe", unsafe, ["bad.py"], kind="folder")

    def test_missing_controls_and_adapter_failure_deny(self):
        with self.assertRaises(Denied):
            Registry(self.state, "owner1", sanitizer=None, copy_gate=None)
        g = self.issue()
        def unavailable(*args):
            raise OSError("fixture adapter unavailable")
        for diff in ({"sanitizer":unavailable}, {"copy_gate":unavailable}):
            other = Registry(self.state, "owner1", **(self.adapters | diff))
            self.assertFalse(other.authorize(g, self.req(g), 105))

    def test_unsafe_owner_state_mode_denies_existing_grant(self):
        g = self.issue()
        self.state.chmod(0o755)
        self.assertFalse(self.reg.authorize(g, self.req(g), 100))


if __name__ == "__main__":
    unittest.main()
