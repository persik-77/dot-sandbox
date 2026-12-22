"""Offline contract tests. Mocked observations never count as native isolation evidence."""
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from sandbox_next import darwin as d


IMG = "a"*64
DATA = b"value = 7\n"
H = d.sha(DATA)
UID = 501
VM = d.Target("f"*64,3)
COPY = d.Copy((8,13),(8,15),H)


def arguments():
    ids = dict(owner="owner1",actor="actor1",project="sandbox",task="t",revision="r1")
    return (dict(ids,expires=140,operations=["source_digest"],paths=["pkg/demo.py"]),
            dict(ids,operation="source_digest",path="pkg/demo.py"))


def make(grant=None,req=None,**change):
    g,r = arguments()
    kw = dict(run="run2",uid=UID,content_sha256=H,memory_bytes=1<<27,vcpus=2,lifetime_s=30)
    kw.update(change)
    return d.plan(g if grant is None else grant,r if req is None else req,**kw)


class Fixture:
    """Synthetic independent records. No real process, guest, ACL or native limits."""
    def __init__(self,p):
        self.p=p
        self.phase="paused"
        self.t=100
        self.target=VM
        self.revoked=False
        self.used=False
        self.apply_count=0
        self.stop_count=0
        self.edit=lambda x:x
        self.end_edit=lambda x:x
        self.fail_release=False
        self.fail_stop=False
        self.tombstone=False

    def allowed(self,p,at):
        return p == self.p and not self.revoked and not self.tombstone and at < p.expires

    def snapshot(self,p,salt):
        return self.edit(d.Sample(p.key,salt,self.t,self.target,self.phase,COPY,IMG,
                           UID,"dedicated-darwin-vm",2,1<<27,126,(),(),(),(),d._REQUIRED))

    def resume_once(self,p,s):
        if not self.allowed(p,self.t) or self.used or self.phase!="paused" or s.target!=self.target:
            return False
        self.used=True
        self.apply_count+=1
        self.phase="running"
        if self.fail_release:
            raise OSError("fixture-only: ambiguous receipt")
        return True

    def fence_stop(self,p,target):
        if p!=self.p or target!=self.target or self.fail_stop:
            return False
        self.tombstone=True
        self.phase="stopped"
        self.stop_count+=1
        return True

    def inspect_stop(self,p,t,n):
        return self.end_edit(d.Stopped(p.key,n,t,self.t,self.tombstone,
                             self.phase=="stopped",self.phase=="stopped",self.phase=="stopped"))


class Portable(unittest.TestCase):
    def setUp(self):
        self.p=make()
        self.f=Fixture(self.p)
        a=patch.object(d.sys,"platform","darwin")
        a.start()
        self.addCleanup(a.stop)
        a=patch.object(d,"_owner_uid",return_value=UID)
        a.start()
        self.addCleanup(a.stop)
        a=patch.object(d,"inspect_copy",return_value=COPY)
        self.copy=a.start()
        self.addCleanup(a.stop)
        self.a=d.Darwin(host=self.f,image_sha256=IMG,enabled=True,clock=lambda:self.f.t)

    def start(self):
        return self.a.start(self.p,copy_fd=3)

    def test_complete_scoped_lifecycle(self):
        lease=self.start()
        self.f.t+=1
        self.assertEqual(self.a.verify(self.p,lease,copy_fd=3).at,101)
        self.a.stop(self.p,lease.target)
        self.assertTrue(self.f.tombstone)
        self.assertEqual(self.f.apply_count,1)

    def test_disabled_default(self):
        with self.assertRaises(d.Denied): d.Darwin(host=self.f,image_sha256=IMG)

    def test_no_backend_no_fallback(self):
        with self.assertRaises(d.Denied): d.Darwin(enabled=True,image_sha256=IMG)

    def test_unsupported_platform(self):
        with patch.object(d.sys,"platform","linux"), self.assertRaises(d.Denied):
            d.Darwin(host=self.f,image_sha256=IMG,enabled=True)

    def test_effective_uid_drift(self):
        with patch.object(d,"_owner_uid",return_value=UID+1), self.assertRaises(d.Denied):
            self.start()
        self.copy.assert_not_called()

    def test_all_scope_fields_match(self):
        for k in ("owner","actor","task","project","revision"):
            g,r=arguments()
            r[k]="other"
            with self.subTest(k=k), self.assertRaises(d.Denied): make(g,r)
        g,r=arguments()
        for vals in (["pkg/"],["pkg/demo.py","pkg/b.py"],["pkg/../demo.py"]):
            with self.assertRaises(d.Denied): make(dict(g,paths=vals),r)

    def test_no_commands_or_admin_requests(self):
        g,r=arguments()
        with self.assertRaises(d.Denied): make(dict(g,operations=["install"]),dict(r,operation="install"))
        with self.assertRaises(d.Denied): make(uid=0)
        with self.assertRaises(d.Denied): make(req=dict(r,argv=[]))

    def test_limits_strict_types(self):
        for kw in (dict(memory_bytes=False),dict(vcpus=0),dict(lifetime_s=301),
                   dict(content_sha256="X"*64)):
            with self.subTest(kw=kw), self.assertRaises(d.Denied): make(**kw)

    def test_forged_plan_rejected_by_exact_authority(self):
        with self.assertRaises(d.Denied): self.a.start(replace(self.p,path="other.py"),copy_fd=3)
        self.assertEqual(self.f.apply_count,0)

    def test_no_initial_grant_no_read(self):
        self.f.revoked=True
        with self.assertRaises(d.Denied): self.start()
        self.copy.assert_not_called()

    def test_do_not_resume_unknown_or_changed_copy(self):
        for changes in (dict(copy=replace(COPY,sha256="b"*64)),dict(key="b"*64),
                        dict(uid=True),dict(image="c"*64),dict(boundary="host-process")):
            self.f.edit=lambda x:replace(x,**changes)
            with self.assertRaises(d.Denied): self.start()
        self.assertEqual(self.f.apply_count,0)

    def test_no_ambient_channels(self):
        for key in ("network_interfaces","effective_acls","privileged_devices","shares"):
            self.f.edit=lambda x:replace(x,**{key:("unapproved",)})
            with self.assertRaises(d.Denied): self.start()
        self.assertEqual(self.f.apply_count,0)

    def test_missing_tree_limits_or_stop(self):
        for changes in (dict(flags=d._REQUIRED[:-1]),dict(ram=True),dict(ram=(1<<27)+1),
                        dict(deadline=131),dict(cpu=3),dict(target=d.Target("f"*64,False))):
            self.f.edit=lambda x:replace(x,**changes)
            with self.assertRaises(d.Denied): self.start()
        self.assertEqual(self.f.apply_count,0)

    def test_expired_or_stale(self):
        self.f.t=140
        with self.assertRaises(d.Denied): self.start()
        self.f.t=100
        for changes in (dict(at=99),dict(at=101),dict(nonce="old"),dict(phase="running")):
            self.f.edit=lambda x:replace(x,**changes)
            with self.assertRaises(d.Denied): self.start()

    def test_duplicate_does_not_resume(self):
        self.start()
        with self.assertRaises(d.Denied): self.start()
        self.assertEqual(self.f.apply_count,1)

    def test_uncertain_release_fences_exact_target(self):
        self.f.fail_release=True
        with self.assertRaisesRegex(d.Denied,"start-unknown"): self.start()
        self.assertTrue(self.f.tombstone)
        with self.assertRaises(d.Denied): self.start()
        self.assertEqual(self.f.apply_count,1)

    def test_stop_after_drift_or_withdrawal(self):
        lease=self.start()
        self.f.revoked=True
        with self.assertRaises(d.Denied): self.a.verify(self.p,lease,copy_fd=3)
        self.assertTrue(self.f.tombstone)

    def test_stop_survives_new_client(self):
        l=self.start()
        self.a.stop(self.p,l.target)
        new=d.Darwin(host=self.f,image_sha256=IMG,enabled=True,clock=lambda:100)
        with self.assertRaises(d.Denied): new.start(self.p,copy_fd=3)

    def test_running_manifest_drift(self):
        l=self.start()
        self.copy.return_value=replace(COPY,root=(7,1))
        with self.assertRaises(d.Denied): self.a.verify(self.p,l,copy_fd=3)
        self.assertTrue(self.f.tombstone)

    def test_target_reuse_no_sibling_stop(self):
        l=self.start()
        self.f.target=replace(VM,generation=VM.generation+1)
        with self.assertRaisesRegex(d.Denied,"stop-unknown"): self.a.verify(self.p,l,copy_fd=3)
        self.assertEqual(self.f.stop_count,0)

    def test_stop_receipt_is_not_an_ack(self):
        l=self.start()
        for changes in (dict(copy_released=False),dict(vm_absent=False),dict(descendants_empty=1),
                        dict(tombstoned=False),dict(nonce="old"),dict(at=98),
                        dict(target=replace(VM,generation=4))):
            self.f.end_edit=lambda x:replace(x,**changes)
            with self.assertRaisesRegex(d.Denied,"stop-unknown"): self.a.stop(self.p,l.target)

    def test_stop_does_not_require_expired_grant(self):
        l=self.start()
        self.f.t=150
        self.a.stop(self.p,l.target)
        self.assertTrue(self.f.tombstone)


@unittest.skipUnless(sys.platform=="darwin","requires actual Darwin")
class NativeDisposable(unittest.TestCase):
    def setUp(self):
        if os.getuid()==0 or os.getuid()!=os.geteuid():
            self.skipTest("requires non-elevated owner")
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        os.chmod(self.root,0o700)
        self.file=self.root/"demo.py"
        self.file.write_bytes(DATA)
        os.chmod(self.file,0o600)
        self.fd=os.open(self.root,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
        self.addCleanup(os.close,self.fd)

    def inspect(self):
        return d.inspect_copy(self.fd,"demo.py",os.getuid())

    def test_native_copy_handle_repeatable(self):
        x=self.inspect()
        self.assertEqual(x.sha256,H)
        self.assertEqual(self.inspect(),x)
        self.assertEqual(x.file,(self.file.stat().st_dev,self.file.stat().st_ino))

    def test_native_permissions(self):
        os.chmod(self.file,0o644)
        with self.assertRaises(d.Denied): self.inspect()
        os.chmod(self.file,0o600)
        os.chmod(self.root,0o750)
        with self.assertRaises(d.Denied): self.inspect()

    def test_native_extra_file_rejected(self):
        (self.root/"extra").write_bytes(b"fixture")
        with self.assertRaises(d.Denied): self.inspect()

    def test_native_symlink_rejected(self):
        self.file.unlink()
        self.file.symlink_to("missing-fixture")
        with self.assertRaises(d.Denied): self.inspect()

    def test_native_secondary_hardlink_rejected(self):
        with tempfile.TemporaryDirectory(dir=self.root.parent) as temp:
            os.link(self.file,Path(temp)/"alias")
            with self.assertRaises(d.Denied): self.inspect()

    def test_native_no_broker_is_unsupported(self):
        with self.assertRaises(d.Denied): d.Darwin(image_sha256=IMG,enabled=True)


def check_enrolled_native_fixture(adapter, reopen, plan, frozen_copy_fd):
    """Owner-invoked positive Darwin acceptance. Never auto-discover a host or run by default.

    Supply a fresh paused, opt-in native disposable VM and separately enrolled real broker.
    reopen() must reconnect to that SAME protected durable backend after teardown.
    """
    if sys.platform != "darwin" or type(adapter) is not d.Darwin or not callable(reopen):
        raise d.Denied("unsupported")
    lease=adapter.start(plan,copy_fd=frozen_copy_fd)
    try:
        lease=adapter.verify(plan,lease,copy_fd=frozen_copy_fd)
    finally:
        adapter.stop(plan,lease.target)
    new=reopen()
    if type(new) is not d.Darwin or new is adapter:
        raise AssertionError("fresh adapter required")
    # Read-only verification after reconnect: do NOT attempt another release.
    if new.host.allowed(plan,new.now()) is not False:
        raise AssertionError("durable stop unconfirmed")
    new.stop(plan,lease.target)  # idempotent fence followed by independent stop observation


if __name__=="__main__":
    unittest.main()
