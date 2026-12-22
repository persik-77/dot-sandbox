"""Offline 0.7.5 repair coordinator. No shell, filesystem, network or default backend."""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
import json
import keyword
import re
import sys
from typing import Callable, Literal, Protocol
from uuid import uuid4


class Denied(ValueError):
    """Fixed diagnostic. Never includes untrusted input or adapter exceptions."""


def need(ok):
    if not ok:
        raise Denied("repair unavailable")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def token(s):
    need(type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", s))
    return s


def pin(s):
    need(type(s) is str and re.fullmatch(r"[a-f0-9]{64}", s))
    return s


def flat(p):
    need(type(p) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,62}\.py", p))
    stem = p[:-3]
    need(not keyword.iskeyword(stem) and stem not in sys.stdlib_module_names
         and stem not in ("sitecustomize", "usercustomize", "worker", "commands", "policy"))
    need(stem not in ("con", "aux", "prn", "nul")
         and not re.fullmatch(r"(?:com|lpt)[0-9]\.py", p))
    return p


def wire(obj, fields):
    need(type(obj) is dict and all(type(k) is str for k in obj) and set(obj) == set(fields))


def scope_of(grant, request):
    need(type(grant) is dict and type(request) is dict)
    grant, request = grant.copy(), request.copy()
    ids = ("owner", "actor", "project", "task", "revision")
    wire(request, (*ids, "operation", "path"))
    wire(grant, (*ids, "operations", "paths", "expires"))
    for k in ("operations", "paths"):
        need(type(grant[k]) is list and len(grant[k]) == 2)
        grant[k] = grant[k].copy()
    for d in (grant, request):
        for k in ids[:-1]:
            token(d[k])
        pin(d["revision"])
    need(all(request[k] == grant[k] for k in ids))
    target = flat(request["path"])
    need(type(request["operation"]) is str and request["operation"] == "write"
         and not target.startswith("test_"))
    exp = grant["expires"]
    need(type(exp) is int and 0 < exp < 2**63)
    ops, paths = grant["operations"], grant["paths"]
    need(type(ops) is list and len(ops) == 2 and all(type(o) is str for o in ops)
         and set(ops) == {"read", "write"})
    need(type(paths) is list and len(paths) == 2 and len({flat(p) for p in paths}) == 2
         and target in paths)
    suite, = (p for p in paths if p != target)
    need(suite.startswith("test_"))
    return Scope(canonical(grant), canonical(request), exp, target, suite)


@dataclass(frozen=True, slots=True)
class Scope:
    grant: bytes
    request: bytes
    expires: int
    target: str
    suite: str


@dataclass(frozen=True, slots=True)
class Plan:
    # Trusted primary owner snapshot. The pins are loaded independently of the bytes.
    source: bytes
    tests: bytes
    source_pin: str
    tests_pin: str
    case_ids: tuple[str, ...]
    regression: str
    instance: str                 # durable grant instance, not actor-supplied
    controls: str                 # pinned verified worker/isolation policy digest


@dataclass(frozen=True, slots=True)
class Edit:
    # The proposer supplies only one line, never a path or a command.
    line: int
    before: str
    after: str


class Editor(Protocol):
    def propose(self, source: str, failing_case: str, attempt: int, /) -> Edit:
        """Local non-executing proposer over sanitized text only; never an authority."""
        ...


@dataclass(frozen=True, slots=True)
class Ticket:
    nonce: str
    scope: Scope
    plan_pin: str
    attempt: int                   # zero = reproduction
    image: str                     # digest over exact {path: UTF-8 text}


@dataclass(frozen=True, slots=True)
class Gate:
    # Fresh independent observation inside the trusted worker-entry or release fence.
    ticket: Ticket
    utc: int
    instance: str
    controls: str
    active: bool
    disposable: bool
    sanitized: bool
    original_intact: bool


@dataclass(frozen=True, slots=True)
class Verdict:
    # Owner-side authenticated case monitor, never project code or runner stdout.
    ticket: Ticket
    cases: tuple[tuple[str, str], ...]    # exactly one PASS or ASSERT_FAIL per expected ID


class ExistingWorker(Protocol):
    def run_check(self, state: object, files: dict[str, str], check: Literal["unittest"],
                  cancelled: Callable[[], bool], /) -> object:
        """Pinned native_mcp074.commands.run_check, injected from the host, no fallback."""
        ...


class Control(Protocol):
    """Owner-installed local backend, not an RPC client or project configuration."""
    def clock(self) -> int: ...
    def plan(self, scope: Scope, /) -> Plan:
        """Check exact current grant, durable stop/expiry, approval and manifest.
        Authorize BOTH paths for read, only target for edit. Return two immutable
        sanitized blobs, independently pinned case manifest and known regression.
        Do not grant privileges; missing evidence is an error.
        """
        ...
    def with_copy(self, t: Ticket, files: tuple[tuple[str, str], ...],
                  run: Callable[[Gate, object, Callable[[], bool]], None], /) -> None:
        """Own one non-reusable ticket and a local disposable private state dir.
        Verify exact content and candidate sanitation; unshared resources, fixed
        immutable checker and independent case observer. Under the launch fence
        call run ONCE; do not allow revocation/expiry races at worker ingress.
        Enforce cancellation and whole-process-tree limits while work is in flight.
        """
        ...
    def verdict(self, t: Ticket, /) -> Verdict:
        """Inspect protected terminal evidence for this invocation and exact files.
        Map outcomes to case IDs independently of project/tool assertions; reject
        interruption, skips, unexpected/extra tests, tests not reaching completion,
        timeout, error, altered source/tests and missing evidence.
        """
        ...
    def clean(self, t: Ticket, /) -> bool:
        """Reap whole process tree and independently prove ticket copy absent;
        also on partial creation. Quarantine uncertain state. Never reuse ticket.
        """
        ...
    def release(self, t: Ticket, patch_pin: str, verify: Callable[[Gate], None], /) -> None:
        """Atomic owner-side readiness decision only, NOT application: recheck
        both original-path manifests, grant/epoch, exact tested bytes and proof
        of cleanup. Invoke verify once under the same authoritative release fence.
        """
        ...


@dataclass(frozen=True, slots=True)
class Patch:
    path: str
    before: str
    after: str
    tests: str
    attempt: int
    diff: str


def text_file(raw):
    need(type(raw) is bytes and 0 < len(raw) <= 65536)
    s = raw.decode("utf-8")
    need(s.endswith("\n") and all(c in "\n\t" or c.isprintable() for c in s)
         and len(s.splitlines()) <= 2048 and all(len(x) <= 1024 for x in s.splitlines()))
    return s


def plan_pin(p, scope):
    need(type(p) is Plan)
    for raw, h in ((p.source, p.source_pin), (p.tests, p.tests_pin)):
        text_file(raw)
        need(pin(h) == digest(raw))
    token(p.instance)
    pin(p.controls)
    ids = p.case_ids
    need(type(ids) is tuple and 1 <= len(ids) <= 256
         and all(type(i) is str and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,191}", i)
                 for i in ids) and len(set(ids)) == len(ids))
    need(type(p.regression) is str and p.regression in ids)
    return digest(canonical([digest(scope.grant), digest(scope.request), p.instance, p.controls,
                             p.source_pin, p.tests_pin, ids, p.regression]))


def changed(source, edit):
    need(type(edit) is Edit and type(edit.line) is int)
    rows = source.split("\n")
    need(1 <= edit.line < len(rows))
    for value in (edit.before, edit.after):
        need(type(value) is str and 0 < len(value) <= 1024 and value.strip()
             and all(c == "\t" or c.isprintable() for c in value))
    need(rows[edit.line-1] == edit.before and edit.before != edit.after)
    rows[edit.line-1] = edit.after
    return text_file("\n".join(rows).encode("utf-8"))


def outcomes(v, t, p):
    need(type(v) is Verdict and v.ticket is t and type(v.cases) is tuple
         and len(v.cases) == len(p.case_ids))
    seen = {}
    for pair in v.cases:
        need(type(pair) is tuple and len(pair) == 2)
        case, state = pair
        need(type(case) is str and case in p.case_ids and case not in seen
             and type(state) is str and state in ("PASS", "ASSERT_FAIL"))
        seen[case] = state
    return {i for i, status in seen.items() if status != "PASS"}


def repair(grant: dict, request: dict, *, control: Control, worker: ExistingWorker,
           editor: Editor, attempts: int = 2) -> Patch:
    """Return one verified single-line diff or raise Denied; never apply to a project."""
    try:
        scope = scope_of(grant, request)
        need(type(attempts) is int and 1 <= attempts <= 3)
        low = -1

        def now():
            nonlocal low
            n = control.clock()
            need(type(n) is int and max(low, 0) <= n < scope.expires)
            low = n
            return n

        now()
        plan = control.plan(scope)
        binding = plan_pin(plan, scope)
        source, suite = text_file(plan.source), text_file(plan.tests)

        def gate(g, ticket):
            need(type(g) is Gate and g.ticket is ticket and type(g.utc) is int
                 and low <= g.utc <= now() and type(g.instance) is str and g.instance == plan.instance
                 and type(g.controls) is str and g.controls == plan.controls
                 and all(x is True for x in (g.active, g.disposable, g.sanitized, g.original_intact)))

        def check(candidate, attempt):
            now()
            files = ((scope.target, candidate), (scope.suite, suite))
            ticket = Ticket(uuid4().hex, scope, binding, attempt, digest(canonical(dict(files))))
            entered, returned, open_ = 0, False, True

            def invoke(g, state, cancelled):
                nonlocal entered, returned
                entered += 1
                need(open_ and entered == 1 and state is not None and callable(cancelled))
                gate(g, ticket)
                need(cancelled() is False)
                # Stdout/exit_code are deliberately NOT treated as proof of tests.
                worker.run_check(state, dict(files), "unittest", cancelled)
                need(cancelled() is False)
                returned = True

            try:
                control.with_copy(ticket, files, invoke)
                open_ = False
                need(entered == 1 and returned)
                failed = outcomes(control.verdict(ticket), ticket, plan)
            finally:
                open_ = False
                need(control.clean(ticket) is True)
            now()
            return ticket, failed

        _, failed = check(source, 0)
        need(failed == {plan.regression})
        tried = {plan.source_pin}
        for attempt in range(1, attempts + 1):
            now()
            candidate = changed(source, editor.propose(source, plan.regression, attempt))
            h = digest(candidate.encode("utf-8"))
            need(h not in tried)
            tried.add(h)
            ticket, failed = check(candidate, attempt)
            if failed:
                need(failed == {plan.regression})
                continue
            patch = "".join(difflib.unified_diff(source.splitlines(True), candidate.splitlines(True),
                            fromfile="a/"+scope.target, tofile="b/"+scope.target, n=0))
            need(bool(patch))
            # The output is pinned before the final freshness/cleanup check.
            result = Patch(scope.target, plan.source_pin, h, plan.tests_pin, attempt, patch)
            calls, ok, live = 0, False, True

            def seal(g):
                nonlocal calls, ok
                calls += 1
                need(live and calls == 1)
                gate(g, ticket)
                ok = True

            try:
                control.release(ticket, digest(patch.encode("utf-8")), seal)
            finally:
                live = False
            need(calls == 1 and ok)
            return result
    except Exception:
        pass
    raise Denied("repair unavailable")
