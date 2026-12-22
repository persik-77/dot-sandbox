"""Offline owner-side isolation policy and verifier. This module never starts a worker."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import secrets
from typing import Protocol


class Denied(ValueError):
    """Fixed-category refusal; no paths, credentials or probe payloads in the error."""


def need(ok, category):
    if not ok:
        raise Denied(category)


def uint(n, *, minimum=0, maximum=(1 << 63) - 1):
    return type(n) is int and minimum <= n <= maximum


def ident(s):
    return type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", s) is not None


def digest(s):
    return type(s) is str and re.fullmatch(r"[0-9a-f]{64}", s) is not None


def sha(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def path(s):
    need(type(s) is str and 0 < len(s) <= 200, "path")
    parts = s.split("/")
    need(len(parts) <= 24 and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", p)
                                  and not p.endswith(".") for p in parts), "path")
    blocked = {"credentials", "secrets", "passwd", "shadow", "authorized_keys", "id_rsa",
               "id_ed25519", "docker.sock", "containerd.sock", "podman.sock"}
    need(not any(p.casefold() in blocked or p.casefold().endswith((".pem", ".key", ".pfx", ".p12"))
                 for p in parts), "protected-path")
    return s


@dataclass(frozen=True)
class Node:
    device: int
    inode: int


def node(n):
    return type(n) is Node and uint(n.device, minimum=1) and uint(n.inode, minimum=1)


@dataclass(frozen=True)
class Selected:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Plan:
    identity: tuple[str, ...]
    operation: str
    path: str
    run: str
    selected: tuple[Selected, ...]
    original: Node
    runtime: Node
    image: str
    filter: str
    host_uid: int
    host_gid: int
    pipes: tuple[int, int, int]


_KEYS = ("owner", "actor", "project", "task", "revision")
_NAMESPACES = ("cgroup", "ipc", "mnt", "net", "pid", "time", "user", "uts")


def build_policy(request, selected, *, run, original, runtime, image_sha256,
                 seccomp_sha256, host_uid, host_gid, pipes):
    """Owner-only pins. selected must describe the approved sanitized bytes, not a repo manifest."""
    need(type(request) is dict and set(request) == set(_KEYS) | {"operation", "path"}, "request")
    ids = tuple(request[k] for k in _KEYS)
    need(all(ident(s) for s in ids) and ident(request["operation"]) and ident(run), "identity")
    p = path(request["path"])
    need(node(original) and node(runtime) and original.device != runtime.device, "roots")
    need(digest(image_sha256) and digest(seccomp_sha256), "pins")
    need(uint(host_uid, minimum=1, maximum=2**32-2) and
         uint(host_gid, minimum=1, maximum=2**32-2), "worker-credentials")
    need(type(pipes) is tuple and len(pipes) == 3 and all(uint(i, minimum=1) for i in pipes)
         and len(set(pipes)) == 3, "broker-pipes")
    need(type(selected) is tuple and 0 < len(selected) <= 512, "manifest")
    for f in selected:
        need(type(f) is Selected and uint(f.size, maximum=4 << 20) and digest(f.sha256), "manifest")
        path(f.path)
    names = {f.path for f in selected}
    parents = {"/".join(f.path.split("/")[:n]) for f in selected for n in range(1, f.path.count("/")+1)}
    need(len(names) == len(selected) and not names.intersection(parents) and
         len({s.casefold() for s in names | parents}) == len(names | parents) and
         sum(f.size for f in selected) <= 32 << 20 and p in names, "manifest")
    return Plan(ids, request["operation"], p, run, tuple(sorted(selected, key=lambda x: x.path)),
                original, runtime, image_sha256, seccomp_sha256, host_uid, host_gid, pipes)


@dataclass(frozen=True)
class Layout:
    """Declarative requirements, not flags proving a successful launch."""
    namespaces: tuple[str, ...]
    allowed_mounts: tuple[tuple[str, tuple[str, ...]], ...]
    copy_mode: int
    directory_mode: int
    file_mode: int
    uid_map: tuple[int, int, int]
    gid_map: tuple[int, int, int]
    capabilities: tuple[int, ...]
    image_sha256: str
    seccomp_sha256: str
    stdio_pipe_inodes: tuple[int, ...]


def worker_layout(p: Plan) -> Layout:
    """Read-only contract for a separately approved local, unprivileged worker provider."""
    need(type(p) is Plan, "policy")
    return Layout(_NAMESPACES,
                  (("/", ("ro", "nosuid", "nodev")), ("/work", ("rw", "nodev", "nosuid", "noexec"))),
                  0o700, 0o700, 0o600, (1000, p.host_uid, 1), (1000, p.host_gid, 1),
                  (0,)*5, p.image, p.filter, p.pipes)


def plan_sha(plan):
    return sha(canonical([plan.identity, plan.operation, plan.path, plan.run,
                          [[f.path, f.size, f.sha256] for f in plan.selected],
                          [plan.original.device, plan.original.inode],
                          [plan.runtime.device, plan.runtime.inode],
                          plan.image, plan.filter, plan.host_uid, plan.host_gid, plan.pipes]))


@dataclass(frozen=True)
class Member:
    name: str
    kind: str
    data: bytes


def stage_inputs(plan: Plan, members: tuple[Member, ...]):
    """Logical import only: no archive parser or extraction. Return immutable authorized file bytes."""
    need(type(plan) is Plan and type(members) is tuple and len(members) == len(plan.selected), "import")
    expected = {f.path: f for f in plan.selected}
    found = {}
    for m in members:
        need(type(m) is Member and m.kind == "regular" and type(m.data) is bytes, "import-kind")
        name = path(m.name)
        f = expected.get(name)
        need(f is not None and name not in found and len(m.data) == f.size and sha(m.data) == f.sha256,
             "import-content")
        found[name] = m.data
    return tuple((f.path, found[f.path]) for f in plan.selected)


@dataclass(frozen=True)
class Mount:
    mount_id: int
    parent: int
    target: str
    root: Node
    fstype: str
    flags: tuple[str, ...]
    propagation: str


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    node: Node
    links: int
    mode: int
    size: int
    sha256: str


@dataclass(frozen=True)
class Proc:
    # pid and start ticks from the host, not from inside the worker.
    pid: int
    start: int
    namespaces: tuple[tuple[str, int], ...]
    uid_map: tuple[tuple[int, int, int], ...]
    gid_map: tuple[tuple[int, int, int], ...]
    uids: tuple[int, ...]
    gids: tuple[int, ...]
    groups: tuple[int, ...]
    caps: tuple[int, ...]       # inherited/permitted/effective/bounding/ambient
    no_new_privs: int
    seccomp_mode: int
    filter_sha256: str         # attested installed effective filter, not an argv flag
    env: tuple[tuple[str, str], ...]
    fds: tuple[tuple[int, str, int], ...]  # Quiescent: three broker pipe handles only.
    root: Node
    cwd: Node


@dataclass(frozen=True)
class Observation:
    run: str
    nonce: str
    observed: int
    epoch: int                 # isolation topology generation; file content changes do not increment it
    copy_lease: tuple[str, Node]  # independent allocator record: run and its exclusive fresh tmpfs root
    copy_access: tuple[int, int, int]  # host stat owner, group, permissions on copy root
    host_ns: tuple[tuple[str, int], ...]
    leader: tuple[int, int]
    processes: tuple[Proc, ...]
    mounts: tuple[Mount, ...]  # all mounts reachable by these processes
    runtime_image: str
    original: Node
    original_entries: tuple[Entry, ...]
    copy_entries: tuple[Entry, ...]


class Authority(Protocol):
    def current(self, plan: Plan, utc: int, /) -> dict | None:
        """Owner-side, restart-safe live authorization for the entire exact plan, including source pins.

        Return None on revocation, unapproved sanitized manifest, or missing run allocation.
        Never read a project-local grant or reuse a cached snapshot.
        """
        ...


class Probe(Protocol):
    def sample(self, run: str, nonce: str, /) -> Observation:
        """Fresh, authenticated, quiescent owner observation bound to a pinned run handle.

        Enumerate the *entire* process tree and reachable mounts (including locked child
        namespaces), mapping host IDs to measured namespace IDs. Attest installed filter,
        immutable sanitized image, exclusive fresh allocator root, stable topology epoch,
        matching opened inodes and file hashes. Fail if incomplete, unverifiable or racing.
        Never deserialize worker assertions into this interface. Collect outside the worker.
        """
        ...


@dataclass(frozen=True)
class Binding:
    plan_sha256: str
    grant_sha256: str
    leader: tuple[int, int]
    epoch: int
    ns: tuple[tuple[str, int], ...]
    mounts: tuple[Mount, ...]
    seen: int


def grant_hash(p, a, now):
    need(uint(now), "clock")
    g = a.current(p, now)
    need(type(g) is dict and set(g) == set(_KEYS) | {"expires", "operations", "paths"}, "grant")
    need(tuple(g[k] for k in _KEYS) == p.identity and uint(g["expires"]) and now < g["expires"], "grant")
    ops, paths = g["operations"], g["paths"]
    need(type(ops) is list and 0 < len(ops) <= 128 and all(ident(v) for v in ops)
         and len(set(ops)) == len(ops) and p.operation in ops, "operation")
    need(type(paths) is list and 0 < len(paths) <= 512, "scope")
    for s in paths:
        need(type(s) is str, "scope")
        path(s[:-1] if s.endswith("/") else s)
    need(len(set(paths)) == len(paths) and all(any(
        f.path == s or (s.endswith("/") and f.path.startswith(s)) for s in paths) for f in p.selected), "scope")
    return sha(canonical(g))


def namespaces(rows):
    need(type(rows) is tuple and len(rows) == len(_NAMESPACES), "namespaces")
    need(all(type(r) is tuple and len(r) == 2 and type(r[0]) is str and uint(r[1], minimum=1)
             for r in rows), "namespaces")
    ns = dict(rows)
    need(set(ns) == set(_NAMESPACES), "namespaces")
    return ns


def mounts_for(p, rows):
    need(type(rows) is tuple and len(rows) == 2 and all(type(m) is Mount for m in rows), "mounts")
    by = {m.target: m for m in rows}
    need(set(by) == {"/", "/work"}, "mounts")
    root, work = by["/"], by["/work"]
    for m in rows:
        need(uint(m.mount_id, minimum=1) and uint(m.parent) and node(m.root) and
             m.propagation == "private" and type(m.flags) is tuple and
             all(type(f) is str for f in m.flags) and len(set(m.flags)) == len(m.flags), "mount")
    need(root.mount_id != work.mount_id and root.parent not in (root.mount_id, work.mount_id)
         and work.parent == root.mount_id and root.fstype in ("erofs", "squashfs")
         and root.root == p.runtime and set(root.flags) == {"ro", "nosuid", "nodev"}, "runtime-mount")
    need(work.fstype == "tmpfs" and len({work.root.device, p.original.device, p.runtime.device}) == 3 and
         set(work.flags) == {"rw", "nodev", "nosuid", "noexec"}, "copy-mount")
    return root, work


def inventory(rows, root, selected, *, copied, initial):
    need(type(rows) is tuple and len(rows) <= 8192, "inventory")
    files = {f.path: f for f in selected}
    dirs = {"/".join(s.split("/")[:n]) for s in files for n in range(1, s.count("/")+1)}
    seen, nodes, total = set(), {root}, 0
    for e in rows:
        need(type(e) is Entry, "entry")
        name = path(e.path)
        need(node(e.node) and e.node.device == root.device and e.node not in nodes and name not in seen
             and uint(e.mode, maximum=0o777) and uint(e.links, minimum=1)
             and uint(e.size, maximum=4 << 20), "entry")
        nodes.add(e.node)
        seen.add(name)
        if name in dirs:
            need(e.kind == "directory" and e.size == 0 and e.sha256 == "" and
                 (not copied or e.mode == 0o700), "directory")
        else:
            f = files.get(name)
            need(f is not None and e.kind == "regular" and e.links == 1 and digest(e.sha256) and
                 (not copied or e.mode == 0o600), "file")
            if not copied or initial:
                need((e.size, e.sha256) == (f.size, f.sha256), "content")
            total += e.size
    need(seen == set(files) | dirs and total <= 32 << 20, "inventory")


def zeroes(vals, n):
    return type(vals) is tuple and len(vals) == n and all(type(v) is int and v == 0 for v in vals)


def numeric_sequence(seq, expected):
    return type(seq) is tuple and len(seq) == len(expected) and all(type(x) is int for x in seq) and seq == expected


def observation(p, s, nonce, now, initial):
    need(type(s) is Observation and s.run == p.run and s.nonce == nonce and
         uint(s.observed) and 0 <= now-s.observed <= 2 and uint(s.epoch), "freshness")
    need(type(s.leader) is tuple and len(s.leader) == 2 and all(uint(i, minimum=1) for i in s.leader),
         "leader")
    host = namespaces(s.host_ns)
    need(node(s.original) and s.original == p.original and s.runtime_image == p.image, "source")
    root, work = mounts_for(p, s.mounts)
    need(type(s.copy_lease) is tuple and len(s.copy_lease) == 2 and s.copy_lease[0] == p.run
         and node(s.copy_lease[1]) and s.copy_lease[1] == work.root, "copy-lease")
    need(numeric_sequence(s.copy_access, (p.host_uid, p.host_gid, worker_layout(p).copy_mode)), "copy-access")
    inventory(s.original_entries, p.original, p.selected, copied=False, initial=True)
    inventory(s.copy_entries, work.root, p.selected, copied=True, initial=initial)
    need(type(s.processes) is tuple and 1 <= len(s.processes) <= 512, "processes")
    live, base = set(), None
    for w in s.processes:
        need(type(w) is Proc and uint(w.pid, minimum=1) and uint(w.start, minimum=1)
             and w.pid not in live, "process")
        live.add(w.pid)
        ns = namespaces(w.namespaces)
        need(all(ns[k] != host[k] for k in _NAMESPACES) and (base is None or base == ns), "namespace-share")
        base = ns
        for mapping, hostid in ((w.uid_map, p.host_uid), (w.gid_map, p.host_gid)):
            need(type(mapping) is tuple and len(mapping) == 1 and
                 numeric_sequence(mapping[0], (1000, hostid, 1)), "id-map")
        need(numeric_sequence(w.uids, (1000,)*4) and numeric_sequence(w.gids, (1000,)*4) and
             w.groups == () and zeroes(w.caps, 5) and uint(w.no_new_privs) and w.no_new_privs == 1
             and uint(w.seccomp_mode) and w.seccomp_mode == 2 and w.filter_sha256 == p.filter, "privileges")
        need(w.env in ((), (("LC_ALL", "C.UTF-8"),)) and
             type(w.fds) is tuple and len(w.fds) == 3, "ambient")
        for idx, row in enumerate(w.fds):
            need(type(row) is tuple and len(row) == 3 and uint(row[0]) and row[0] == idx and
                 row[1] == "pipe" and uint(row[2], minimum=1) and row[2] == p.pipes[idx], "descriptor")
        need(node(w.root) and node(w.cwd) and w.root == root.root and w.cwd == work.root, "working-tree")
    need(any((w.pid, w.start) == s.leader for w in s.processes), "leader")
    return tuple(sorted(base.items())), (root, work)


def _verify(p, previous, authority, probe, now):
    try:
        need(type(p) is Plan, "policy")
        # Reject hand-constructed or stale policy objects, not just malformed dictionaries.
        rebuilt = build_policy(dict(zip(_KEYS, p.identity, strict=True), operation=p.operation, path=p.path),
                               p.selected, run=p.run, original=p.original, runtime=p.runtime,
                               image_sha256=p.image, seccomp_sha256=p.filter, host_uid=p.host_uid,
                               host_gid=p.host_gid, pipes=p.pipes)
        need(p == rebuilt, "policy")
        gs = grant_hash(p, authority, now)
        nonce = secrets.token_hex(24)
        snap = probe.sample(p.run, nonce)
        ns, mounts = observation(p, snap, nonce, now, previous is None)
        need(grant_hash(p, authority, now) == gs, "grant-changed")
        result = Binding(plan_sha(p), gs, snap.leader, snap.epoch, ns, mounts, snap.observed)
        if previous is not None:
            need(type(previous) is Binding and result.plan_sha256 == previous.plan_sha256 and
                 result.grant_sha256 == previous.grant_sha256 and result.leader == previous.leader
                 and result.epoch == previous.epoch and result.ns == previous.ns and result.mounts == previous.mounts
                 and result.seen >= previous.seen, "binding-drift")
        return result
    except Denied:
        raise
    except Exception:
        raise Denied("evidence-unavailable") from None


def verify_start(policy: Plan, authority: Authority, probe: Probe, *, now: int) -> Binding:
    return _verify(policy, None, authority, probe, now)


def verify_during(policy: Plan, binding: Binding, authority: Authority, probe: Probe, *, now: int) -> Binding:
    need(type(binding) is Binding, "binding")
    return _verify(policy, binding, authority, probe, now)
