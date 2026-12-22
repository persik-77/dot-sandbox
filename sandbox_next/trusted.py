"""Opt-in 0.7.5 owner-side patch export. No project execution or application API.

Only install the adapters in a trusted process with a pinned, non-project import
path. An RPC request names one proposed write; it never supplies ports, evidence,
a filesystem location, a command, a grant, a clock, or an approval.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
import hashlib
import json
import re
import secrets
import sys
from typing import BinaryIO, Protocol, TextIO

from sandbox_next import audit
from sandbox_next import guard
from sandbox_next import isolation
from sandbox_next import limits
from sandbox_next import preview
from sandbox_next import snapshot
from sandbox_next import stop


class Denied(ValueError):
    """Fixed diagnostic. Never forward a lower-layer exception to a client."""


def need(ok):
    if not ok:
        raise Denied("trusted export denied")


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pairs(items):
    result = {}
    for key, value in items:
        need(key not in result)
        result[key] = value
    return result


def decode(raw):
    need(type(raw) is bytes)
    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)


def pin(v):
    return type(v) is str and re.fullmatch(r"[a-f0-9]{64}", v) is not None


def number(v, lower=0):
    return type(v) is int and lower <= v < 2**53


def token(v):
    return type(v) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", v) is not None


@dataclass(frozen=True, slots=True)
class Request:
    scope: snapshot.Scope
    path: str

    def wire(self):
        s = self.scope
        return dict(owner=s.owner, actor=s.actor, project=s.project, task=s.task,
                    revision=s.revision, operation="write", path=self.path)


def parse(wire):
    need(type(wire) is dict and set(wire) ==
         {"owner", "actor", "project", "task", "revision", "operation", "path"})
    need(all(type(k) is str for k in wire) and all(type(v) is str for v in wire.values()))
    s = snapshot.Scope(*(wire[k] for k in ("owner", "actor", "project", "task", "revision")))
    need(all(token(k) for k in (s.owner, s.actor, s.project, s.task)) and pin(s.revision))
    need(wire["operation"] == "write")
    p = wire["path"]
    need(len(p) <= 240 and p.endswith(".py") and len(p.split("/")) <= 12)
    need(all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", c) and
             ".." not in c and not c.endswith(".") for c in p.split("/")))
    return Request(s, p)


@dataclass(frozen=True, slots=True)
class Job:
    """Issued by the private host on the authenticated caller's existing job."""
    route: str
    request: Request
    run: str
    grant_sha256: str
    preview_sha256: str
    candidate_sha256: str
    tests_sha256: str
    expected_tests: int
    task_ref: int
    budget: tuple[int, ...]
    image_manifest_sha256: str


@dataclass(frozen=True, slots=True)
class Guarded:
    job: Job
    path: str
    receipt: guard.Receipt


@dataclass(frozen=True, slots=True)
class Tested:
    job: Job
    source: str
    candidate: str
    suite: str
    completed: int
    failures: int
    errors: int
    skips: int
    status: int


@dataclass(frozen=True, slots=True)
class Range:
    job: Job
    lease: limits.Lease
    ready: limits.Observation
    finished: limits.Observation
    files_hard: int
    files_peak: int
    file_accounting_gaps: int
    file_violations: int


@dataclass(frozen=True, slots=True)
class IsolationState:
    job: Job
    plan: isolation.Plan
    start: isolation.Binding   # Recorded by verify_start BEFORE enabling work.
    authority: isolation.Authority
    probe: isolation.Probe


@dataclass(frozen=True, slots=True)
class StopFence:
    job: Job
    child: stop.Child
    generation: int


@dataclass(frozen=True, slots=True)
class StopSample:
    fence: StopFence
    nonce: str
    utc: int
    phase: str
    revoked: bool


@dataclass(frozen=True, slots=True)
class Sealed:
    job: Job
    patch_sha256: str
    utc: int
    fence: StopFence


class RegistryPort(Protocol):
    # registry.Registry is the intended implementation. Never initialize on error.
    def authorize(self, grant: dict, request: dict, now: int) -> bool: ...


class EvidencePort(Protocol):
    """Independently observed by the owner broker; never decoded from child output."""
    def isolation(self, job: Job) -> IsolationState: ...
    def measurements(self, job: Job) -> Range: ...
    def guarded(self, job: Job, path: str) -> Guarded: ...
    def tested(self, job: Job) -> Tested: ...
    def usage(self, job: Job) -> dict[str, int]: ...


class StopPort(Protocol):
    """Persistent stop.Controller/registry adapter. No permissive/no-op default."""
    def current(self, job: Job, utc: int, nonce: str) -> StopSample: ...
    def seal_once(self, job: Job, digest: str, not_after: int, fence: StopFence) -> Sealed:
        """CAS: recheck current owner decision, deadline, sources, tests, controls and
        durable stop/revocation *at commit*; consume this run's export once. No
        publication, patch application or service calls. Ambiguous means deny.
        """
        ...


@dataclass(frozen=True, slots=True)
class Session:
    job: Job
    registry: RegistryPort
    preview: preview.Authority
    evidence: EvidencePort
    snapshots: snapshot.Host
    stop: StopPort
    journal: audit.ActivityLog
    clock: "Clock"


class Clock(Protocol):
    def utc(self) -> int: ...


class AutopilotPort(Protocol):
    def open_autopilot(self, req: Request) -> AbstractContextManager[Session]:
        """Authenticate existing private Autopilot job. Hold the broker fence to exit.
        All evidence shares its frozen epoch. No new job or original writes.
        Never suppress failures; hold even across nested snapshot leases.
        """
        ...


class NativePort(Protocol):
    def open_native(self, req: Request) -> AbstractContextManager[Session]:
        """Same fence contract; require authenticated native MCP owner/actor/session,
        existing task and exact allowed capability. No relay or transport fallback.
        """
        ...


class _Authority:
    """The preview and per-file gate consult the SAME sealed registry authority."""
    def __init__(self, ss):
        self.ss = ss

    def current(self, task, now):
        return self.ss.preview.current(task, now)

    def decision(self, task):
        return self.ss.preview.decision(task)

    def authorize(self, grant, request, now):
        return self.ss.registry.authorize(grant, request, now) is True


def permission(ss, job, now):
    need(number(now))
    nonce = secrets.token_hex(24)
    obs = ss.stop.current(job, now, nonce)
    need(type(obs) is StopSample and obs.nonce == nonce and number(obs.utc) and obs.utc == now
         and obs.phase == "active" and obs.revoked is False)
    f = obs.fence
    need(type(f) is StopFence and f.job is job and number(f.generation, 1)
         and type(f.child) is stop.Child and f.child.run == job.run
         and token(f.child.handle) and token(f.child.tree))
    a = _Authority(ss)
    t = job.request.scope.task
    d = a.decision(t)
    need(type(d) is preview.OwnerDecision and d.owner == job.request.scope.owner and
         d.digest == job.preview_sha256 and preview.confirmation_valid(a, t, now) is True)
    # Both reads are under the same authoritative lease. Bind the actual displayed
    # state again, rather than assuming a mutable preview provider is consistent.
    doc = decode(preview.preview(a, t, now))
    # Reconstruct only timestamp-derived display fields; authorization always
    # runs at CURRENT time, never at the older preview timestamp.
    deadline = now + doc["ttl_seconds_at_preview"]
    doc["previewed_at"] = d.previewed_at
    doc["ttl_seconds_at_preview"] = deadline - d.previewed_at
    need(sha(canon(doc)) == d.digest)
    grant = doc["policy"]["primary"]["grant"]
    need(sha(canon(grant)) == job.grant_sha256 and
         ss.registry.authorize(grant, job.request.wire(), now) is True)
    need(number(grant["expires"]) and now < grant["expires"])
    return canon(grant), deadline, canon(doc["policy"]["limits"]), f


def check_isolation(ev, job, grant, now):
    state = ev.isolation(job)
    need(type(state) is IsolationState and state.job is job)
    p = state.plan
    s = job.request.scope
    need(type(p) is isolation.Plan and p.run == job.run and p.identity ==
         (s.owner, s.actor, s.project, s.task, s.revision) and
         p.operation == "write" and p.path == job.request.path)
    need(sha(canon({f.path: f.sha256 for f in p.selected})) == s.revision)
    need(type(state.start) is isolation.Binding and state.start.grant_sha256 == sha(grant))
    class PinnedProbe:
        def sample(self, run, nonce):
            obs = state.probe.sample(run, nonce)
            need(type(obs) is isolation.Observation and type(obs.copy_entries) is tuple)
            files = {row.path: row.sha256 for row in obs.copy_entries if row.kind == "regular"}
            need(sha(canon(files)) == job.candidate_sha256)
            return obs

    fresh = isolation.verify_during(p, state.start, state.authority, PinnedProbe(), now=now)
    need(type(fresh) is isolation.Binding and fresh.grant_sha256 == sha(grant) and
         fresh.plan_sha256 == isolation.plan_sha(p))
    return fresh


def check_limits(ev, job, fence, caps):
    r = ev.measurements(job)
    need(type(r) is Range and r.job is job and type(r.lease) is limits.Lease)
    l = r.lease
    need(all(number(i, 1) for i in (l.group, l.volume, l.netns)))
    need(dict(fence.ns).get("net") == l.netns)
    need(number(r.files_hard, 1) and r.files_hard <= caps["max_files"] and
         number(r.files_peak, 1) and r.files_peak <= r.files_hard and
         all(type(x) is int and x == 0 for x in (r.file_accounting_gaps, r.file_violations)))
    need(job.budget[0] <= caps["cpu_seconds"] * 1_000_000 and
         job.budget[1] <= caps["memory_bytes"] and job.budget[2] <= caps["max_bytes"] and
         job.budget[4] <= caps["wall_seconds"] * 1000)
    b = l.binding
    # Host-issued isolated worker lease; nonce = unique run ID. In particular,
    # this is NOT the unrelated success digest from limits.run_fixture.
    need(type(b) is limits.Binding and b.nonce == job.run and
         b.scope_sha256 == sha(canon(job.request.wire())) and
         b.source_sha256 == job.candidate_sha256 and b.tests_sha256 == job.tests_sha256 and
         b.manifest_sha256 == job.image_manifest_sha256 and b.budget == job.budget and
         all(type(x) is int for x in b.budget))
    a = limits.checked(r.ready, l, "ready")
    z = limits.checked(r.finished, l, "finished")
    need(a.lease is l and z.lease is l and z.generation == a.generation and z.serial > a.serial
         and 0 <= z.monotonic_ms - a.monotonic_ms <= b.budget[4] and
         a.network.host_namespace == z.network.host_namespace and
         z.meters[3].peak_or_total >= 1 and
         all(i.peak_or_total <= j.peak_or_total for i, j in zip(a.meters, z.meters, strict=True)))


def check_tests(ev, job):
    t = ev.tested(job)
    need(type(t) is Tested and t.job is job and t.source == job.request.scope.revision and
         t.candidate == job.candidate_sha256 and t.suite == job.tests_sha256 and
         number(t.completed, 1) and t.completed == job.expected_tests and
         all(type(v) is int and v == 0 for v in (t.failures, t.errors, t.skips, t.status)))


def usage(ss, job):
    u = ss.evidence.usage(job)
    need(type(u) is dict and set(u) ==
         {"wall_ms", "cpu_ms", "peak_rss_bytes", "read_bytes", "written_bytes"}
         and all(number(n) for n in u.values()))
    return dict(u)


def check_patch(ss, job, diff, grant, now):
    need(type(diff) is snapshot.Difference and type(diff.data) is bytes and
         0 < len(diff.data) <= snapshot.MAX_DIFF and sha(diff.data) == diff.sha256)
    doc = decode(diff.data)
    need(type(doc) is dict and canon(doc) == diff.data and set(doc) ==
         {"version", "source", "candidate", "changes"} and type(doc["version"]) is int and
         doc["version"] == 1 and doc["source"] == job.request.scope.revision and
         doc["candidate"] == job.candidate_sha256 and type(doc["changes"]) is list and
         len(doc["changes"]) == 1)
    row = doc["changes"][0]
    need(type(row) is dict and set(row) ==
         {"path", "before_sha256", "after_sha256", "before", "after"} and
         row["path"] == job.request.path and row["before"] != row["after"])
    # The isolation plan pins the existing approved target; this endpoint delivers
    # replacement edits only. New/deleted files need a separately designed route.
    for field in ("before", "after"):
        value = row[field]
        need(type(value) is str)
        raw = value.encode("utf-8")
        need(sha(raw) == row[field + "_sha256"] and audit.safe_bytes(raw) is True)
    need(audit.safe_bytes(row["path"].encode("ascii")) is True)
    for op in ("read", "write"):
        req = job.request.wire()
        req["operation"] = op
        need(ss.registry.authorize(decode(grant), req, now) is True)
    g = ss.evidence.guarded(job, row["path"])
    need(type(g) is Guarded and g.job is job and g.path == row["path"] and
         type(g.receipt) is guard.Receipt and g.receipt.operation == "syntax_check" and
         g.receipt.result == "ok" and g.receipt.source_sha256 == row["after_sha256"])
    return diff.data


def _body(ss, req, route):
    need(type(ss) is Session and type(ss.job) is Job)
    j = ss.job
    need(j.route == route and type(j.request) is Request and j.request == req and
         type(j.request.scope) is snapshot.Scope and token(j.run) and
         all(pin(v) for v in (j.grant_sha256, j.preview_sha256, j.candidate_sha256,
                               j.tests_sha256, j.image_manifest_sha256)) and
         number(j.expected_tests, 1) and number(j.task_ref, 1) and
         type(j.budget) is tuple and len(j.budget) == len(limits.AXES))
    need(limits.budget_tuple(dict(zip(limits.AXES, j.budget, strict=True))) == j.budget)
    n = ss.clock.utc()
    terms = permission(ss, j, n)
    grant, deadline, cap_bytes, fence = terms
    ss.journal.record(now=n, task_ref=j.task_ref, operation="permission",
                      outcome="allow", usage=usage(ss, j))
    first = check_isolation(ss.evidence, j, grant, n)
    check_limits(ss.evidence, j, first, decode(cap_bytes))
    check_tests(ss.evidence, j)
    clean = snapshot.capture(ss.snapshots, req.scope)
    diff = snapshot.sanitized_diff(ss.snapshots, req.scope, clean)
    end = ss.clock.utc()
    need(number(end) and end >= n and permission(ss, j, end) == terms)
    raw = check_patch(ss, j, diff, grant, end)
    last = check_isolation(ss.evidence, j, grant, end)
    need(first.plan_sha256 == last.plan_sha256 and first.epoch == last.epoch and
         first.leader == last.leader and first.ns == last.ns and first.mounts == last.mounts and
         last.seen >= first.seen)
    check_tests(ss.evidence, j)
    # Structured digests in snapshot JSON are expected opaque values: screen each
    # untrusted text field above, not a JSON encoding that hides line boundaries.
    # This record means diff verification, not successful delivery.
    ss.journal.record(now=end, task_ref=j.task_ref, operation="diff",
                      outcome="complete", usage=usage(ss, j))
    exp = min(decode(grant)["expires"], deadline)
    receipt = ss.stop.seal_once(j, diff.sha256, exp, fence)
    need(type(receipt) is Sealed and receipt.job is j and receipt.patch_sha256 == diff.sha256
         and receipt.fence is fence and number(receipt.utc) and end <= receipt.utc < exp)
    return raw


def _export(route, wire, open_session):
    try:
        req = parse(wire)
        result = None
        with open_session(req) as ss:
            result = _body(ss, req, route)
        need(type(result) is bytes)
        return result
    except Exception:
        pass
    raise Denied("trusted export denied")


def from_autopilot(wire: dict, *, host: AutopilotPort | None = None) -> bytes:
    if host is None:
        raise Denied("trusted export denied")
    return _export("autopilot", wire, lambda req: host.open_autopilot(req))


def from_native_mcp(wire: dict, *, host: NativePort | None = None) -> bytes:
    if host is None:
        raise Denied("trusted export denied")
    return _export("native-mcp", wire, lambda req: host.open_native(req))


def main(argv=None, *, autopilot: AutopilotPort | None = None, native: NativePort | None = None,
         stdin: BinaryIO | None = None, stdout: BinaryIO | None = None,
         stderr: TextIO | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in ([], ["sandbox"]):
        # Stay in the caller's existing sandbox; never select a trusted provider.
        return 0
    try:
        need(argv in (["trusted", "autopilot"], ["trusted", "native-mcp"]))
        source = sys.stdin.buffer if stdin is None else stdin
        raw = source.read(8193)
        need(type(raw) is bytes and 0 < len(raw) <= 8192)
        req = decode(raw)
        out = (from_autopilot(req, host=autopilot) if argv[1] == "autopilot"
               else from_native_mcp(req, host=native))
        dest = sys.stdout.buffer if stdout is None else stdout
        need(dest.write(out) == len(out))
        return 0
    except Exception:
        pass
    print("trusted export denied", file=sys.stderr if stderr is None else stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
