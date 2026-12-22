"""Fail-closed, offline controls for one built-in inert fixture. Python 3.11+.

Authority and Worker are owner-installed adapters, never loaded from project input.
This library has no platform backend; policy strings or worker stdout are not evidence.
The backend must enforce controls before enabling execution, for the entire lease.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Protocol


class Denied(Exception):
    """Fixed diagnostic only; no project-controlled material is logged."""


def need(ok, code):
    if not ok:
        raise Denied(code)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def natural(n):
    return type(n) is int and 0 <= n < 2**63


def digest(s):
    return type(s) is str and re.fullmatch(r"[a-f0-9]{64}", s) is not None


def ident(s):
    return type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", s) is not None


# No supplied script, executable, arguments, URLs, archive extraction or installation.
FIXTURE = b"dot/limits/fixture/v1\n"
SOURCE = (b"import hashlib\ndef fixture_output():\n"
          b"    return hashlib.sha256(b'dot/limits/fixture/v1\\n').hexdigest()\n"
          b"if __name__ == '__main__':\n    print(fixture_output())\n")
TEST = (b"import unittest\nfrom fixture_075 import fixture_output\nclass TestFixture(unittest.TestCase):\n"
        b"    def test_digest(self):\n        self.assertEqual(fixture_output(), '"
        + sha(FIXTURE).encode("ascii") + b"')\n")
OP = "limits.fixture"
PATH = "fixtures/limits"
IDENTITY = ("owner", "actor", "project", "task", "revision")
AXES = ("cpu_us", "ram_bytes", "disk_bytes", "pids", "wall_ms", "output_bytes")
# Exact engineering units, accounted across all descendants, not per-process rlimits.
METERS = ("group-cumulative-cpu-deadline", "group-memory-hard-peak",
          "exclusive-volume-hard-quota", "group-pids-max", "owner-monotonic-deadline",
          "combined-stdout-stderr-hard-cap")
CEILING = (5_000_000, 256 << 20, 64 << 20, 32, 10_000, 64 << 10)


@dataclass(frozen=True)
class Bundle:
    artifacts: tuple[tuple[str, bytes], ...]


def prepare_offline(pins, blobs, *, manifest_sha256):
    """Prepare immutable blobs only. No package resolution, wheel hooks or fetching.
    pins maps a plain wheel basename to {sha256, size}. Expected manifest digest
    comes from the owner's authorization, not the package provider.
    """
    need(type(pins) is dict and type(blobs) is dict and len(pins) <= 64
         and set(pins) == set(blobs) and digest(manifest_sha256), "bundle-inventory")
    total = 0
    for name, spec in pins.items():
        need(type(name) is str and len(name) <= 180 and
             re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.whl", name) is not None
             and ".." not in name, "bundle-name")
        need(type(spec) is dict and set(spec) == {"sha256", "size"}
             and digest(spec["sha256"]) and natural(spec["size"])
             and 0 < spec["size"] <= (16 << 20), "bundle-pin")
        raw = blobs[name]
        need(type(raw) is bytes and len(raw) == spec["size"], "bundle-size")
        total += len(raw)
        need(total <= 64 << 20 and sha(raw) == spec["sha256"], "bundle-bytes")
    need(len({name.casefold() for name in pins}) == len(pins), "bundle-name-alias")
    need(sha(canonical(pins)) == manifest_sha256, "bundle-manifest")
    return Bundle(tuple(sorted(blobs.items())))


def recheck(bundle, expected):
    need(type(bundle) is Bundle and type(bundle.artifacts) is tuple and
         len(bundle.artifacts) <= 64, "bundle-type")
    pins, blobs = {}, {}
    total = 0
    for row in bundle.artifacts:
        need(type(row) is tuple and len(row) == 2, "bundle-row")
        name, raw = row
        need(type(name) is str and name not in pins and type(raw) is bytes and
             0 < len(raw) <= 16 << 20, "bundle-row")
        total += len(raw)
        need(total <= 64 << 20, "bundle-size")
        pins[name] = {"sha256": sha(raw), "size": len(raw)}
        blobs[name] = raw
    return prepare_offline(pins, blobs, manifest_sha256=expected)


def budget_tuple(budget):
    need(type(budget) is dict and set(budget) == set(AXES), "budget-keys")
    limits = tuple(budget[k] for k in AXES)
    need(all(natural(n) and 0 < n <= cap for n, cap in zip(limits, CEILING)), "budget-range")
    return limits


def scope(grant, request):
    need(type(grant) is dict and set(grant) == set(IDENTITY) | {"expires", "operations", "paths"}
         and type(request) is dict and set(request) == set(IDENTITY) | {"operation", "path"}, "scope")
    need(all(ident(grant[k]) and type(request[k]) is str and request[k] == grant[k]
             for k in IDENTITY) and natural(grant["expires"]), "identity")
    need(type(grant["operations"]) is list and grant["operations"] == [OP]
         and type(grant["paths"]) is list and grant["paths"] == [PATH]
         and request["operation"] == OP and request["path"] == PATH, "fixture-only")
    return canonical({"grant": grant, "request": request})


@dataclass(frozen=True)
class Approval:
    scope_sha256: str
    source_sha256: str
    tests_sha256: str
    manifest_sha256: str
    budget: tuple[int, ...]


class Authority(Protocol):
    def utc(self) -> int: ...
    def current(self, scope_bytes: bytes) -> Approval: ...
    # current must authenticate caller and trusted grant, check durable revocation and
    # return only the owner's admission for these exact immutable scope bytes.


@dataclass(frozen=True)
class Binding:
    nonce: str
    scope_sha256: str
    source_sha256: str
    tests_sha256: str
    manifest_sha256: str
    budget: tuple[int, ...]


@dataclass(frozen=True)
class Lease:
    binding: Binding
    group: int
    volume: int
    netns: int


@dataclass(frozen=True)
class Meter:
    name: str
    mechanism: str
    group: int
    target: int
    hard: int
    peak_or_total: int
    violations: int


@dataclass(frozen=True)
class Network:
    # Effective, owner-read observations: host/worker namespace inode, active network
    # interfaces (loopback included), routing entries, mounted resolvers/proxies,
    # reachable socket families, preopened sockets and mediated broker sockets.
    host_namespace: int
    worker_namespace: int
    up_interfaces: tuple
    routes: tuple
    resolvers_and_proxies: tuple
    usable_families: tuple
    open_socket_count: int
    broker_count: int
    attempts: int


@dataclass(frozen=True)
class Observation:
    lease: Lease
    phase: str
    generation: int
    serial: int
    monotonic_ms: int
    group: int
    volume: int
    # Independent host ledger group owners of all descendants including exited tasks.
    observed_groups: tuple
    migrations: int
    enforcement_gaps: int
    active_tasks: int
    # Owner instrumentation hashes the immutable mounted fixture, tests and dependency
    # manifest/bytes inside this copy (not a digest copied from binding or stdout).
    image_readback: tuple[str, str, str]
    network: Network
    meters: tuple[Meter, ...]


@dataclass(frozen=True)
class FixtureExit:
    lease: Lease
    generation: int
    program_exit: int
    test_exit: int
    completed_test_count: int
    stdout: bytes


@dataclass(frozen=True)
class End:
    lease: Lease
    remaining_tasks: int
    remaining_writable_volumes: int
    remaining_namespaces: int


class Worker(Protocol):
    """Authenticated owner-side implementation; cannot accept project receipts.

    claim stages the verified immutable bundle and atomically binds a group, volume and netns. It reserves
    a never-reused handle or raises without allocation. No executable can start yet.
    observe reads controller/kernel facts via an independent channel, not flags.
    All resources have hard ceilings and loss-of-monitor termination, even if the
    caller stalls. Disk includes every writable mount; output counts both streams
    before buffering; CPU is accumulated including reaped tasks. Generation, gaps,
    violations and high-water counters cover the whole lease. No unaccounted
    migration/delegation. run_fixed is a lease-scoped single-use compare-and-run
    against generation, checking current authority, isolation and control health
    atomically at start and continuously through exit. Only the exact built-in
    source/tests may be used, in an inert separate copy; the bundle is read-only
    data and its presence does not authorize executing or importing it.
    reap affects only the exact claimed handle; quarantine isolates the failed
    binding durably, never inferring an unrelated handle from an untrusted receipt.
    """
    def claim(self, binding: Binding, bundle: Bundle) -> Lease: ...
    def observe(self, lease: Lease) -> Observation: ...
    def run_fixed(self, lease: Lease, generation: int) -> FixtureExit: ...
    def reap(self, lease: Lease) -> End: ...
    def quarantine(self, binding: Binding) -> None: ...


def authorize(authority, scope_bytes, expires, limits):
    now = authority.utc()
    need(natural(now) and now < expires, "expired")
    a = authority.current(scope_bytes)
    need(type(a) is Approval and a.scope_sha256 == sha(scope_bytes) and
         a.source_sha256 == sha(SOURCE) and a.tests_sha256 == sha(TEST) and
         digest(a.manifest_sha256) and type(a.budget) is tuple and
         len(a.budget) == len(AXES) and all(natural(v) for v in a.budget)
         and a.budget == limits, "owner-approval")
    return a


def checked(sample, lease, phase):
    need(type(sample) is Observation and sample.lease == lease and sample.phase == phase,
         "observation-binding")
    need(natural(sample.group) and sample.group == lease.group and natural(sample.volume)
         and sample.volume == lease.volume and natural(sample.generation) and sample.generation > 0
         and natural(sample.serial) and natural(sample.monotonic_ms), "observation-scope")
    need(type(sample.observed_groups) is tuple and
         sample.observed_groups == (() if phase == "ready" else (lease.group,)) and
         all(natural(g) for g in sample.observed_groups) and
         all(natural(v) and v == 0 for v in
             (sample.migrations, sample.enforcement_gaps, sample.active_tasks)), "tree-accounting")
    expected = (lease.binding.source_sha256, lease.binding.tests_sha256, lease.binding.manifest_sha256)
    need(type(sample.image_readback) is tuple and len(sample.image_readback) == 3 and
         all(digest(v) for v in sample.image_readback) and sample.image_readback == expected,
         "image-readback")
    n = sample.network
    need(type(n) is Network and natural(n.host_namespace) and n.host_namespace > 0 and
         natural(n.worker_namespace) and n.worker_namespace == lease.netns != n.host_namespace
         and all(type(v) is tuple and not v for v in
                 (n.up_interfaces, n.routes, n.resolvers_and_proxies, n.usable_families))
         and all(natural(v) and v == 0 for v in (n.open_socket_count, n.broker_count, n.attempts)),
         "network-denied")
    need(type(sample.meters) is tuple and len(sample.meters) == len(AXES), "meters")
    for axis, mechanism, cap, m in zip(AXES, METERS, lease.binding.budget, sample.meters):
        target = lease.volume if axis == "disk_bytes" else lease.group
        need(type(m) is Meter and (m.name, m.mechanism) == (axis, mechanism)
             and natural(m.group) and m.group == lease.group and natural(m.target) and m.target == target
             and natural(m.hard) and m.hard == cap and natural(m.peak_or_total)
             and m.peak_or_total <= cap and natural(m.violations) and m.violations == 0,
             "limit-" + axis)
    if phase == "ready":
        need(all(sample.meters[i].peak_or_total == 0 for i in (0, 3, 5)), "dirty-group")
    return sample


def cleanup(worker, binding, lease):
    try:
        end = worker.reap(lease)
        need(type(end) is End and end.lease == lease and all(natural(v) and v == 0 for v in
             (end.remaining_tasks, end.remaining_writable_volumes, end.remaining_namespaces)), "cleanup")
    except BaseException:
        worker.quarantine(binding)
        raise Denied("cleanup-unverified") from None


def run_fixture(grant, request, *, authority: Authority, worker: Worker, bundle: Bundle, budget):
    """Return only the expected fixture digest, never worker output or other data."""
    try:
        scope_bytes = scope(grant, request)
        expires = json.loads(scope_bytes)["grant"]["expires"]
        limits = budget_tuple(budget)
        a = authorize(authority, scope_bytes, expires, limits)
        prepared = recheck(bundle, a.manifest_sha256)
        binding = Binding(secrets.token_hex(16), a.scope_sha256, a.source_sha256,
                          a.tests_sha256, a.manifest_sha256, limits)
        lease = worker.claim(binding, prepared)
        if not (type(lease) is Lease and lease.binding is binding and
                all(natural(i) and i > 0 for i in (lease.group, lease.volume, lease.netns))):
            worker.quarantine(binding)
            raise Denied("lease-unverified")
        try:
            before = checked(worker.observe(lease), lease, "ready")
            need(authorize(authority, scope_bytes, expires, limits) == a, "approval-changed")
            result = worker.run_fixed(lease, before.generation)
            need(type(result) is FixtureExit and result.lease == lease and natural(result.generation)
                 and result.generation == before.generation and natural(result.program_exit)
                 and result.program_exit == 0 and natural(result.test_exit) and result.test_exit == 0
                 and natural(result.completed_test_count) and result.completed_test_count == 1,
                 "fixture-exit")
            raw = result.stdout
            after = checked(worker.observe(lease), lease, "finished")
            need(before.generation == after.generation and after.serial > before.serial
                 and 0 <= after.monotonic_ms - before.monotonic_ms <= limits[4]
                 and after.network.host_namespace == before.network.host_namespace and
                 all(x.peak_or_total <= y.peak_or_total for x, y in zip(before.meters, after.meters)),
                 "continuity")
            want = sha(FIXTURE)
            need(type(raw) is bytes and len(raw) == 65 and raw == (want + "\n").encode("ascii")
                 and after.meters[5].peak_or_total >= len(raw)
                 and after.meters[3].peak_or_total >= 1, "fixture-result")
        finally:
            cleanup(worker, binding, lease)
        need(authorize(authority, scope_bytes, expires, limits) == a, "approval-changed")
        return want
    except Denied:
        raise
    except Exception:
        raise Denied("trusted-control-unavailable") from None
