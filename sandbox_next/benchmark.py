"""Passive matched-latency recorder. No transports, I/O, credentials, or submissions."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from time import perf_counter_ns
from typing import Callable, Protocol

PATHS = ("raw-dot", "desktop", "browser", "full-hermes")
MODES = ("auto-direct", "auto-helper", "manual-astra")
TEMPS = ("cold", "warm")
ERRORS = ("timeout", "cancelled", "unsupported", "not-started", "transport",
          "wrong-answer", "unverified", "protocol", "unknown")
MAX_BYTES = 1 << 20


def _check(ok: bool, code: str) -> None:
    if not ok:
        raise ValueError(code)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hex(value: object, size: int = 64) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{%d}" % size, value) is not None


def _uint(n: object, limit: int = 2**63 - 1) -> bool:
    return type(n) is int and 0 <= n <= limit


@dataclass(frozen=True)
class Case:
    workload_sha256: str
    logical_bytes: int
    answer_sha256: str

    def __post_init__(self):
        _check(_hex(self.workload_sha256) and _hex(self.answer_sha256)
               and _uint(self.logical_bytes, MAX_BYTES) and self.logical_bytes > 0, "case")

    @classmethod
    def from_fixture(cls, workload: dict, expected: str) -> Case:
        # Only sanitized, bounded JSON fixtures. Ban tuples, non-string keys and
        # implicit coercions (Python's json.dumps otherwise admits numeric keys).
        def valid(obj, depth=0):
            if depth > 64:
                return False
            if type(obj) is dict:
                return all(type(k) is str and valid(v, depth+1) for k, v in obj.items())
            if type(obj) is list:
                return all(valid(v, depth+1) for v in obj)
            return obj is None or type(obj) in (str, bool, int, float)
        _check(type(workload) is dict and workload and valid(workload), "workload")
        _check(type(expected) is str and bool(expected.strip()), "oracle")
        raw = json.dumps(workload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
        answer = expected.encode("utf-8")
        _check(len(answer) <= MAX_BYTES, "oracle-size")
        return cls(_sha(raw), len(raw), _sha(answer))


@dataclass(frozen=True)
class Trial:
    run: str
    case: Case
    config_sha256: str
    repeat: int
    path: str
    mode: str
    temperature: str

    @property
    def key(self) -> str:
        # Case/route/temperature form part of the key; never derive it from a prompt.
        return ":".join((self.run, self.case.workload_sha256, str(self.repeat),
                         self.path, self.mode, self.temperature))


def _plan(run, cases, repeats, config):
    _check(_hex(run, 32) and _hex(config), "run-or-config")
    _check(type(cases) is tuple and 0 < len(cases) <= 64
           and all(type(c) is Case for c in cases), "cases")
    _check(len({c.workload_sha256 for c in cases}) == len(cases), "duplicate-case")
    _check(_uint(repeats) and 0 < repeats and len(cases)*repeats*24 <= 8192, "plan-size")
    cells = tuple((path, mode) for path in PATHS for mode in MODES)
    for rep in range(repeats):
        for i, case in enumerate(cases):
            shift = (rep+i) % len(cells)
            for path, mode in cells[shift:] + cells[:shift]:
                for temperature in TEMPS:
                    yield Trial(run, case, config, rep+1, path, mode, temperature)


@dataclass(frozen=True)
class Evidence:
    """Trusted host evidence, not fields read out of a model reply or a log."""
    trial_key: str
    workload_sha256: str
    config_sha256: str
    actual_path: str
    actual_mode: str
    actual_temperature: str
    paired_cold_key: str | None
    wire_request_bytes: int | None


class EvidencePort(Protocol):
    def lookup(self, trial_key: str) -> Evidence | None:
        """Read host-owned verified observations; no active probe/side effects."""
        ...


def _dist(values):
    xs = sorted(v for v in values if v is not None)
    def rank(p):
        return xs[(p*len(xs) + 99)//100 - 1] if xs else None
    return {"n": len(xs), "p50": rank(50), "p95": rank(95)}


class Harness:
    """Single-observer, single-clock session; one attempt per scheduled slot.

    Call begin at local request entry, before enqueue/submit. All observations
    must use the same serialized host event loop. Key guards reject stale
    callbacks. finish is the real terminal observation, not a reconstruction.
    """
    def __init__(self, *, run: str, cases: tuple[Case, ...], repeats: int,
                 config_sha256: str, evidence: EvidencePort,
                 clock: Callable[[], int] = perf_counter_ns):
        self.plan = tuple(_plan(run, cases, repeats, config_sha256))
        _check(callable(clock) and callable(getattr(evidence, "lookup", None)), "adapters")
        self._clock, self._port = clock, evidence
        self._rows, self._active, self._last = [], None, -1

    def _time(self):
        n = self._clock()
        _check(_uint(n) and n >= self._last, "invalid-monotonic-clock")
        self._last = n
        return n

    @property
    def next_trial(self) -> Trial | None:
        i = len(self._rows)
        return self.plan[i] if i < len(self.plan) else None

    def begin(self, key: str) -> None:
        t = self.next_trial
        _check(self._active is None and t is not None and key == t.key, "not-next")
        self._active = dict(key=key, start=self._time(), enq=None, deq=None,
                            first=None, size=0, digest=hashlib.sha256())

    def _current(self, key):
        a = self._active
        _check(a is not None and key == a["key"], "inactive-or-stale")
        return a

    def queued(self, key: str):
        a = self._current(key)
        _check(a["enq"] is None and a["first"] is None, "queue-order")
        a["enq"] = self._time()

    def dequeued(self, key: str):
        a = self._current(key)
        _check(a["enq"] is not None and a["deq"] is None and a["first"] is None, "queue-order")
        a["deq"] = self._time()

    def content(self, key: str, delta: str):
        """Pass only observed answer-bearing deltas. No padding/labels/role frames."""
        a = self._current(key)
        _check(a["enq"] is None or a["deq"] is not None, "still-queued")
        _check(type(delta) is str and 0 < len(delta) <= MAX_BYTES, "delta")
        now = self._time()
        data = delta.encode("utf-8")
        _check(a["size"] + len(data) <= MAX_BYTES, "response-size")
        a["digest"].update(data)
        a["size"] += len(data)
        if a["first"] is None and delta.strip():
            a["first"] = now

    def _commit(self, key, now, status, first, wire, observed):
        a, t = self._current(key), self.next_trial
        assert t is not None
        row = dict(key=t.key, config_sha256=t.config_sha256, workload_sha256=t.case.workload_sha256,
                   repeat=t.repeat, path=t.path, mode=t.mode, temperature=t.temperature,
                   status=status, logical_bytes=t.case.logical_bytes, wire_request_bytes=wire,
                   response_bytes=a["size"] if status == "ok" else None,
                   first_content_ns=first-a["start"] if first is not None else None,
                   complete_ns=now-a["start"] if status == "ok" else None,
                   elapsed_ns=now-a["start"], queue_ns=a["deq"]-a["enq"] if a["deq"] is not None else None,
                   first_source=observed)
        self._rows.append(row)
        self._active = None

    def fail(self, key: str, code: str):
        self._current(key)
        _check(type(code) is str and code in ERRORS, "unknown-error-code")
        self._commit(key, self._time(), code, None, None, None)

    def finish(self, key: str, *, terminal_only_answer: str | None = None):
        a, t = self._current(key), self.next_trial
        now = self._time()  # stamp terminal before verification, metadata or aggregation
        assert t is not None
        def reject(code):
            self._commit(key, now, code, None, None, None)
        if a["enq"] is not None and a["deq"] is None:
            return reject("protocol")
        if terminal_only_answer is not None:
            if a["size"] or type(terminal_only_answer) is not str or len(terminal_only_answer) > MAX_BYTES:
                return reject("protocol")
            try:
                raw = terminal_only_answer.encode("utf-8")
            except UnicodeEncodeError:
                return reject("protocol")
            if len(raw) > MAX_BYTES:
                return reject("protocol")
            a["digest"].update(raw)
            a["size"] = len(raw)
            a["first"] = now if terminal_only_answer.strip() else None
        if a["first"] is None or a["digest"].hexdigest() != t.case.answer_sha256:
            return reject("wrong-answer")
        previous = None
        if t.temperature == "warm":
            cold = self._rows[-1]
            if cold["status"] != "ok":
                return reject("unverified")
            previous = cold["key"]
        try:
            e = self._port.lookup(key)
        except Exception:
            return reject("unverified")
        if (type(e) is not Evidence or e.trial_key != key or e.workload_sha256 != t.case.workload_sha256
            or e.config_sha256 != t.config_sha256 or e.actual_path != t.path
            or e.actual_mode != t.mode or e.actual_temperature != t.temperature
            or e.paired_cold_key != previous or
            not (e.wire_request_bytes is None or _uint(e.wire_request_bytes))):
            return reject("unverified")
        self._commit(key, now, "ok", a["first"], e.wire_request_bytes,
                     "terminal-only" if terminal_only_answer is not None else "observed-content")

    def report(self) -> dict:
        """Nearest-rank quantiles on verified successes only; explicit denominators."""
        cells, pairs = {}, {}
        for trial in self.plan:
            group = (trial.case.workload_sha256, trial.path, trial.mode)
            cell = cells.setdefault(group+(trial.temperature,), {"planned": 0, "rows": []})
            cell["planned"] += 1
            pairs.setdefault(group, [])
        for r in self._rows:
            g = (r["workload_sha256"], r["path"], r["mode"])
            cells[g+(r["temperature"],)]["rows"].append(r)
        for i in range(1, len(self._rows), 2):
            c, w = self._rows[i-1:i+1]
            if c["status"] == w["status"] == "ok":
                g = (c["workload_sha256"], c["path"], c["mode"])
                pairs[g].append((w["first_content_ns"]-c["first_content_ns"],
                                 w["complete_ns"]-c["complete_ns"]))
        summary = []
        for (case, path, mode, temp), cell in cells.items():
            rows = cell["rows"]
            ok = [r for r in rows if r["status"] == "ok"]
            entry = dict(workload_sha256=case, path=path, mode=mode, temperature=temp,
                         planned=cell["planned"], recorded=len(rows), verified=len(ok),
                         pending=cell["planned"]-len(rows),
                         errors=dict(Counter(r["status"] for r in rows if r["status"] != "ok")))
            for k in ("first_content_ns", "complete_ns", "queue_ns", "wire_request_bytes",
                      "response_bytes", "logical_bytes"):
                entry[k] = _dist(r[k] for r in ok)
            summary.append(entry)
        matches = [dict(workload_sha256=g[0], path=g[1], mode=g[2], complete_pairs=len(p),
                        warm_minus_cold_first_ns=_dist(a for a, _ in p),
                        warm_minus_cold_complete_ns=_dist(b for _, b in p))
                   for g, p in pairs.items()]
        # Compare each path with raw Dot within the exact same repetition. Comparing
        # two unrelated success-only percentiles would hide disjoint failures.
        by_slot = {(r["workload_sha256"], r["repeat"], r["path"], r["mode"], r["temperature"]): r
                   for r in self._rows if r["status"] == "ok"}
        cross = {}
        for t in self.plan:
            if t.path == "raw-dot":
                continue
            g = (t.case.workload_sha256, t.path, t.mode, t.temperature)
            aligned = cross.setdefault(g, [])
            raw = by_slot.get((g[0], t.repeat, "raw-dot", t.mode, t.temperature))
            actual = by_slot.get((g[0], t.repeat, t.path, t.mode, t.temperature))
            if raw is not None and actual is not None:
                aligned.append((actual["first_content_ns"]-raw["first_content_ns"],
                                actual["complete_ns"]-raw["complete_ns"]))
        versus_raw = [dict(workload_sha256=g[0], path=g[1], mode=g[2], temperature=g[3],
                           complete_pairs=len(p), first_ns=_dist(a for a, _ in p),
                           complete_ns=_dist(b for _, b in p)) for g, p in cross.items()]
        return dict(schema="dot.benchmark.matched.v1", config_sha256=self.plan[0].config_sha256,
                    run=self.plan[0].run, planned=len(self.plan), recorded=len(self._rows),
                    complete=len(self._rows) == len(self.plan), rows=[dict(r) for r in self._rows],
                    cells=summary, paired=matches, path_minus_raw=versus_raw)
