"""Portable policy tests plus Windows-only disposable integration fixtures."""
import ctypes as C
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from sandbox_next import windows as w


class Samples:
    def __init__(self):
        self.sid = "S-1-5-21-1-2-3-1001"
        self.nodes = {11:(42,1,16,1,self.sid,(self.sid,)),
                      12:(42,2,16,1,self.sid,(self.sid,"S-1-5-18")),
                      13:(42,3,128,1,self.sid,(self.sid,))}
        self.j = (0x220c, 4096, 2, 10000, True)

    def node(self, h):
        return self.nodes[h]

    def job_info(self, h, p):
        return self.j


class Broker:
    def __init__(self, case):
        self.case = case
        self.s = 10
        self.good = True
        self.closed = False

    def utc(self):
        return self.s

    @contextmanager
    def leased(self,k,n,t):
        try:
            yield replace(self.case.f,binding=k,nonce=n,utc=t)
        finally:
            self.closed = True

    def current(self,f,k,t):
        return self.good


class Portable(unittest.TestCase):
    def setUp(self):
        self.i = Samples()
        self.c = w.Caps(4096,2,10000)
        self.req = dict(owner="o",actor="a",project="p",task="t",revision="a"*64,
                        operation="write",path="src/file.py")
        self.g = {k:self.req[k] for k in ("owner","actor","project","task","revision")}
        self.g.update(operations=["write"],paths=["src/file.py"],expires=99)
        self.key = w.bind(self.g,self.req,10)
        self.f = w.Fence(self.key,"nonce",10,1,90,"lease",self.i.sid,
                         tuple(w.Pin(10+n,42,n) for n in (1,2,3)),81,82,self.c,w.required())

    def check(self, f=None):
        w.inspect_fence(f or self.f,self.key,"nonce",10,self.req["path"],self.c,self.i)

    def test_exact_native_sample_shape(self):
        self.check()

    def test_canonical_pin(self):
        self.assertEqual(self.key,w.bind(dict(reversed(list(self.g.items()))),self.req,10))
        self.assertNotEqual(self.key,w.bind(dict(self.g,expires=100),self.req,10))

    def test_missing_and_expired_identity(self):
        for g in ({}, dict(self.g,actor="b"), dict(self.g,expires=10), dict(self.g,expires=True)):
            with self.subTest(g=g), self.assertRaises(w.Refused):
                w.bind(g,self.req,10)

    def test_relative_nt_names_only(self):
        for name in ("con.py","a/LPT1.txt","dir./z","a//z","/a","d:c","a\\b","x:y","aux","..","x/.."):
            with self.subTest(name=name), self.assertRaises(w.Refused):
                w.bind(dict(self.g,paths=[name]),dict(self.req,path=name),10)

    def test_case_alias_and_missing_grant(self):
        for g in (dict(self.g,paths=["src/file.py","Src/file.py"]),dict(self.g,operations=["read"])):
            with self.assertRaises(w.Refused):
                w.bind(g,self.req,10)

    def test_reparse_ancestors_and_leaf(self):
        for h in (11,12,13):
            old=self.i.nodes[h]
            self.i.nodes[h]=(*old[:2],old[2]|0x400,*old[3:])
            with self.assertRaises(w.Refused): self.check()
            self.i.nodes[h]=old

    def test_reject_foreign_owner_and_foreign_ace(self):
        node=self.i.nodes[12]
        for end in (("other",(self.i.sid,)),(self.i.sid,("S-1-1-0",self.i.sid)),(self.i.sid,())):
            self.i.nodes[12]=(*node[:4],*end)
            with self.assertRaises(w.Refused): self.check()

    def test_uid_per_component_and_volume(self):
        for i in (0,1,2):
            for bad in (replace(self.f.chain[i],serial=21),replace(self.f.chain[i],file_index=45)):
                with self.assertRaises(w.Refused):
                    self.check(replace(self.f,chain=self.f.chain[:i]+(bad,)+self.f.chain[i+1:]))

    def test_handle_alias_and_missing_component(self):
        for chain in (self.f.chain[:-1],(self.f.chain[0],self.f.chain[0],self.f.chain[2])):
            with self.assertRaises(w.Refused): self.check(replace(self.f,chain=chain))

    def test_file_leaf_not_directory_or_multilink(self):
        node=self.i.nodes[13]
        for attrs,n in ((16,1),(128,2),(64,1)):
            self.i.nodes[13]=(*node[:2],attrs,n,*node[4:])
            with self.assertRaises(w.Refused): self.check()

    def test_no_spoofed_epoch_nonce_or_grant(self):
        for change in (dict(utc=11),dict(expires=10),dict(generation=0),dict(binding="other"),dict(nonce="old")):
            with self.assertRaises(w.Refused): self.check(replace(self.f,**change))

    def test_no_absent_isolation_or_revocation(self):
        for idx in range(len(self.f.evidence)):
            with self.assertRaises(w.Refused):
                self.check(replace(self.f,evidence=self.f.evidence[:idx]+self.f.evidence[idx+1:]))

    def test_reject_breakaway_and_unset_job_bits(self):
        for mask in (0x800,0x1000,0x2000,0x200,8,4):
            self.i.j=(0x220c ^ mask,*self.i.j[1:])
            with self.assertRaises(w.Refused): self.check()

    def test_real_effective_job_limits_required(self):
        for index,bad in ((1,0),(1,4097),(2,3),(3,10001),(4,False),(4,1)):
            j=list(Samples().j)
            j[index]=bad
            self.i.j=tuple(j)
            with self.assertRaises(w.Refused): self.check()

    def test_default_and_nonwindows_denied_before_broker(self):
        with self.assertRaises(w.Refused):
            with w.readiness(self.g,self.req,self.c,broker=None): self.fail()
        with patch.object(w.sys,"platform","linux"), self.assertRaises(w.Refused):
            with w.readiness(self.g,self.req,self.c,broker=Broker(self),enabled=True): self.fail()

    def test_held_lease_and_revocation(self):
        for good in (True,False,None,1):
            b=Broker(self)
            b.good=good
            with patch.object(w.sys,"platform","win32"),patch.object(w,"Native",return_value=self.i):
                if good is True:
                    with w.readiness(self.g,self.req,self.c,broker=b,enabled=True) as key:
                        self.assertEqual(key,self.key)
                        self.assertFalse(b.closed)
                else:
                    with self.assertRaises(w.Refused):
                        with w.readiness(self.g,self.req,self.c,broker=b,enabled=True): self.fail()
            self.assertTrue(b.closed)


@unittest.skipUnless(sys.platform=="win32","native Windows required")
class NativeDisposable(unittest.TestCase):
    """No elevation, install scripts, scheduled tasks, accounts, browser or service."""
    def setUp(self):
        self.n=w.Native()
        self.k,self.a=self.n.k,self.n.a
        self.k.CreateFileW.restype=C.c_void_p
        self.k.CreateJobObjectW.restype=C.c_void_p
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        token=C.c_void_p()
        self.assertTrue(self.a.OpenProcessToken(C.c_void_p(-1),8,C.byref(token)))
        try:
            size=C.c_uint32()
            self.a.GetTokenInformation(token,1,None,0,C.byref(size))
            self.assertTrue(0<size.value<=65536)
            buf=C.create_string_buffer(size.value)
            self.assertTrue(self.a.GetTokenInformation(token,1,buf,size,C.byref(size)))
            self.sid=self.n.sid(C.c_void_p.from_buffer(buf).value)
        finally:
            self.k.CloseHandle(token)
        self.sd=C.c_void_p()
        sddl="O:"+self.sid+"D:P(A;;FA;;;"+self.sid+")(A;;FA;;;SY)"
        self.assertTrue(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            C.c_wchar_p(sddl),1,C.byref(self.sd),None))
        self.addCleanup(self.k.LocalFree,self.sd)

    def file(self,name,raw):
        import msvcrt
        class SA(C.Structure):
            _fields_=[("length",C.c_uint32),("sd",C.c_void_p),("inherit",C.c_int)]
        sa=SA(C.sizeof(SA),self.sd,0)
        h=self.k.CreateFileW(C.c_wchar_p(str(self.root/name)),C.c_uint32(0xc0020000),
                             0,C.byref(sa),1,0x00200080,None)
        self.assertNotIn(h,(None,C.c_void_p(-1).value))
        try:
            serial,idx,attrs,links,owner,allow=self.n.node(h)
            self.assertTrue(serial and idx and not attrs & 0x400)
            self.assertEqual((links,owner),(1,self.sid))
            self.assertEqual(set(allow),{self.sid,"S-1-5-18"})
            fd=msvcrt.open_osfhandle(h,os.O_BINARY|os.O_RDWR)
            h=None
            with os.fdopen(fd,"wb") as target:
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
        finally:
            if h is not None: self.k.CloseHandle(C.c_void_p(h))

    def test_native_disposable_install_and_rollback(self):
        self.file("installed",b"old")
        self.file("staged",b"new")
        before=(self.root/"installed").read_bytes()
        os.replace(self.root/"staged",self.root/"installed")
        self.assertEqual((self.root/"installed").read_bytes(),b"new")
        self.file("restore",before)
        os.replace(self.root/"restore",self.root/"installed")
        self.assertEqual((self.root/"installed").read_bytes(),before)

    def test_native_disposable_precommit_interruption(self):
        self.file("installed",b"preserved")
        self.file("incomplete",b"incomplete")
        (self.root/"incomplete").unlink()
        self.assertEqual((self.root/"installed").read_bytes(),b"preserved")

    def test_native_empty_job_is_not_membership(self):
        job=self.k.CreateJobObjectW(None,None)
        self.assertTrue(job)
        try:
            flags,mem,n,cpu,member=self.n.job_info(job,C.c_void_p(-1).value)
            self.assertFalse(member)
            self.assertEqual((flags & 0x220c,mem,n,cpu),(0,0,0,0))
        finally:
            self.k.CloseHandle(C.c_void_p(job))


if __name__=="__main__":
    unittest.main()
