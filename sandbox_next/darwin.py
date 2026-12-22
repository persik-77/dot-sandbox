"""0.7.5: opt-in admission and teardown for a broker-owned disposable Darwin VM.

No command runner, process-by-PID stop, autostart, fallback or implicit broker.
The caller is the trusted owner control plane, never the project or worker.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from typing import Protocol


class Denied(RuntimeError):
    """Fixed diagnostic only; do not log source or broker responses."""


def need(v, reason):
    if not v:
        raise Denied(reason)


def number(n, lo, hi):
    return type(n) is int and lo <= n <= hi


def bounded_utc(n):
    return number(n, 0, 253402300799)


def token(v):
    return type(v) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", v) is not None


def pin(v):
    return type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) is not None


def sha(b):
    return hashlib.sha256(b).hexdigest()


def canonical(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def components(path):
    need(type(path) is str and 0 < len(path) <= 200 and path.endswith(".py"), "path")
    parts = path.split("/")
    need(len(parts) <= 12 and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", x)
         and ".." not in x and not x.endswith(".") and x.casefold() not in
         {"credentials", "secrets", "__pycache__", "node_modules"} for x in parts), "path")
    return parts


@dataclass(frozen=True)
class Plan:
    key: str
    run: str
    uid: int
    path: str
    content: str
    memory: int
    cpus: int
    lifetime: int
    expires: int


def plan(grant, request, *, run, uid, content_sha256, memory_bytes, vcpus, lifetime_s):
    ids = ("owner", "actor", "project", "task", "revision")
    need(type(grant) is dict and set(grant) == set(ids) | {"expires","operations","paths"}
         and type(request) is dict and set(request) == set(ids) | {"operation","path"}, "contract")
    need(all(token(request[k]) and type(grant[k]) is str and grant[k] == request[k]
             for k in ids), "identity")
    p, op = request["path"], request["operation"]
    components(p)
    need(type(op) is str and op in ("source_digest","syntax_check") and
         type(grant["operations"]) is list and grant["operations"] == [op] and
         type(grant["paths"]) is list and grant["paths"] == [p], "scope")
    need(token(run) and number(uid, 1, 2**31-1) and bounded_utc(grant["expires"])
         and pin(content_sha256) and number(memory_bytes, 1, 2**31) and
         number(vcpus, 1, 4) and number(lifetime_s, 1, 300), "limits")
    key = sha(canonical(["darwin075/1",grant,request,run,uid,content_sha256,
                         memory_bytes,vcpus,lifetime_s]))
    return Plan(key,run,uid,p,content_sha256,memory_bytes,vcpus,lifetime_s,grant["expires"])


@dataclass(frozen=True)
class Copy:
    root: tuple[int, int]
    file: tuple[int, int]
    sha256: str


def _node(s):
    return (s.st_dev, s.st_ino)


def _identity(s):
    return (_node(s), s.st_mode, s.st_uid, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def inspect_copy(root_fd, path, uid):
    """Read one opened, broker-frozen disposable copy; no absolute or ambient path access.

    Checks owner, mode, exact directory shape, same device, no symlinks or extra links,
    stable opened node and bounded content. ACL and effective guest mounts are separate.
    """
    parts = components(path)
    need(number(root_fd, 0, 2**31-1) and number(uid, 1, 2**31-1), "copy-handle")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(".", flags | os.O_DIRECTORY, dir_fd=root_fd)
        try:
            root = os.fstat(fd)
            for i, part in enumerate(parts):
                dr = os.fstat(fd)
                need(stat.S_ISDIR(dr.st_mode) and dr.st_dev == root.st_dev and
                     dr.st_uid == uid and stat.S_IMODE(dr.st_mode) == 0o700, "directory-permissions")
                # Stop enumerating at two; a large/unexpected fixture cannot exhaust memory.
                with os.scandir(fd) as entries:
                    first = next(entries, None)
                    need(first is not None and first.name == part and next(entries,None) is None,
                         "copy-inventory")
                child = os.open(part, flags | (os.O_DIRECTORY if i < len(parts)-1 else 0), dir_fd=fd)
                os.close(fd)
                fd = child
            st = os.fstat(fd)
            need(stat.S_ISREG(st.st_mode) and st.st_dev == root.st_dev and st.st_uid == uid
                 and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1
                 and 0 <= st.st_size <= 1024*1024, "file-permissions")
            h = hashlib.sha256()
            remaining = st.st_size
            while remaining:
                chunk = os.read(fd,min(65536,remaining))
                need(bool(chunk), "copy-changed")
                h.update(chunk)
                remaining -= len(chunk)
            need(not os.read(fd,1) and _identity(os.fstat(fd)) == _identity(st), "copy-changed")
            return Copy(_node(root),_node(st),h.hexdigest())
        finally:
            os.close(fd)
    except (OSError, NotImplementedError, AttributeError):
        raise Denied("copy-unavailable") from None


@dataclass(frozen=True)
class Target:
    # Broker-issued stable VM incarnation; never a host PID, name or project path.
    vm: str
    generation: int


def target_valid(t):
    return type(t) is Target and pin(t.vm) and number(t.generation,1,2**63-1)


@dataclass(frozen=True)
class Sample:
    key: str
    nonce: str
    at: int
    target: Target
    phase: str
    copy: Copy
    image: str
    uid: int
    boundary: str
    cpu: int
    ram: int
    deadline: int
    shares: tuple
    network_interfaces: tuple
    effective_acls: tuple
    privileged_devices: tuple
    flags: tuple


_REQUIRED = ("dedicated-vm","frozen-copy","no-original-access","nonprivileged-guest",
             "all-descendants-confined","whole-tree-memory-cap","watchdog-armed",
             "restart-safe-owner-stop","single-use-grant","guest-fs-read-only")


@dataclass(frozen=True)
class Stopped:
    key: str
    nonce: str
    target: Target
    at: int
    tombstoned: bool
    vm_absent: bool
    descendants_empty: bool
    copy_released: bool


class Host(Protocol):
    """Privileged in trust, not in OS uid. Supplied only by an authenticated owner.

    Samples and inspection FDs come from independent host measurements, not guest
    flags or request metadata. deny unavailable facts. Reserve/revoke are durable.
    """
    def allowed(self, plan: Plan, now: int) -> bool: ...
    def snapshot(self, plan: Plan, nonce: str) -> Sample: ...
    def resume_once(self, plan: Plan, expected: Sample) -> bool:
        """CAS all evidence and live grant, durably consume once, release exact suspended VM."""
        ...
    def fence_stop(self, plan: Plan, target: Target) -> bool:
        """Verify control-plane authority and allocation; persist fence first, then stop only it."""
        ...
    def inspect_stop(self, plan: Plan, target: Target, nonce: str) -> Stopped: ...


@dataclass(frozen=True)
class Lease:
    key: str
    target: Target
    copy: Copy
    deadline: int
    at: int


def _owner_uid():
    need(sys.platform == "darwin", "unsupported")
    u = os.getuid()
    need(number(u,1,2**31-1) and os.geteuid() == u and os.getgid() == os.getegid(),
         "non-owner-context")
    return u


class Darwin:
    def __init__(self, *, host: Host | None = None, image_sha256=None, enabled=False,
                 clock=lambda: int(time.time())):
        need(enabled is True and sys.platform == "darwin" and host is not None and pin(image_sha256)
             and callable(clock), "unsupported")
        self.uid = _owner_uid()
        self.host, self.image, self.clock = host, image_sha256, clock

    def now(self):
        t = self.clock()
        need(bounded_utc(t), "clock")
        return t

    def sample(self, p, phase, local):
        n = self.now()
        need(type(p) is Plan and p.uid == self.uid == _owner_uid() and bounded_utc(p.expires) and n < p.expires
             and self.host.allowed(p,n) is True, "not-authorized")
        salt = secrets.token_hex(24)
        s = self.host.snapshot(p,salt)
        t = self.now()
        need(type(s) is Sample and s.key == p.key and s.nonce == salt and s.phase == phase
             and bounded_utc(s.at) and n <= s.at <= t < p.expires and t-n <= 2, "stale-evidence")
        need(target_valid(s.target) and type(local) is Copy and s.copy == local and
             local.sha256 == p.content and s.image == self.image and
             type(s.uid) is int and s.uid == p.uid and s.boundary == "dedicated-darwin-vm",
             "isolation")
        need(number(s.ram,1,p.memory) and number(s.cpu,1,p.cpus) and bounded_utc(s.deadline)
             and t < s.deadline <= min(t+p.lifetime,p.expires), "unenforced-limits")
        need(all(type(v) is tuple and not v for v in
                 (s.shares,s.network_interfaces,s.effective_acls,s.privileged_devices))
             and type(s.flags) is tuple and s.flags == _REQUIRED, "controls")
        need(self.host.allowed(p,t) is True, "revoked")
        return s

    def _do_stop(self,p,target):
        need(type(p) is Plan and p.uid == self.uid == _owner_uid() and target_valid(target), "stop-binding")
        need(self.host.fence_stop(p,target) is True, "stop-unknown")
        n = self.now()
        nonce = secrets.token_hex(24)
        r = self.host.inspect_stop(p,target,nonce)
        t = self.now()
        need(type(r) is Stopped and r.key == p.key and r.nonce == nonce and
             target_valid(r.target) and r.target == target and bounded_utc(r.at) and n <= r.at <= t
             and t-n <= 2 and all(x is True for x in (r.tombstoned,r.vm_absent,
             r.descendants_empty,r.copy_released)), "stop-unknown")

    def start(self,p,*,copy_fd):
        target = None
        try:
            need(type(p) is Plan and p.uid == self.uid == _owner_uid() and self.host.allowed(p,self.now()) is True, "not-authorized")
            local = inspect_copy(copy_fd,p.path,p.uid)
            s = self.sample(p,"paused",local)
            target = s.target
            need(self.host.resume_once(p,s) is True, "start-unknown")
            current = self.sample(p,"running",local)
            need(current.target == target and current.deadline == s.deadline and
                 current.at >= s.at, "incarnation-changed")
            return Lease(p.key,target,local,s.deadline,current.at)
        except Exception as err:
            if target is not None:
                self.stop(p,target)
            if isinstance(err,Denied):
                raise
            raise Denied("start-unknown") from None

    def verify(self,p,lease,*,copy_fd):
        need(type(p) is Plan and type(lease) is Lease and lease.key == p.key
             and target_valid(lease.target), "lease")
        try:
            cur = self.sample(p,"running",inspect_copy(copy_fd,p.path,p.uid))
            need(cur.target == lease.target and cur.copy == lease.copy and cur.deadline == lease.deadline
                 and cur.at >= lease.at, "lease-drift")
            return Lease(p.key,cur.target,cur.copy,cur.deadline,cur.at)
        except Exception as err:
            self.stop(p,lease.target)
            if isinstance(err,Denied):
                raise
            raise Denied("monitor-unknown") from None

    def stop(self,p,target):
        try:
            self._do_stop(p,target)
        except Denied:
            raise
        except Exception:
            raise Denied("stop-unknown") from None
