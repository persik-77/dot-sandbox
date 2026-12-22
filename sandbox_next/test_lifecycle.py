"""Offline fixture tests. No installation, services, elevated execution or network."""
import copy
import json
import threading
import unittest
from contextlib import contextmanager

from sandbox_next.lifecycle import Bundle, Disposable, Held, Plan, Uncertain, canon, sha


PROFILE = b'{ "trusted": true, "unknown": [2, 1], "name":"me" }\r\n'
OLD = Bundle("0.7.4", (("managed/a.bin", b"v1"), ("managed/legacy", b"old")))
NEW = Bundle("0.7.5", (("managed/a.bin", b"v2"), ("managed/docs", b"read")))
SUITE = b"reviewed fixture suite"


class Gate:
    def __init__(self):
        self.now = 10
        self.approved = None
        self.answer = True
        self.stopped = False
        self.during = None

    def utc_now(self):
        return self.now

    def revoked(self, grant, request):
        return self.stopped

    @contextmanager
    def fence(self, grant, request, manifest):
        if self.during is not None:
            self.now = self.during
        yield self.answer if (sha(manifest) == self.approved and not self.stopped and
                              json.loads(grant)["owner"] == "owner") else False


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.fx = self.fixture()
        self.gate = Gate()
        self.i = 0

    def fixture(self, baseline=None):
        f = Disposable(owner="owner", project="demo", settings=PROFILE, baseline=baseline)
        self.addCleanup(f.close)
        return f

    def scope(self, f, target, op):
        self.i += 1
        view = f.view()
        oldpaths = set(view["package"]["files"]) if view["package"] else set()
        paths = sorted(oldpaths | {p for p, _ in target.files} | {"lifecycle/manifest"}) if target else sorted(
            oldpaths | {"lifecycle/manifest"})
        req = dict(owner="owner",actor="actor",project="demo",task="t"+str(self.i),revision="a"*64)
        return dict(req,operations=["write"],paths=paths,expires=20), dict(req,operation="write",path="lifecycle/manifest")

    def prep(self,f,op,target,rollback_target=None):
        g,r = self.scope(f,rollback_target if op=="rollback" else target,op)
        p = f.plan(g,r,op,bundle=target,suite=SUITE,now=self.gate.now)
        self.gate.approved = p.digest
        return g,r,p

    def commit(self,f,g,r,p,op,target=None,**extra):
        return f.apply(g,r,op,bundle=target,suite=SUITE,displayed=p,authority=self.gate,**extra)

    def test_install_update_remove_full_lifecycle(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        self.assertEqual(self.commit(self.fx,g,r,p,"install",NEW),1)
        newer = Bundle("0.7.5", (("managed/docs", b"changed"),))
        g,r,p = self.prep(self.fx,"update",newer)
        self.assertEqual(self.commit(self.fx,g,r,p,"update",newer),2)
        g,r,p = self.prep(self.fx,"remove",None)
        self.assertEqual(self.commit(self.fx,g,r,p,"remove"),3)
        self.assertIsNone(self.fx.view()["package"])
        self.assertEqual(self.fx.view()["settings"],PROFILE)

    def test_legacy_update_and_rollback_exact_files_settings(self):
        f = self.fixture(OLD)
        before = f.view()
        g,r,p = self.prep(f,"update",NEW)
        self.commit(f,g,r,p,"update",NEW)
        self.assertNotEqual(f.view()["package"],before["package"])
        g,r,p = self.prep(f,"rollback",None,OLD)
        self.commit(f,g,r,p,"rollback")
        self.assertEqual(f.view(),dict(before,epoch=2))
        with self.assertRaises(Held):
            self.prep(f,"rollback",None,NEW)

    def test_rollback_install(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        self.commit(self.fx,g,r,p,"install",NEW)
        g,r,p = self.prep(self.fx,"rollback",None)
        self.commit(self.fx,g,r,p,"rollback")
        self.assertIsNone(self.fx.view()["package"])

    def test_rollback_remove(self):
        f = self.fixture(OLD)
        original = f.view()["package"]
        g,r,p = self.prep(f,"remove",None)
        self.commit(f,g,r,p,"remove")
        g,r,p = self.prep(f,"rollback",None,OLD)
        self.commit(f,g,r,p,"rollback")
        self.assertEqual(f.view()["package"],original)

    def test_pure_canonical_plan_without_settings_content(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        self.assertEqual(self.fx.view()["epoch"],0)
        doc = json.loads(p.manifest)
        self.assertEqual(canon(doc),p.manifest)
        self.assertEqual(doc["settings_sha256"],sha(PROFILE))
        self.assertNotIn(PROFILE,p.manifest)
        self.assertEqual(doc["suite"],sha(SUITE))
        reordered = Bundle(NEW.version,tuple(reversed(NEW.files)))
        self.assertEqual(self.fx.plan(g,r,"install",bundle=reordered,suite=SUITE,now=12),p)

    def test_no_inheritance_of_legacy_trust(self):
        f = self.fixture(OLD)
        g,r,p = self.prep(f,"update",NEW)
        self.commit(f,g,r,p,"update",NEW)
        self.assertIs(f.view()["trusted"],False)
        self.assertIs(f.view()["elevated"],False)
        self.assertEqual(f.view()["sandbox"],"local")
        self.assertEqual(f.view()["settings"],PROFILE)

    def test_invalid_operation_combinations(self):
        for op,target in (("remove",None),("rollback",None),("update",NEW),
                          ("install",None),("remove",NEW),("repair",NEW),("install",OLD)):
            with self.subTest(op=op), self.assertRaises(Held):
                self.prep(self.fx,op,target)

    def test_noop_update_and_reinstall_refused(self):
        f = self.fixture(NEW)
        for op in ("install","update"):
            with self.subTest(op=op), self.assertRaises(Held):
                self.prep(f,op,NEW)

    def test_unsafe_bundle_names_and_oversize(self):
        g,r,_ = self.prep(self.fx,"install",NEW)
        for files in ((("managed/../x",b"x"),),(("managed/NUL.txt",b"x"),),
                      (("managed/com1.bin",b"x"),),(("C:/tmp",b"x"),),
                      (("managed/trusted.",b"x"),),(("managed/a",b"x"),("managed/a/b",b"y")),
                      (("managed/a",b"x"),("managed/a",b"y")),(("managed/a",bytearray(b"x")),),
                      (("managed/a",b"x"*(2**20+1)),)):
            with self.subTest(name=files[0][0]), self.assertRaises(Held):
                self.fx.plan(g,r,"install",bundle=Bundle("0.7.5",files),suite=SUITE,now=10)

    def test_unknown_bundle_version_and_foreign_paths(self):
        with self.assertRaises(Held):
            self.prep(self.fx,"install",Bundle("0.8.0",NEW.files))
        g,r,_ = self.prep(self.fx,"install",NEW)
        for paths in (["lifecycle/manifest"],g["paths"]+["managed/z"],g["paths"]+["managed/docs"]):
            with self.assertRaises(Held):
                self.fx.plan(dict(g,paths=paths),r,"install",bundle=NEW,suite=SUITE,now=10)

    def test_missing_grant_readonly_or_different_identity(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        for key in g:
            x = copy.deepcopy(g)
            del x[key]
            with self.assertRaises(Held):
                self.commit(self.fx,x,r,p,"install",NEW)
        for x,y in ((dict(g,operations=["read"]),r),(g,dict(r,actor="foreign")),
                    (dict(g,project="other"),dict(r,project="other"))):
            with self.assertRaises(Held):
                self.commit(self.fx,x,y,p,"install",NEW)

    def test_freshness_and_clock_regression(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        for d in (9,20,True):
            self.gate.now = 10
            self.gate.during = d
            with self.assertRaises(Held):
                self.commit(self.fx,g,r,p,"install",NEW)
            self.assertEqual(self.fx.view()["epoch"],0)

    def test_empty_suite_and_different_test_source(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        for suite in (b"",b"changed suite"):
            with self.assertRaises(Held):
                self.fx.apply(g,r,"install",bundle=NEW,suite=suite,displayed=p,authority=self.gate)

    def test_approval_not_exact_or_boolean_refused(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        for approved,answer in ((p.digest,1),("f"*64,True),(None,True),(p.digest,None)):
            self.gate.approved,self.gate.answer = approved,answer
            with self.assertRaises(Held):
                self.commit(self.fx,g,r,p,"install",NEW)

    def test_foreign_fixture_stale_plan_and_tamper(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        other = self.fixture()
        with self.assertRaises(Held):
            self.commit(other,g,r,p,"install",NEW)
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,Plan(p.manifest+b" "),"install",NEW)
        g2,r2,p2 = self.prep(self.fx,"install",NEW)
        self.commit(self.fx,g2,r2,p2,"install",NEW)
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW)

    def test_precommit_interrupts_leave_old_image_and_no_receipt(self):
        for fault in ("after_stage","after_receipt"):
            f = self.fixture(OLD)
            before = f.view()
            g,r,p = self.prep(f,"update",NEW)
            with self.subTest(fault=fault), self.assertRaises(Held):
                self.commit(f,g,r,p,"update",NEW,fixture_fault=fault)
            self.assertEqual(f.view(),before)
            self.assertIsNone(f.receipt(g["task"],p.digest))

    def test_uncertain_reply_reconcile_without_reissue(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        with self.assertRaises(Uncertain):
            self.commit(self.fx,g,r,p,"install",NEW,fixture_fault="lost_reply")
        self.assertEqual(self.fx.receipt(g["task"],p.digest),1)
        with self.assertRaises(Held):
            self.fx.receipt(g["task"],"0"*64)
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW)
        self.assertEqual(self.fx.view()["epoch"],1)

    def test_precommit_stop_denies_fence(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        self.gate.stopped = True
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW)

    def test_stop_persistent_across_connections(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        with self.assertRaises(Held):
            self.fx.record_stop(g,r,authority=self.gate)
        self.gate.stopped = True
        self.fx.record_stop(g,r,authority=self.gate)
        self.gate.stopped = False
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW)
        with self.assertRaises(Held):
            self.fx.plan(g,r,"install",bundle=NEW,suite=SUITE,now=10)

    def test_concurrent_duplicate_commits_once(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        outcomes = []
        barrier = threading.Barrier(2)
        def run():
            barrier.wait(timeout=2)
            try:
                outcomes.append(self.commit(self.fx,g,r,p,"install",NEW))
            except Held:
                outcomes.append("held")
        workers = [threading.Thread(target=run) for _ in range(2)]
        for t in workers:
            t.start()
        for t in workers:
            t.join(timeout=5)
        self.assertCountEqual(outcomes,[1,"held"])
        self.assertEqual(self.fx.view()["epoch"],1)

    def test_receipt_survives_fence_exit_failure_after_commit(self):
        class Lost(Gate):
            @contextmanager
            def fence(self,g,r,m):
                with super().fence(g,r,m) as ok:
                    yield ok
                raise Held("synthetic acknowledgment lost")
        self.gate = Lost()
        g,r,p = self.prep(self.fx,"install",NEW)
        with self.assertRaises(Uncertain):
            self.commit(self.fx,g,r,p,"install",NEW)
        self.assertEqual(self.fx.receipt(g["task"],p.digest),1)

    def test_suppressing_adapter_does_not_turn_staging_failure_into_success(self):
        class Suppress(Gate):
            @contextmanager
            def fence(self,g,r,m):
                try:
                    with super().fence(g,r,m) as ok:
                        yield ok
                except Held:
                    return
        self.gate = Suppress()
        g,r,p = self.prep(self.fx,"install",NEW)
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW,fixture_fault="after_stage")
        self.assertEqual(self.fx.view()["epoch"],0)

    def test_closed_fixture_rejects_access(self):
        g,r,p = self.prep(self.fx,"install",NEW)
        self.fx.close()
        with self.assertRaises(Held):
            self.commit(self.fx,g,r,p,"install",NEW)


if __name__ == "__main__":
    unittest.main()
