"""Deterministic offline operator tests; no production target, commands or services."""
import copy
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

_spec = importlib.util.spec_from_file_location("ds2280_operator_candidate",
                                              Path(__file__).with_name("operator.py"))
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod
_spec.loader.exec_module(mod)


class Fixture:
    """Trusted adapter double with an in-memory disposable byte buffer."""
    def __init__(self):
        self.body = b"old"
        self.next = b"new"
        self.now = 12
        self.approved = ""
        self.revoked = False
        self.disposable = True
        self.opt_in = True
        self.tested = True
        self.stop_ok = True
        self.after_precheck = False
        self.crash = False
        self.bad_receipt = False
        self.skip_fence = False
        self.consumed = set()
        self.calls = 0

    def inspect(self, raw):
        d = json.loads(raw)
        digest = mod.sha(raw)
        return mod.Witness(digest, mod.sha(mod.wire(d["grant"])), self.approved,
                           self.now, self.opt_in, self.disposable, self.tested,
                           not self.revoked, digest == self.approved,
                           mod.sha(self.body) == d["evidence"]["before_sha"])

    def may_stop(self, owner, task):
        return self.stop_ok

    def apply_once(self, raw, approve):
        self.calls += 1
        doc = json.loads(raw)
        h = mod.sha(raw)
        if self.after_precheck:
            self.revoked = True
        if not self.skip_fence:
            approve(self.inspect(raw))
            if h in self.consumed or mod.sha(self.next) != doc["evidence"]["after_sha"]:
                raise mod.Denied("fixture refused")
            self.consumed.add(h)
            self.body = self.next
        if self.crash:
            raise SystemExit
        return mod.Receipt(h, doc["evidence"]["target"], mod.sha(self.body),
                           not self.bad_receipt)


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "journal.db"
        self.port = Fixture()
        self.g = dict(owner="u1",actor="a1",project="test",task="t1",revision="a"*64,
                      expires=25, operations=["read","write"], paths=["src/sample.py"])
        self.req = {k:self.g[k] for k in ("owner","actor","task","project","revision")}
        self.req.update(operation="write",path="src/sample.py")
        self.e = dict(target="disposable1", before_sha=mod.sha(b"old"), after_sha=mod.sha(b"new"),
                      patch_sha="c"*64, source_sha="d"*64,tests_sha="e"*64,test_receipt_sha="f"*64)
        self.db = self.connect()
        self.op = mod.Operator(self.db,self.port,enabled=True)
        self.op.initialize()

    def connect(self):
        c = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(c.close)
        return c

    def stage(self):
        self.h = self.op.stage(self.g,self.req,self.e)
        self.port.approved = self.h
        return self.h

    def apply(self):
        return self.op.apply("u1","t1",self.h)

    def test_exact_application(self):
        self.stage()
        receipt = self.apply()
        self.assertEqual(self.e["after_sha"], receipt.after_sha)
        self.assertEqual(b"new",self.port.body)
        self.assertEqual(("PLANNED","CLAIMED","APPLIED"),tuple(v for _,v in self.op.history("u1","t1")))

    def test_disabled_default(self):
        op = mod.Operator(self.db,self.port)
        with self.assertRaises(mod.Denied): op.stage(self.g,self.req,self.e)

    def test_separate_task_opt_in(self):
        self.stage()
        self.port.opt_in = False
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual(0,self.port.calls)

    def test_missing_and_invalid_grant(self):
        for changes in (dict(revision="A"*64),dict(expires=True),dict(operations=["write","read"]),
                        dict(paths=["src/sample.py"]*2),dict(operations=["read"])):
            with self.subTest(changes=changes), self.assertRaises(mod.Denied):
                self.op.stage(dict(self.g,**changes),self.req,self.e)
        with self.assertRaises(mod.Denied): self.op.stage({},self.req,self.e)

    def test_request_binding(self):
        for k,v in dict(owner="u2",actor="a2",task="t2",revision="b"*64,
                        project="other",operation="read",path="src/other.py").items():
            with self.subTest(k=k), self.assertRaises(mod.Denied):
                self.op.stage(self.g,dict(self.req,**{k:v}),self.e)

    def test_path_policy(self):
        for path in ("/tmp/a","../a","x/./a","x/NUL.txt",r"x\a","x//a"):
            with self.subTest(path=path), self.assertRaises(mod.Denied):
                self.op.stage(dict(self.g,paths=[path]),dict(self.req,path=path),self.e)

    def test_rejects_bad_artifact_evidence(self):
        for field in ("before_sha","after_sha","patch_sha","source_sha","tests_sha","test_receipt_sha"):
            with self.subTest(field=field), self.assertRaises(mod.Denied):
                self.op.stage(self.g,self.req,dict(self.e,**{field:"bad"}))

    def test_compile_is_canonical(self):
        before = mod.compile_plan(self.g,self.req,self.e)
        self.assertEqual(before,mod.compile_plan(dict(reversed(list(self.g.items()))),
                                                 copy.deepcopy(self.req),copy.deepcopy(self.e)))
        self.assertEqual(before,mod.wire(json.loads(before)))

    def test_repeat_stage_and_mutation(self):
        h = self.stage()
        self.assertEqual(h,self.op.stage(self.g,self.req,self.e))
        self.e["target"] = "disposable2"
        with self.assertRaises(mod.Denied): self.op.stage(self.g,self.req,self.e)
        self.assertEqual("DRIFT",self.op.history("u1","t1")[-1][1])
        self.assertEqual("disposable1",self.apply().target)

    def test_wrong_expected_document(self):
        self.stage()
        with self.assertRaises(mod.Denied): self.op.apply("u1","t1","1"*64)
        self.assertEqual(0,self.port.calls)

    def test_owner_approval_pin(self):
        self.stage()
        self.port.approved = "9"*64
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual("PRECHECK_DENIED",self.op.history("u1","t1")[-1][1])

    def test_missing_disposable_or_tests_or_permission(self):
        self.stage()
        for attr,value in (("disposable",False),("tested",False),("revoked",True),("opt_in",1)):
            was = getattr(self.port,attr)
            setattr(self.port,attr,value)
            with self.subTest(attr=attr), self.assertRaises(mod.Denied): self.apply()
            setattr(self.port,attr,was)
        self.assertEqual(0,self.port.calls)

    def test_expiry_exclusive(self):
        self.stage()
        for now in (True,25,26,-1):
            self.port.now = now
            with self.subTest(now=now), self.assertRaises(mod.Denied): self.apply()

    def test_target_drift(self):
        self.stage()
        self.port.body = b"owner changed"
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual(b"owner changed",self.port.body)

    def test_fence_revocation(self):
        self.stage()
        self.port.after_precheck = True
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual(b"old",self.port.body)
        self.assertEqual("QUARANTINED",self.op.recover("u1","t1"))
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual(1,self.port.calls)

    def test_stop_before_and_after_stage(self):
        self.op.stop("u1","t2")
        self.stage()
        self.op.stop("u1","t1")
        with self.assertRaises(mod.Denied): self.apply()
        op2 = mod.Operator(self.connect(),self.port,enabled=True)
        self.assertEqual("STOPPED",op2.recover("u1","t2"))
        self.assertEqual("STOPPED",op2.recover("u1","t1"))
        with self.assertRaises(mod.Denied): op2.stage(dict(self.g,task="t2"),dict(self.req,task="t2"),self.e)
        self.assertEqual(0,self.port.calls)

    def test_unprivileged_stop(self):
        self.stage()
        self.port.stop_ok = False
        with self.assertRaises(mod.Denied): self.op.stop("u1","t1")
        self.assertEqual("PLANNED",self.op.status("u1","t1"))

    def test_applied_not_reissued(self):
        self.stage()
        self.apply()
        op2 = mod.Operator(self.connect(),self.port,enabled=True)
        self.assertEqual("APPLIED",op2.recover("u1","t1"))
        with self.assertRaises(mod.Denied): op2.apply("u1","t1",self.h)
        self.assertEqual(1,self.port.calls)

    def test_crash_after_effect(self):
        self.stage()
        self.port.crash = True
        with self.assertRaises(SystemExit): self.apply()
        self.assertEqual(b"new",self.port.body)
        op2 = mod.Operator(self.connect(),self.port,enabled=True)
        self.assertEqual("CLAIMED",op2.status("u1","t1"))
        self.assertEqual("QUARANTINED",op2.recover("u1","t1"))
        with self.assertRaises(mod.Denied): op2.apply("u1","t1",self.h)
        self.assertEqual(1,self.port.calls)

    def test_bad_receipt(self):
        self.stage()
        self.port.bad_receipt = True
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual("QUARANTINED",self.op.status("u1","t1"))

    def test_missing_final_fence(self):
        self.stage()
        self.port.skip_fence = True
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual("QUARANTINED",self.op.status("u1","t1"))

    def test_no_reset_and_unsafe_durability(self):
        with self.assertRaises(mod.Denied): self.op.initialize()
        conn = self.connect()
        conn.execute("PRAGMA synchronous=OFF")
        with self.assertRaises(mod.Denied): mod.Operator(conn,self.port,enabled=True)
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        with self.assertRaises(mod.Denied): mod.Operator(conn,self.port,enabled=True)

    def test_audit_has_no_raw_inputs(self):
        self.stage()
        self.apply()
        rows = list(self.db.execute("SELECT k,event FROM op_audit"))
        self.assertTrue(all(key == mod.sha(mod.wire(["u1","t1"])) for key,_ in rows))
        self.assertNotIn("sample.py",repr(rows))
        self.assertNotIn("disposable1",repr(rows))

    def test_corrupted_plan_refused(self):
        self.stage()
        self.db.execute("UPDATE op_task SET p=?", (b"{}",))
        with self.assertRaises(mod.Denied): self.apply()
        self.assertEqual(0,self.port.calls)


if __name__ == "__main__":
    unittest.main()
