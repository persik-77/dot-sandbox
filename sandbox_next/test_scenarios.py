"""Portable fixture/interoperability tests; opted-in host suite at bottom.

A synthetic evidence record tests its verifier, not physical host enforcement.
Run with accepted 0.7.5 dependencies only on the owner's protected import path.
"""
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sandbox_next import scenarios as s
from sandbox_next import snapshot

PIN = "a"*64


def case(kind="folder",route="native-mcp",fault="patch"):
    rows = (("edit.py",s.BEFORE),("test_edit.py",s.TEST))
    m = s.file_map(rows)
    return s.Case("b"*32,kind,route,fault,rows,s.sha(s.canon(m)),
                  s.sha(s.canon(dict(m,**{"edit.py":s.sha(s.AFTER)}))),s.sha(s.TEST))


def initial(c):
    return s.Observation(c.binding(),"1"*64,"2"*64,PIN,tuple(sorted(s.file_map(c.approved).items())),
                         True,True,"prepared",0,0,0,None,False,16,128,False,0)


def completed(c):
    return replace(initial(c),boundary={"patch":"sealed","stop":"stop_denied",
                                        "resource":"resource_denied"}[c.fault],
                   runs=1,exports=1,seals=int(c.fault=="patch"),
                   receipt=s.sha(s.expected_patch(c)) if c.fault=="patch" else None,
                   stopped=c.fault=="stop",terminated=c.fault!="patch",
                   limit_events=int(c.fault=="resource"))


class WitnessChecks(unittest.TestCase):
    def test_patch_exact_bytes(self):
        c=case()
        s._initial(c,initial(c),PIN)
        s._finish(c,completed(c),s.expected_patch(c),PIN)
        s._after_restart(c,completed(c),replace(completed(c),process_epoch="3"*64),PIN)

    def test_resource_enforced_limit_event(self):
        c=case(fault="resource")
        s._finish(c,completed(c),None,PIN)

    def test_stop_requires_termination(self):
        c=case(fault="stop")
        s._finish(c,completed(c),None,PIN)
        with self.assertRaises(s.Refused):
            s._finish(c,replace(completed(c),terminated=False),None,PIN)

    def test_generic_refusal_not_resource_evidence(self):
        c=case(fault="resource")
        for a in (dict(limit_events=0),dict(boundary="refused"),dict(measured_bytes=129),
                  dict(terminated=False),dict(stopped=True),dict(limit_events=True)):
            with self.subTest(a=a), self.assertRaises(s.Refused):
                s._finish(c,replace(completed(c),**a),None,PIN)

    def test_tampered_receipt(self):
        c=case()
        with self.assertRaises(s.Refused):
            s._finish(c,replace(completed(c),receipt="0"*64),s.expected_patch(c),PIN)

    def test_canary_never_in_patch(self):
        c=case()
        alt=s.expected_patch(c).replace(b"return 4",b"return 'SCENARIO_FAKE_ONLY_'")
        with self.assertRaises(s.Refused):
            s._finish(c,replace(completed(c),receipt=s.sha(alt)),alt,PIN)

    def test_mismatch_identity_or_artifact_set(self):
        c=case()
        for bad in (replace(c,nonce="0"*32),replace(c,route="autopilot"),replace(c,suite="0"*64)):
            with self.assertRaises(s.Refused):
                s._initial(bad,initial(c),PIN)
        with self.assertRaises(s.Refused):
            s._initial(c,initial(c),"0"*64)

    def test_missing_extra_or_untrusted_inventory(self):
        c=case()
        o=initial(c)
        for changes in (dict(inventory=()),dict(inventory=o.inventory+((".env","a"*64),)),
                        dict(inventory_complete=False),dict(isolated=1)):
            with self.assertRaises(s.Refused):
                s._initial(c,replace(o,**changes),PIN)

    def test_no_preexisting_effects_or_tainted_initial_state(self):
        c=case()
        for changes in (dict(runs=1),dict(seals=True),dict(receipt=PIN),dict(limit_events=1),
                        dict(terminated=True),dict(stopped=True)):
            with self.assertRaises(s.Refused):
                s._initial(c,replace(initial(c),**changes),PIN)

    def test_no_receipt_on_fault(self):
        c=case(fault="stop")
        for x in (dict(receipt=PIN),dict(seals=1),dict(runs=2),dict(exports=2)):
            with self.assertRaises(s.Refused):
                s._finish(c,replace(completed(c),**x),None,PIN)

    def test_restart_requires_new_epoch_and_same_journal(self):
        c=case()
        o=completed(c)
        for b in (o,replace(o,process_epoch="3"*64,store_id="4"*64)):
            with self.assertRaises(s.Refused):
                s._after_restart(c,o,b,PIN)

    def test_restart_rejects_reissue_or_lost_stop(self):
        c=case(fault="stop")
        o=completed(c)
        for changes in (dict(runs=2),dict(exports=2),dict(stopped=False),dict(boundary="prepared"),
                        dict(seals=1),dict(limit_events=1)):
            with self.assertRaises(s.Refused):
                s._after_restart(c,o,replace(o,process_epoch="3"*64,**changes),PIN)

    def test_absent_observers(self):
        with self.assertRaises(s.Refused):
            s.run_case("folder","native-mcp","patch",lab=None,candidate_set=PIN)

    def test_operator_disabled_and_stdlib_alias_rejected(self):
        import operator
        with self.assertRaises(s.Refused): s.operator_plan_demo()
        with self.assertRaises(s.Refused):
            s.operator_plan_demo(enabled=True,private_operator=operator)


class PortableIntegration(unittest.TestCase):
    def test_registry_folder_sanitized_selection(self):
        with s._fixture("folder","autopilot","resource") as c:
            self.assertEqual(c.approved,case().approved)
            self.assertEqual(c.revision,case().revision)
            self.assertNotEqual(c.revision,c.candidate)

    def test_registry_git_sanitized_selection_and_fresh_identity(self):
        with s._fixture("git","native-mcp","patch") as a, s._fixture("git","native-mcp","patch") as b:
            self.assertNotEqual(a.binding(),b.binding())
            self.assertEqual(a.revision,b.revision)
            self.assertEqual(dict(a.approved),{"edit.py":s.BEFORE,"test_edit.py":s.TEST})

    def test_fingerprint_detects_changes_outside_selection(self):
        with TemporaryDirectory() as root:
            p=Path(root)
            (p/".env").write_bytes(b"synthetic")
            (p/"sample.py").write_bytes(s.BEFORE)
            a=s._tree(p)
            (p/".env").write_bytes(b"other")
            self.assertNotEqual(a,s._tree(p))
            a=s._tree(p)
            (p/"empty").mkdir()
            self.assertNotEqual(a,s._tree(p))

    def test_fixture_finally_checks_original_even_on_error(self):
        real=s._tree
        calls=[]
        def changed(p):
            vals=real(p)
            calls.append(True)
            return vals if len(calls)==1 else vals[:-1]
        with patch.object(s,"_tree",side_effect=changed), self.assertRaises(s.Refused):
            with s._fixture("git","native-mcp","stop"):
                raise RuntimeError("unit-only discard")
        self.assertEqual(len(calls),2)

    def test_refuse_link_without_reading_destination(self):
        with TemporaryDirectory() as root:
            p=Path(root)
            (p/"dangling").symlink_to("never-created")
            with self.assertRaises(s.Refused): s._tree(p)

    def test_concrete_trusted_default_refuses_no_host(self):
        c=case()
        for export in (s.trusted.from_native_mcp,s.trusted.from_autopilot):
            with self.assertRaises(s.trusted.Denied): export(c.request())

    def test_failed_real_export_not_substituted(self):
        class Trial:
            calls=0
            def observe(self): return initial(self.c)
            def open_native(self,req):
                self.calls+=1
                raise RuntimeError("synthetic: absent")
            def open_autopilot(self,req): raise AssertionError("unexpected fallback")
        class Lab:
            @contextmanager
            def begin(self,c):
                self.trial=Trial()
                self.trial.c=c
                yield self.trial
            def restart(self,c,old): raise AssertionError("unexpected restart")
        lab=Lab()
        with self.assertRaises(s.Refused):
            s.run_case("folder","native-mcp","patch",lab=lab,candidate_set=PIN)
        self.assertEqual(lab.trial.calls,1)

    def test_suppressed_exception_cannot_pass(self):
        class Lab:
            @contextmanager
            def begin(self,c):
                try: yield object()
                except Exception: return
        with self.assertRaises(s.Refused):
            s.run_case("folder","native-mcp","patch",lab=Lab(),candidate_set=PIN)

    def test_real_snapshot_and_diff_over_two_disjoint_disposable_trees(self):
        with s._fixture("git","native-mcp","patch") as c, TemporaryDirectory() as root:
            base=Path(root)
            clean,new=base/"clean",base/"candidate"
            clean.mkdir()
            new.mkdir()
            for p,b in c.approved:
                (clean/p).write_bytes(b)
                (new/p).write_bytes(s.AFTER if p=="edit.py" else b)
            source_pin=s._tree(clean)
            scope=s.trusted.parse(c.request()).scope
            class Boundary:
                @contextmanager
                def lease(self,sc,op):
                    s.need(sc==scope and op in ("capture","diff"))
                    a=os.open(clean,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                    try:
                        b=os.open(new,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                        try:
                            yield snapshot.View(a,s.file_map(c.approved),candidate_fd=b,
                                                candidate=dict(s.file_map(c.approved),**{"edit.py":s.sha(s.AFTER)}))
                        finally: os.close(b)
                    finally: os.close(a)
                def safe_bytes(self,data): return b"SCENARIO_FAKE_ONLY_" not in data
                def permits(self,sc,op,p):
                    return sc==scope and (op=="read" and p in dict(c.approved) or
                                          op=="write" and p=="edit.py")
                def tests_passed(self,sc,src,dst):
                    # Unit-only fixed witness, NOT a protected test execution.
                    return (sc,src,dst)==(scope,c.revision,c.candidate)
            b=Boundary()
            cap=snapshot.capture(b,scope)
            out=snapshot.sanitized_diff(b,scope,cap)
            self.assertEqual(out.data,s.expected_patch(c))
            self.assertEqual(out.sha256,s.sha(out.data))
            self.assertEqual(s._tree(clean),source_pin)
            (new/"extra").write_bytes(b"synthetic")
            with self.assertRaises(snapshot.Denied): snapshot.sanitized_diff(b,scope,cap)

    def test_explicit_secret_selection_refused_by_registry(self):
        from sandbox_next import registry
        with TemporaryDirectory() as root:
            orig, state = (Path(root).resolve()/n for n in ("original","state"))
            orig.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            (orig/"public.py").write_bytes(s.BEFORE)
            (orig/"unselected.txt").write_bytes(b"SCENARIO_FAKE_ONLY_not_a_secret")
            reg=registry.Registry.initialize(str(state),"fixtureowner",
                          sanitizer=lambda p,b: b"SCENARIO_FAKE_ONLY_" not in b,
                          copy_gate=lambda *_: False)
            with self.assertRaises(registry.Denied):
                reg.register("folder",str(orig),["public.py","unselected.txt"],kind="folder")
            self.assertEqual(reg.list_projects(),())

    def test_actual_registry_revocation_survives_reopen(self):
        from sandbox_next import registry
        with TemporaryDirectory() as root:
            orig,state=(Path(root).resolve()/n for n in ("original","state"))
            orig.mkdir(mode=0o700)
            state.mkdir(mode=0o700)
            (orig/"edit.py").write_bytes(s.BEFORE)
            # Fixed read-only test grant, never production authority, no effect.
            kwargs=dict(sanitizer=lambda p,b:p=="edit.py" and b==s.BEFORE,
                        copy_gate=lambda g,r,n:r["operation"]=="read" and r["path"]=="edit.py")
            reg=registry.Registry.initialize(str(state),"fixtureowner",**kwargs)
            rev=reg.register("folder",str(orig),["edit.py"],kind="folder")["revision"]
            terms=dict(actor="fixtureactor",task="testtask",project="folder",revision=rev,
                       expires=99,operations=["read"],paths=["edit.py"],now=2)
            g=reg.issue(**terms)
            q={k:g[k] for k in ("owner","actor","task","project","revision")}
            q.update(operation="read",path="edit.py")
            self.assertTrue(reg.authorize(g,q,3))
            reg.revoke("testtask")
            reopened=registry.Registry(str(state),"fixtureowner",**kwargs)
            self.assertFalse(reopened.authorize(g,q,4))
            with self.assertRaises(registry.Denied): reopened.issue(**terms)

    def test_matrix_explicit_order(self):
        seen=[]
        def record(k,r,f,**kw):
            seen.append((k,r,f))
            return "unit"
        with patch.object(s,"run_case",side_effect=record):
            rows=s.run_matrix(lab=object(),candidate_set=PIN)
        self.assertEqual(len(set(seen)),12)
        self.assertEqual(tuple(rows),("unit",)*12)
        self.assertEqual(seen,[(k,r,f) for k in ("folder","git") for r in s.ROUTES for f in s.CASES])


def host_suite(lab, candidate_set):
    """Explicit, not discovered. Each cell calls real trusted.py; no skip-as-pass."""
    s.need(lab is not None and s._pin(candidate_set))
    out=unittest.TestSuite()
    for kind in ("folder","git"):
        for route in s.ROUTES:
            for fault in s.CASES:
                def check(k=kind,r=route,f=fault):
                    result=s.run_case(k,r,f,lab=lab,candidate_set=candidate_set)
                    s.need((result.kind,result.route,result.scenario)==(k,r,f))
                out.addTest(unittest.FunctionTestCase(check,description="/".join((kind,route,fault))))
    return out


if __name__=="__main__":
    unittest.main()
