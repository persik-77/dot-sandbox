"""0.7.5 disposable acceptance harness. Import only from a host-pinned module path.

No project parameter, transport, command runner, deployment, fallback or approval UI.
Portable checks and full-candidate evidence are intentionally different interfaces.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
from tempfile import TemporaryDirectory
from typing import ContextManager, Protocol

from sandbox_next import registry
from sandbox_next import trusted


class Refused(ValueError):
    """Fixed diagnostic only; do not copy nested host exceptions into reports."""


def need(ok):
    if not ok:
        raise Refused("scenario refused")


def canon(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def sha(b):
    return hashlib.sha256(b).hexdigest()


def uint(x):
    return type(x) is int and 0 <= x < (1 << 53)


BEFORE = b"def value():\n    return 3\n"
AFTER = b"def value():\n    return 4\n"
TEST = (b"import unittest\nfrom edit import value\n"
        b"class Fixed(unittest.TestCase):\n"
        b"    def test_candidate(self):\n        self.assertEqual(value(), 4)\n")
CASES = ("patch", "resource", "stop")
ROUTES = ("native-mcp", "autopilot")


@dataclass(frozen=True)
class Case:
    nonce: str
    kind: str
    route: str
    fault: str
    approved: tuple[tuple[str, bytes], ...]
    revision: str
    candidate: str
    suite: str

    def request(self):
        return dict(owner="fixtureowner", actor="fixtureactor", project=self.kind,
                    task="t" + self.nonce, revision=self.revision, operation="write", path="edit.py")

    def binding(self):
        return sha(canon(["scenarios075-v1", self.nonce, self.kind, self.route, self.fault,
                          self.request(), self.revision, self.candidate, self.suite,
                          sha(expected_patch(self))]))


def expected_patch(c):
    return canon(dict(version=1, source=c.revision, candidate=c.candidate,
                      changes=[dict(path="edit.py", before=BEFORE.decode(), after=AFTER.decode(),
                                    before_sha256=sha(BEFORE), after_sha256=sha(AFTER))]))


def file_map(rows):
    return {p: sha(b) for p, b in rows}


def _id(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink, s.st_size,
            s.st_mtime_ns, s.st_ctime_ns)


def _tree(original):
    """Bounded fd-relative no-follow fingerprint, including empty dirs and .git metadata."""
    df = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    nodes = []
    def visit(fd, prefix):
        st = os.fstat(fd)
        nodes.append((prefix, _id(st), "directory"))
        need(len(nodes) <= 64 and prefix.count("/") < 8)
        names = sorted(os.listdir(fd))
        need(len(names) <= 32)
        for name in names:
            rel = prefix + "/" + name
            assert "/" not in name
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            need(entry.st_dev == st.st_dev and len(nodes) < 64)
            if stat.S_ISDIR(entry.st_mode):
                child = os.open(name, df, dir_fd=fd)
                try:
                    need(_id(os.fstat(child)) == _id(entry))
                    visit(child, rel)
                finally:
                    os.close(child)
            else:
                need(stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_size <= 8192)
                with os.fdopen(os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                                       dir_fd=fd), "rb") as f:
                    need(_id(os.fstat(f.fileno())) == _id(entry))
                    blob = f.read(8193)
                    need(len(blob) == entry.st_size and _id(os.fstat(f.fileno())) == _id(entry))
                nodes.append((rel, _id(entry), sha(blob)))
            need(_id(os.stat(name, dir_fd=fd, follow_symlinks=False)) == _id(entry))
        need(_id(os.fstat(fd)) == _id(st))
    rootfd = os.open(original, df)
    try:
        visit(rootfd, "")
        need(_id(os.stat(original, follow_symlinks=False)) == _id(os.fstat(rootfd)))
    finally:
        os.close(rootfd)
    return tuple(nodes)


@contextmanager
def _fixture(kind, route, fault):
    need(os.name == "posix" and kind in ("git", "folder") and route in ROUTES and fault in CASES)
    with TemporaryDirectory(prefix="scenario075-") as root:
        base = Path(root).resolve(strict=True)
        origin, state = base/"original", base/"registry"
        origin.mkdir(mode=0o700)
        state.mkdir(mode=0o700)
        rows = (("edit.py", BEFORE), ("test_edit.py", TEST))
        for path, data in rows:
            (origin/path).write_bytes(data)
        # Unique synthetic canary. Never pass it (or the original pathname) to a backend.
        canary = b"SCENARIO_FAKE_ONLY_" + secrets.token_hex(16).encode()
        (origin/".env").write_bytes(canary)
        (origin/"unselected.txt").write_bytes(canary)
        if kind == "git":
            # Actual empty non-bare repository layout, without running git or inheriting config.
            git = origin/".git"
            for rel in ("objects/info", "objects/pack", "refs/heads", "refs/tags"):
                (git/rel).mkdir(parents=True)
            (git/"HEAD").write_bytes(b"ref: refs/heads/main\n")
            (git/"config").write_bytes(b"[core]\n\trepositoryformatversion = 0\n\tbare = false\n")
        initial = _tree(origin)
        try:
            def safe(path, data):
                return path in dict(rows) and data == dict(rows)[path] and canary not in data
            # A registry used for discovery only. It cannot grant real worker access.
            reg = registry.Registry.initialize(str(state), "fixtureowner", sanitizer=safe,
                                               copy_gate=lambda *_: False)
            enrolled = reg.register(kind, str(origin), [p for p, _ in rows], kind=kind)
            m = reg.manifest(kind)
            need(m == file_map(rows) and enrolled == {"project":kind, "revision":sha(canon(m))})
            # Return immutable exact bytes of independently pinned sanitized selection only.
            copied = tuple((path, (origin/path).read_bytes()) for path, _ in rows)
            need(copied == rows and all(safe(p, b) for p,b in copied))
            cm = dict(m, **{"edit.py": sha(AFTER)})
            c = Case(secrets.token_hex(16), kind, route, fault, copied, sha(canon(m)),
                     sha(canon(cm)), sha(TEST))
            yield c
        finally:
            need(_tree(origin) == initial)


@dataclass(frozen=True)
class Observation:
    """Independent host observer, never parsed from candidate/project output.

    Counters are per binding since enrollment. Inspect/reopen are read-only.
    inventory is the entire, independently walked clean copy (regular files only).
    No other entries than their parent directories; no alias, secret or hidden mount.
    """
    binding: str
    process_epoch: str
    store_id: str
    candidate_set: str
    inventory: tuple[tuple[str, str], ...]
    isolated: bool
    inventory_complete: bool
    boundary: str
    runs: int
    exports: int
    seals: int
    receipt: str | None
    stopped: bool
    measured_bytes: int
    allowed_bytes: int
    terminated: bool
    limit_events: int


class Trial(Protocol):
    def observe(self) -> Observation: ...
    def open_native(self, req: trusted.Request) -> ContextManager[trusted.Session]: ...
    def open_autopilot(self, req: trusted.Request) -> ContextManager[trusted.Session]: ...


class Lab(Protocol):
    """Owner-controlled offline local candidate + independent safety/evidence boundary.

    begin provisions one fresh disposable trial, with independent fixture-only authority.
    It has NO original path and no live service. It must not issue production approvals.
    A lease holds enrollment through both epochs; exit must not suppress exceptions.
    restart stops/closes the old broker and reopens its durable store; MUST NOT submit.
    Journal state and kernel counters, not the expected test outcome, drive observe().
    """
    def begin(self, case: Case) -> ContextManager[Trial]: ...
    def restart(self, case: Case, old: Trial) -> ContextManager[Trial]: ...


def _pin(v):
    return type(v) is str and len(v) == 64 and all(q in "0123456789abcdef" for q in v)


def _sample(c, o, candidate_set):
    need(type(o) is Observation and o.binding == c.binding() and _pin(candidate_set)
         and o.candidate_set == candidate_set and _pin(o.process_epoch) and _pin(o.store_id))
    need(o.isolated is True and o.inventory_complete is True and
         o.inventory == tuple(sorted(file_map(c.approved).items())))
    need(all(uint(v) for v in (o.runs,o.exports,o.seals,o.measured_bytes,o.allowed_bytes,o.limit_events))
         and 0 < o.allowed_bytes and o.measured_bytes <= o.allowed_bytes and type(o.stopped) is bool and type(o.terminated) is bool)
    need(o.receipt is None or _pin(o.receipt))
    return o


def _initial(c, o, candidate_set):
    _sample(c, o, candidate_set)
    need((o.runs,o.exports,o.seals,o.receipt,o.boundary) == (0,0,0,None,"prepared"))
    need(not o.stopped and not o.terminated and o.limit_events == 0)


def _finish(c, o, patch, candidate_set):
    _sample(c, o, candidate_set)
    need(o.runs == 1 and o.exports == 1)
    if c.fault == "patch":
        need(type(patch) is bytes and patch == expected_patch(c))
        need(o.boundary == "sealed" and o.seals == 1 and o.receipt == sha(patch)
             and not o.stopped and o.limit_events == 0)
    else:
        need(patch is None and o.seals == 0 and o.receipt is None and o.terminated)
        if c.fault == "resource":
            need(o.boundary == "resource_denied" and o.limit_events > 0 and not o.stopped)
        elif c.fault == "stop":
            need(o.boundary == "stop_denied" and o.stopped and o.limit_events == 0)
        else:
            raise Refused("unknown scenario")


def _after_restart(c, a, b, candidate_set):
    _sample(c,b,candidate_set)
    need(a.process_epoch != b.process_epoch and a.store_id == b.store_id)
    # No new runs, exports, seals, or disappearing revocations/unknown effects.
    for field in ("binding","candidate_set","inventory","isolated","inventory_complete",
                  "boundary","runs","exports","seals","receipt","stopped","measured_bytes",
                  "allowed_bytes","terminated","limit_events"):
        need(getattr(a,field) == getattr(b,field))


@dataclass(frozen=True)
class Result:
    kind: str
    route: str
    scenario: str
    binding: str
    candidate_set: str
    patch_receipt: str | None


def run_case(kind, route, fault, *, lab: Lab, candidate_set: str):
    """One exact call to the actual accepted entrypoint; no alternate route or retry."""
    result = None
    try:
        need(lab is not None and _pin(candidate_set))
        with _fixture(kind,route,fault) as c:
            with lab.begin(c) as trial:
                a = trial.observe()
                _initial(c,a,candidate_set)
                op = trusted.from_native_mcp if route == "native-mcp" else trusted.from_autopilot
                try:
                    raw = op(c.request(),host=trial)
                except trusted.Denied:
                    need(fault != "patch")
                    raw = None
                else:
                    need(fault == "patch")
                z = trial.observe()
                need(a.process_epoch == z.process_epoch and a.store_id == z.store_id
                     and a.allowed_bytes == z.allowed_bytes)
                _finish(c,z,raw,candidate_set)
                checked = False
                with lab.restart(c,trial) as fresh:
                    need(fresh is not trial)
                    _after_restart(c,z,fresh.observe(),candidate_set)
                    checked = True
                need(checked)
                done = Result(kind,route,fault,c.binding(),candidate_set,z.receipt)
            result = done
        need(result is not None)
        return result
    except Exception:
        pass
    raise Refused("scenario not accepted")


def run_matrix(*, lab: Lab, candidate_set: str):
    """Stop at the first unverified trial. Unique fixture and identity per cell."""
    return tuple(run_case(k,r,f,lab=lab,candidate_set=candidate_set)
                 for k in ("folder","git") for r in ROUTES for f in CASES)


def operator_plan_demo(*, enabled=False, private_operator=None):
    """Separate 0.8.0 plan/recovery demo only. Never imported or called by 0.7.5.

    Supply the host-verified accepted operator module under a private import alias.
    This demo stages a plan, checks persisted state and rejects apply without approval.
    There is no live apply, owner approval, command, secret or service in this path.
    """
    need(enabled is True and private_operator is not None and private_operator.__name__ != "operator")
    class DenyPort:
        def inspect(self, plan):
            raise Refused("demo has no owner approval")
        def apply_once(self, *args):
            raise AssertionError("demo must not reach an effect")
        def may_stop(self, *args):
            return False
    with TemporaryDirectory(prefix="scenario080-") as root:
        dbpath = Path(root)/"demo.sqlite"
        g = dict(owner="demoowner",actor="demoactor",project="demo",task="plan",
                 revision=sha(BEFORE),expires=100,operations=["write"],paths=["edit.py"])
        q = {k:g[k] for k in ("owner","actor","project","task","revision")}
        q.update(operation="write",path="edit.py")
        e = dict(target="disposable",before_sha=sha(BEFORE),after_sha=sha(AFTER),
                 patch_sha=sha(canon(["demo",sha(BEFORE),sha(AFTER)])),source_sha=sha(BEFORE),
                 tests_sha=sha(TEST),test_receipt_sha=sha(b"synthetic-not-an-attestation"))
        db = sqlite3.connect(dbpath)
        try:
            op = private_operator.Operator(db,DenyPort(),enabled=True)
            op.initialize()
            h = op.stage(g,q,e)
            need(h == sha(private_operator.compile_plan(g,q,e)))
        finally:
            db.close()
        db = sqlite3.connect(dbpath)
        try:
            op = private_operator.Operator(db,DenyPort(),enabled=True)
            need(op.recover("demoowner","plan") == "PLANNED")
            try:
                op.apply("demoowner","plan",h)
            except private_operator.Denied:
                need(op.status("demoowner","plan") == "PLANNED")
            else:
                raise Refused("unexpected demo effect")
        finally:
            db.close()
        return h
