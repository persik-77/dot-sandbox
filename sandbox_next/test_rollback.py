"""Offline deterministic tests; strings and bytes are synthetic fixtures only."""
import json
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from sandbox_next import rollback as rb


class Gate:
    def __init__(self):
        self.live = set()
        self.spent = set()
        self.revoked = False
        self.flush_error = False
        self.nonbool = False
        self.lock = threading.Lock()

    @contextmanager
    def lease(self, *, grant_json, intent_json, now):
        with self.lock:
            claim = (grant_json, intent_json)
            ok = not self.revoked and claim in self.live and claim not in self.spent
            if ok:
                self.spent.add(claim)
            yield (1 if self.nonbool else ok)
            if self.flush_error:
                raise RuntimeError("fixture-only failure")


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.original = {"app.py": b"A", "old.py": b"", "untouched.py": b"X"}
        self.g = {"owner": "owner1", "actor": "worker1", "project": "demo", "task": "t1",
                  "revision": rb.sha(b"revision"), "expires": 500, "operations": ["read", "write"],
                  "paths": ["app.py", "new.py", "old.py"]}
        self.p = rb.Plan((rb.Change("app.py", rb.sha(b"A"), b"B"),
                          rb.Change("new.py", None, b"N"),
                          rb.Change("old.py", rb.sha(b""), None)), rb.sha(b"test receipt"))
        self.clock = 100
        self.gate = Gate()
        self.f = self.fixture()

    def fixture(self):
        return rb.Fixture(owner="owner1", project="demo", files=self.original,
                          authority=self.gate, utc=lambda: self.clock, enabled=True)

    def permit(self, action, selected=None):
        body = self.f.intent(self.g, self.p, action, selected=selected)
        self.gate.live.add((rb.wire(self.g), body))
        return body

    def go(self, action, selected=None):
        self.permit(action, selected)
        return self.f.perform(self.g, self.p, action, selected=selected)

    def deployed(self):
        self.go("capture")
        self.go("apply")

    def test_selective_atomic_recovery(self):
        self.deployed()
        self.go("recover", ("app.py", "old.py"))
        first = self.f.status()
        self.assertEqual(first["phase"], "applied")
        self.assertEqual(first["files"], {p: rb.sha(b) for p, b in dict(self.original, **{"new.py": b"N"}).items()})
        self.go("recover", ("new.py",))
        self.assertEqual(self.f.status()["phase"], "recovered")
        self.assertEqual(self.f.status()["files"], {k: rb.sha(v) for k, v in self.original.items()})
        self.assertEqual(len(set(self.f.status()["audit"])), 4)

    def test_snapshot_precedes_effect(self):
        before = self.f.status()
        with self.assertRaises(rb.Rejected):
            self.go("apply")
        tag = self.go("capture")
        self.assertEqual(self.f.status()["files"], before["files"])
        self.assertEqual(self.f.status()["audit"], (tag,))

    def test_one_step_cannot_repeat(self):
        self.deployed()
        self.go("recover", ("new.py",))
        st = self.f.status()
        for action, paths in [("capture", None), ("apply", None), ("recover", ("new.py",))]:
            with self.assertRaises(rb.Rejected):
                self.f.perform(self.g, self.p, action, selected=paths)
        self.assertEqual(st, self.f.status())

    def test_missing_authority_or_enable(self):
        for enable, authority in [(False, self.gate), (1, self.gate), (True, None)]:
            with self.assertRaises(rb.Rejected):
                rb.Fixture(owner="owner1", project="demo", files=self.original, authority=authority,
                           utc=lambda: 1, enabled=enable)

    def test_exact_plan_approval(self):
        self.permit("capture")
        p = replace(self.p, tests_sha256=rb.sha(b"unattested tests"))
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g, p, "capture")
        changes = list(self.p.changes)
        changes[0] = replace(changes[0], after=b"not approved")
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g, replace(self.p, changes=tuple(changes)), "capture")
        self.assertEqual(self.f.status()["phase"], "new")

    def test_bound_requests(self):
        b = self.permit("capture")
        doc = json.loads(b)
        for k,r in zip(self.g["paths"],doc["requests"],strict=True):
            self.assertEqual(r, {**{x:self.g[x] for x in ("owner","actor","project","task","revision")},
                                 "operation":"read", "path":k})
        self.assertEqual(b,rb.wire(doc))
        self.assertEqual(rb.fingerprint(self.p), doc["plan_sha256"])
        self.assertNotIn(b"untouched.py", b)

    def test_grant_mismatch(self):
        self.go("capture")
        for key,val in [("owner","other"),("actor","other"),("task","other"),("revision","c"*64),
                        ("project","other"),("expires",501),("paths", ["app.py"])]:
            with self.subTest(key=key), self.assertRaises(rb.Rejected):
                self.f.intent(dict(self.g, **{key:val}), self.p, "apply")

    def test_rejects_bad_grant(self):
        for g in [dict(self.g, extras=1), dict(self.g, expires=True), dict(self.g, paths=["../x"]),
                  dict(self.g, operations=["read"]), dict(self.g, revision="G"*64),
                  dict(self.g, paths=["old.py","app.py"]), dict(self.g, paths=["app.py","app.py"])]:
            with self.assertRaises(rb.Rejected):
                self.f.intent(g, self.p, "capture")

    def test_expiry_at_entry_and_commit(self):
        self.permit("capture")
        self.clock = 500
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"capture")
        self.assertEqual(self.f.status()["audit"], ())
        self.f._utc = iter((499,500)).__next__
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"capture")
        self.assertEqual(self.f.status()["phase"], "new")

    def test_revocation_after_apply(self):
        self.deployed()
        self.permit("recover", ("old.py",))
        self.gate.revoked = True
        st = self.f.status()
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g, self.p, "recover", selected=("old.py",))
        self.assertEqual(self.f.status(), st)

    def test_synthetic_target_isolation(self):
        self.permit("capture")
        other = self.fixture()
        with self.assertRaises(rb.Rejected):
            other.perform(self.g,self.p,"capture")
        self.assertNotEqual(other.status()["fixture"], self.f.status()["fixture"])

    def test_caller_cannot_mutate_snapshot(self):
        self.original["app.py"] = b"changed outside"
        self.go("capture")
        self.go("apply")
        self.go("recover", ("app.py",))
        st = self.f.status()
        st["files"]["app.py"] = "mutated copy"
        self.assertEqual(self.f.status()["files"]["app.py"],rb.sha(b"A"))

    def test_owner_change_even_if_bytes_return(self):
        self.deployed()
        self.permit("recover", ("app.py",))
        self.f.owner_edit_fixture({"app.py": b"C"})
        self.f.owner_edit_fixture({"app.py": b"B"})
        st = self.f.status()
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"recover",selected=("app.py",))
        self.assertEqual(st, self.f.status())

    def test_unrelated_owner_change(self):
        self.go("capture")
        self.f.owner_edit_fixture({"untouched.py": b"owner"})
        with self.assertRaises(rb.Rejected):
            self.go("apply")
        self.assertEqual(self.f.status()["files"]["untouched.py"],rb.sha(b"owner"))

    def test_digest_mismatch_entire_set(self):
        self.deployed()
        # White-box fixture fault independent of the generation fence.
        self.f._s = replace(self.f._s, files=dict(self.f._s.files, **{"new.py": b"drift"}))
        st = self.f.status()
        with self.assertRaises(rb.Rejected):
            self.go("recover", ("app.py",))
        self.assertEqual(self.f.status(), st)

    def test_empty_is_not_absent(self):
        c = list(self.p.changes)
        c[-1] = rb.Change("old.py", None, b"wrong")
        with self.assertRaises(rb.Rejected):
            self.f.intent(self.g, replace(self.p, changes=tuple(c)), "capture")

    def test_recover_selection_bound(self):
        self.deployed()
        self.permit("recover", ("new.py",))
        for sub in [("old.py",), ("new.py","old.py"), ("new.py","new.py"), ("untouched.py",), (), None]:
            with self.assertRaises(rb.Rejected):
                self.f.perform(self.g, self.p, "recover", selected=sub)

    def test_atomic_postcheck_fault(self):
        self.deployed()
        selection = ("app.py","new.py","old.py")
        self.permit("recover", selection)
        st = self.f.status()
        originals = rb.tree
        def damaged(t):
            r = originals(t)
            r["old.py"] = b"not original"
            return r
        with patch.object(rb,"tree",damaged), self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"recover",selected=selection)
        self.assertEqual(self.f.status(), st)

    def test_unselected_postcheck_fault(self):
        self.deployed()
        self.permit("recover", ("app.py",))
        st = self.f.status()
        with patch.object(rb, "tree", lambda t: dict(t, **{"untouched.py": b"fault"})), self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"recover",selected=("app.py",))
        self.assertEqual(self.f.status(),st)

    def test_strict_verdict(self):
        self.gate.nonbool = True
        self.permit("capture")
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"capture")
        self.assertEqual(self.f.status()["phase"],"new")

    def test_ambiguous_exit_quarantines(self):
        self.go("capture")
        self.permit("apply")
        self.gate.flush_error = True
        with self.assertRaises(rb.Rejected):
            self.f.perform(self.g,self.p,"apply")
        self.assertEqual(self.f.status()["phase"],"quarantined")
        self.gate.flush_error = False
        with self.assertRaises(rb.Rejected):
            self.go("recover",("app.py",))

    def test_aggressive_input_rejections(self):
        for k in ("../pass", "/x", "a//b", "x:y", "a/../b", "nul", "COM1.cfg", ".env"):
            q = rb.Plan((rb.Change(k, None, b"B"),), self.p.tests_sha256)
            with self.assertRaises(rb.Rejected):
                rb.fingerprint(q)
        for names in [("A", "a"), ("a", "a/b"), ("b", "a")]:
            with self.assertRaises(rb.Rejected):
                rb.fingerprint(rb.Plan(tuple(rb.Change(k,None,b"B") for k in names),self.p.tests_sha256))

    def test_concurrent_restore_exactly_once(self):
        self.deployed()
        sub = ("old.py",)
        self.permit("recover",sub)
        barrier = threading.Barrier(2)
        results = []
        def run():
            barrier.wait(timeout=3)
            try:
                self.f.perform(self.g,self.p,"recover",selected=sub)
            except rb.Rejected:
                results.append(False)
            else:
                results.append(True)
        ts = [threading.Thread(target=run) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=4)
        self.assertCountEqual(results,[True,False])
        self.assertEqual(len(self.f.status()["audit"]),3)


if __name__ == "__main__":
    unittest.main()
