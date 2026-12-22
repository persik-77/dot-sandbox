"""0.7.5: inspect existing broker-owned Windows resources. Never launch a worker."""
from __future__ import annotations

import ctypes as C
import hashlib
import json
import re
import secrets
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import ContextManager, Protocol


class Refused(ValueError):
    """Fixed diagnostic only; no paths, handles or project data."""


def need(ok):
    if not ok:
        raise Refused("windows_trusted_unavailable")


def number(x, low=0, high=2**53-1):
    return type(x) is int and low <= x <= high


def digest(b):
    return hashlib.sha256(b).hexdigest()


def valid_pin(x):
    return type(x) is str and re.fullmatch("[a-f0-9]{64}", x) is not None


def token(x):
    return type(x) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", x) is not None


def relative(x):
    if type(x) is not str or len(x) > 240:
        return False
    parts = x.split("/")
    return len(parts) <= 12 and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", p)
        and ".." not in p and not p.endswith(".")
        and p.upper().split(".")[0] not in (
            "CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(10)),*(f"LPT{i}" for i in range(10))
        ) for p in parts)


def bind(g, r, now):
    ids = ("owner", "actor", "project", "task", "revision")
    need(type(g) is dict and type(r) is dict and set(g) == {*ids,"operations","paths","expires"}
         and set(r) == {*ids,"operation","path"})
    need(all(token(r[k]) for k in ids[:-1]) and valid_pin(r["revision"]))
    need(all(type(g[k]) is str and g[k] == r[k] for k in ids))
    need(number(now) and number(g["expires"], now+1) and type(g["operations"]) is list
         and g["operations"] in (["read"], ["write"]) and r["operation"] == g["operations"][0])
    paths = g["paths"]
    need(type(paths) is list and 0 < len(paths) <= 256 and all(relative(p) for p in paths))
    need(len({p.lower() for p in paths}) == len(paths) and relative(r["path"]) and r["path"] in paths)
    return digest(json.dumps([g,r], sort_keys=True, separators=(",",":"), ensure_ascii=False,
                             allow_nan=False).encode("utf-8"))


@dataclass(frozen=True)
class Caps:
    tree_memory: int
    processes: int
    job_cpu_100ns: int


@dataclass(frozen=True)
class Pin:
    handle: int
    serial: int
    file_index: int


@dataclass(frozen=True)
class Fence:
    binding: str
    nonce: str
    utc: int
    generation: int
    expires: int
    lease_id: str
    owner_sid: str
    chain: tuple[Pin,...]   # private staging root, each directory, final staged file
    job: int
    process: int
    caps: Caps
    evidence: tuple[str,...]


class Broker(Protocol):
    def utc(self) -> int: ...
    def leased(self, binding: str, nonce: str, utc: int, /) -> ContextManager[Fence]:
        """Fresh authenticated existing-task lease; pin, lock and fence to exit. No suppress."""
        ...
    def current(self, fence: Fence, binding: str, now: int, /) -> bool:
        """Independently verify all native containment attestations and durable revocation under fence."""
        ...


def required():
    return ("authenticated-current-single-grant", "durable-revocation-and-stop-ready",
            "whole-tree-watchdog", "no-host-access", "no-network", "no-original-mount",
            "disposable-sanitized-copy", "read-only-or-primary-scope",
            "relative-handle-chain-locked", "limits-live-and-fenced", "dedicated-worker-job")


class Inspector(Protocol):
    def node(self, h: int, /) -> tuple: ...
    def job_info(self, h: int, p: int, /) -> tuple: ...


def inspect_fence(f, key, nonce, now, path, caps, inspector: Inspector):
    need(type(f) is Fence and f.binding == key and f.nonce == nonce and type(f.utc) is int
         and f.utc == now and number(f.expires, now+1) and number(f.generation,1)
         and token(f.lease_id) and type(f.owner_sid) is str and len(f.owner_sid) <= 184
         and re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", f.owner_sid))
    need(f.evidence == required() and type(caps) is Caps and type(f.caps) is Caps and f.caps == caps)
    for c in (f.caps,caps):
        need(number(c.tree_memory,1) and number(c.processes,1,1024) and number(c.job_cpu_100ns,1))
    need(type(f.chain) is tuple and len(f.chain) == len(path.split("/"))+1)
    seen = set()
    for i,pin in enumerate(f.chain):
        need(type(pin) is Pin and number(pin.handle,1) and number(pin.serial,1,2**32-1)
             and number(pin.file_index,1,2**64-1))
        file_id = (pin.serial, pin.file_index)
        need(file_id not in seen and pin.serial == f.chain[0].serial)
        seen.add(file_id)
        serial, idx, attrs, links, owner, allowed = inspector.node(pin.handle)
        need(type(serial) is int and type(idx) is int and file_id == (serial,idx)
             and number(attrs) and not attrs & (0x400|0x40) and bool(attrs & 0x10) == (i < len(f.chain)-1))
        need(i < len(f.chain)-1 or (type(links) is int and links == 1))
        need(owner == f.owner_sid and type(allowed) is tuple and 0 < len(allowed) <= 64
             and owner in allowed and all(s in (owner,"S-1-5-18") for s in allowed))
    need(number(f.job,1) and number(f.process,1) and f.job != f.process)
    flags, mem, count, cpu, member = inspector.job_info(f.job, f.process)
    must = 0x2000 | 0x200 | 0x8 | 0x4   # kill on last close, job memory, active process, job time
    need(member is True and number(flags) and flags & must == must and not flags & (0x800|0x1000)
         and number(mem,1,caps.tree_memory) and number(count,1,caps.processes)
         and number(cpu,1,caps.job_cpu_100ns))


@contextmanager
def readiness(grant, request, caps, *, broker: Broker, enabled=False):
    """Read-only preflight, not a launch token. Caller retains the external stop fence."""
    need(enabled is True and sys.platform == "win32" and broker is not None)
    now = broker.utc()
    key = bind(grant, request, now)
    inspected = Native()
    nonce = secrets.token_hex(24)
    entered = False
    finished = False
    with broker.leased(key, nonce, now) as fence:
        inspect_fence(fence,key,nonce,now,request["path"],caps,inspected)
        current = broker.utc()
        need(number(current, now) and current < min(fence.expires,grant["expires"])
             and bind(grant,request,current) == key and broker.current(fence,key,current) is True)
        entered = True
        yield key
        finished = True
    need(entered and finished)


class Native:
    """Read-only inspection of borrowed, non-inheritable handles. No host paths."""
    def __init__(self):
        need(sys.platform == "win32")
        self.k = C.WinDLL("kernel32", use_last_error=True)
        self.a = C.WinDLL("advapi32", use_last_error=True)

    @staticmethod
    def ptr(x):
        return C.c_void_p(x)

    def sid(self,p):
        out = C.c_void_p()
        need(bool(p) and self.a.IsValidSid(self.ptr(p)))
        need(self.a.ConvertSidToStringSidW(self.ptr(p), C.byref(out)) and out.value)
        try:
            return C.wstring_at(out.value)
        finally:
            self.k.LocalFree(out)

    def acl(self,h):
        owner,dacl,sd = C.c_void_p(),C.c_void_p(),C.c_void_p()
        need(self.a.GetSecurityInfo(self.ptr(h),1,0x5,C.byref(owner),None,C.byref(dacl),None,C.byref(sd)) == 0)
        try:
            need(sd.value and self.a.IsValidSecurityDescriptor(sd) and owner.value and dacl.value
                 and self.a.IsValidAcl(dacl))
            head = C.string_at(dacl.value,8)
            size = int.from_bytes(head[2:4],"little")
            n = int.from_bytes(head[4:6],"little")
            need(8 <= size <= 65535 and 0 < n <= 64)
            allowed = []
            for i in range(n):
                address = C.c_void_p()
                need(self.a.GetAce(dacl,i,C.byref(address)) and address.value)
                pos = address.value-dacl.value
                need(8 <= pos <= size-8)
                raw = C.string_at(address.value,8)
                extent = int.from_bytes(raw[2:4],"little")
                # Only standard ACCESS_ALLOWED; reject DENY/conditional/object/inherit-only.
                need(raw[0] == 0 and not raw[1] & 8 and 16 <= extent <= size-pos)
                sid = address.value+8
                nsub = C.c_ubyte.from_address(sid+1).value
                need(8+4*nsub <= extent-8)
                allowed.append(self.sid(sid))
            return self.sid(owner.value),tuple(allowed)
        finally:
            self.k.LocalFree(sd)

    def node(self,h):
        # BY_HANDLE_FILE_INFORMATION: 13 DWORDs including three FILETIMEs.
        fields = (C.c_uint32*13)()
        need(self.k.GetFileType(self.ptr(h)) == 1 and self.k.GetFileInformationByHandle(self.ptr(h),C.byref(fields)))
        owner,allowed = self.acl(h)
        return fields[7],(fields[11]<<32)|fields[12],fields[0],fields[10],owner,allowed

    def job_info(self,h,p):
        class Basic(C.Structure):
            _fields_ = [("proc_time",C.c_int64),("job_time",C.c_int64),("flags",C.c_uint32),
                        ("min_ws",C.c_size_t),("max_ws",C.c_size_t),("active",C.c_uint32),
                        ("affinity",C.c_size_t),("priority",C.c_uint32),("scheduler",C.c_uint32)]
        class Extended(C.Structure):
            _fields_ = [("basic",Basic),("io",C.c_uint64*6),("proc_mem",C.c_size_t),
                        ("job_mem",C.c_size_t),("peak_proc",C.c_size_t),("peak_job",C.c_size_t)]
        ext = Extended()
        size = C.c_uint32()
        member = C.c_int()
        need(self.k.IsProcessInJob(self.ptr(p),self.ptr(h),C.byref(member))
             and self.k.QueryInformationJobObject(self.ptr(h),9,C.byref(ext),C.sizeof(ext),C.byref(size))
             and size.value == C.sizeof(ext))
        return ext.basic.flags, ext.job_mem, ext.basic.active, ext.basic.job_time, member.value == 1
