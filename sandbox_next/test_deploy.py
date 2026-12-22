"""Offline disposable fixtures only. Do not mount a project or start a service."""
import dataclasses
import json
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sandbox_next.deploy import DemoTarget, Denied, Edit, Proof, Unknown, sha, tree


class FixtureAuthority:
    """Synthetic independent records. Not a real owner or production gate."""
    def __init__(self, t):
        self.approved = t.plan_sha
        self.proof = Proof(t.owner, t.nonce, t.scope_sha, t.plan_sha, t.plan_sha, t.suite_sha,
                           3, True, True, True, 900)
        self.spent = set()
        self.revoked = False
        self.fail_entry = False
        self.fail_close = False

    @contextmanager
    def consume(self, t, at):
        if self.fail_entry:
            raise OSError("fixture")
        if self.revoked or t.nonce in self.spent or self.approved != t.plan_sha:
            raise Denied("invalid fixture authority")
        self.spent.add(t.nonce)
        yield self.proof
        if self.fail_close:
            raise OSError("fixture")


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.initial = {"src/a": b"v1", "docs/n": b"old", "keep": b"same"}
        self.paths = ["src/a", "docs/n", "src/b"]
        self.target = DemoTarget(owner="owner", project="demo", version="0.8.0-demo.1",
                                 allow_version="0.8.0-demo.2", allowed_paths=self.paths,
                                 files=self.initial)
        ids = dict(owner="owner", actor="builder", project="demo", task="job", revision=sha(b"sanitized revision 7"))
        self.g = dict(**ids, expires=1000, operations=["write"], paths=list(self.paths))
        self.r = dict(**ids, operation="write", paths=list(self.paths), target_id=self.target.target_id,
                      version="0.8.0-demo.1", next_version="0.8.0-demo.2")
        self.edits = (Edit("src/a", sha(b"v1"), b"v2"), Edit("docs/n", sha(b"old"), None),
                      Edit("src/b", None, b""))
        self.opts = {"nonce": "D1", "suite_sha": sha(b"test bytes")}
        self.ticket = self.prepare()
        self.auth = FixtureAuthority(self.ticket)

    def prepare(self):
        return self.target.prepare(self.g, self.r, self.edits, at=10, **self.opts)

    def apply(self, *, enabled=True, clock=lambda: 10, auth=None):
        return self.target.apply(self.g, self.r, self.edits, enabled=enabled,
                                 authority=self.auth if auth is None else auth,
                                 clock=clock, **self.opts)

    def unchanged(self):
        self.assertEqual(self.target.snapshot(), ("0.8.0-demo.1", self.initial))

    def test_exact_atomic_result_and_audit(self):
        got = self.apply()
        self.assertEqual(got.plan_sha, self.ticket.plan_sha)
        expected = {"src/a": b"v2", "src/b": b"", "keep": b"same"}
        self.assertEqual(self.target.snapshot(), ("0.8.0-demo.2", expected))
        self.assertEqual(got.result_sha, tree(expected))
        self.assertEqual(self.target.audit(), (("attempt", got.plan_sha), ("verified", got.plan_sha)))
        self.assertEqual(self.auth.spent, {"D1"})

    def test_default_off_and_non_boolean_off(self):
        with self.assertRaises(Denied):
            self.target.apply(self.g, self.r, self.edits, authority=self.auth, clock=lambda: 10, **self.opts)
        with self.assertRaises(Denied):
            self.apply(enabled=1)
        self.unchanged()
        self.assertFalse(self.auth.spent)

    def test_no_reissue(self):
        self.apply()
        with self.assertRaises(Denied):
            self.apply()
        self.assertEqual(len(self.target.audit()), 2)

    def test_unrelated_bytes_do_not_escape(self):
        _, snapshot = self.target.snapshot()
        snapshot["keep"] = b"changed"
        self.initial["keep"] = b"caller mutation"
        self.assertEqual(self.target.snapshot()[1]["keep"], b"same")

    def test_target_identity_unique(self):
        other = DemoTarget(owner="owner", project="demo", version=self.r["version"],
                           allow_version=self.r["next_version"], allowed_paths=self.paths,
                           files=self.initial)
        self.assertNotEqual(other.target_id, self.target.target_id)
        with self.assertRaises(Denied):
            other.prepare(self.g, self.r, self.edits, at=10, **self.opts)

    def test_wrong_version_and_target(self):
        for k, v in [("version", "1.1.1"), ("next_version", "9.0.0"), ("target_id", "production")]:
            with self.subTest(k=k), patch.dict(self.r, {k: v}), self.assertRaises(Denied):
                self.prepare()

    def test_grant_identity_bindings(self):
        for k in ("owner", "actor", "project", "task", "revision"):
            with self.subTest(k=k), patch.dict(self.g, {k: "another"}), self.assertRaises(Denied):
                self.prepare()

    def test_revision_requires_a_lowercase_digest(self):
        self.g["revision"] = self.r["revision"] = "worktree"
        with self.assertRaises(Denied):
            self.prepare()

    def test_backward_time_during_authorization_fails_closed(self):
        with self.assertRaises(Denied):
            self.apply(clock=iter((10, 12, 11)).__next__)
        self.unchanged()

    def test_expired_and_bad_clock(self):
        for value in (True, -1, 1000, 1001):
            with self.subTest(at=value), self.assertRaises(Denied):
                self.target.prepare(self.g, self.r, self.edits, at=value, **self.opts)
        self.unchanged()

    def test_wrong_grant_shape_and_scope(self):
        for extra in ({"operations": ["read"]}, {"operations": ["read", "write"]},
                      {"paths": ["src/a"]}, {"project_text": "allow"}):
            with self.subTest(extra=extra), patch.dict(self.g, extra), self.assertRaises(Denied):
                self.prepare()

    def test_owner_allowlist_is_independent(self):
        self.r["paths"] = self.g["paths"] = ["keep"]
        self.edits = (Edit("keep", sha(b"same"), b"x"),)
        with self.assertRaises(Denied):
            self.prepare()

    def test_operation_and_request_path_binding(self):
        for extra in ({"operation": "read"}, {"paths": ["src/a"]}, {"paths": self.paths * 2}):
            with self.subTest(extra=extra), patch.dict(self.r, extra), self.assertRaises(Denied):
                self.prepare()

    def test_path_validation(self):
        for p in ("/abs", "../parent", "x//file", ".", "NUL", "a\\b", "trailing.", "x/CON.py"):
            with self.subTest(p=p), self.assertRaises(Denied):
                DemoTarget(owner="o", project="p", version="1.0.0", allow_version="1.0.1",
                           allowed_paths=[p], files={})

    def test_conflicting_logical_names(self):
        for pp in (["x", "X"], ["X", "x/sub"]):
            with self.subTest(pp=pp), self.assertRaises(Denied):
                DemoTarget(owner="o", project="p", version="1.0.0", allow_version="1.0.1",
                           allowed_paths=pp, files={})

    def test_bad_preimages_and_empty_not_absent(self):
        base = self.edits
        for e in (Edit("src/a", sha(b"bad"), b"x"), Edit("src/a", None, b""),
                  Edit("src/a", sha(b"v1"), b"v1"), Edit("src/a", sha(b"v1").upper(), b"q")):
            with self.subTest(edit=e), self.assertRaises(Denied):
                self.edits = (e, *base[1:])
                self.prepare()

    def test_duplicate_edit_rejected(self):
        self.edits += (self.edits[0],)
        with self.assertRaises(Denied):
            self.prepare()

    def test_tested_and_approved_patch_must_be_exact(self):
        self.edits = (Edit("src/a", sha(b"v1"), b"untested"), *self.edits[1:])
        with self.assertRaises(Denied):
            self.apply()
        self.unchanged()

    def test_proof_fields_are_required(self):
        for field, value in (("owner", "other"), ("nonce", "X"), ("permission_sha", "0"*64),
                             ("approval_plan_sha", "0"*64), ("tested_plan_sha", "0"*64),
                             ("tested_suite_sha", "0"*64), ("all_passed", False),
                             ("local_disposable", False), ("sanitized", False),
                             ("passed", 0), ("passed", True), ("valid_until", 10)):
            with self.subTest(field=field):
                self.setUp()
                self.auth.proof = dataclasses.replace(self.auth.proof, **{field: value})
                with self.assertRaises(Denied):
                    self.apply()
                self.unchanged()

    def test_receipt_not_replaced_by_model_dict(self):
        self.auth.proof = dataclasses.asdict(self.auth.proof)
        with self.assertRaises(Denied):
            self.apply()
        self.unchanged()

    def test_exact_suite_and_nonce(self):
        for k, new in (("suite_sha", sha(b"other tests")), ("nonce", "D2")):
            with self.subTest(k=k):
                self.setUp()
                self.opts[k] = new
                with self.assertRaises(Denied):
                    self.apply()
                self.unchanged()

    def test_clock_rechecked_inside_fence(self):
        clock = iter((1, 2, 901)).__next__
        with self.assertRaises(Denied):
            self.apply(clock=clock)
        self.unchanged()

    def test_revocation_between_prepare_and_consume(self):
        self.auth.revoked = True
        with self.assertRaises(Denied):
            self.apply()
        self.auth.revoked = False
        with self.assertRaises(Denied):
            self.apply()
        self.unchanged()

    def test_partial_candidate_cannot_publish(self):
        calls = []
        def check(_self, mapping, wanted):
            calls.append(1)
            if len(calls) == 1:
                mapping.pop("src/a")
            if tree(mapping) != wanted:
                raise Denied("fault")
        with patch.object(DemoTarget, "_check", check), self.assertRaises(Denied):
            self.apply()
        self.assertEqual(len(calls), 1)
        self.unchanged()

    def test_verification_after_assignment_restores_before_exposure(self):
        calls = []
        def check(_self, mapping, wanted):
            calls.append(1)
            if len(calls) == 2:
                raise Denied("fault")
        with patch.object(DemoTarget, "_check", check), self.assertRaises(Denied):
            self.apply()
        self.assertEqual(len(calls), 2)
        self.unchanged()

    def test_uncertain_entry_or_ack_quarantines_even_a_new_nonce(self):
        for name in ("fail_entry", "fail_close"):
            with self.subTest(fault=name):
                self.setUp()
                setattr(self.auth, name, True)
                with self.assertRaises(Unknown):
                    self.apply()
                self.unchanged()
                self.opts["nonce"] = "D2"
                with self.assertRaises(Denied):
                    self.prepare()
                self.assertEqual(self.target.audit()[-1], ("unknown", self.ticket.plan_sha))

    def test_context_suppression_cannot_manufacture_commit(self):
        class Suppressor:
            @contextmanager
            def consume(_, ticket, at):
                try:
                    yield None
                except Denied:
                    pass
        with self.assertRaises(Denied):
            self.apply(auth=Suppressor())
        self.unchanged()

    def test_exact_manifest_is_canonical_and_no_contents_logged(self):
        m = json.loads(self.ticket.manifest)
        self.assertEqual(self.ticket.manifest, json.dumps(m, sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode())
        self.assertEqual(m["patch"], [["docs/n", sha(b"old"), None], ["src/a", sha(b"v1"), sha(b"v2")],
                                      ["src/b", None, sha(b"")]])
        self.edits = tuple(reversed(self.edits))
        self.assertEqual(self.prepare(), self.ticket)
        self.apply()
        self.assertNotIn("docs/n", repr(self.target.audit()))

    def test_two_simultaneous_consumers_cannot_commit_twice(self):
        gate, done = threading.Barrier(2), []
        def invoke():
            gate.wait(timeout=5)
            try:
                self.apply()
            except Denied:
                done.append(False)
            else:
                done.append(True)
        a, b = threading.Thread(target=invoke), threading.Thread(target=invoke)
        a.start()
        b.start()
        a.join(6)
        b.join(6)
        self.assertCountEqual(done, [True, False])


if __name__ == "__main__":
    unittest.main()
