"""Private 0.7.5 candidate: strict, observational provider061 continuation guard.

No transport, permission persistence, execution or model discovery. Supply trusted
services explicitly. Both checks run under the provider's existing turn fence.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable, Literal, Protocol


class Refused(ValueError):
    """Fixed diagnostic only: never echo a prompt, payload, identifier or grant."""


def need(condition: bool, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _token(x: object) -> bool:
    return type(x) is str and bool(re.fullmatch(r"[a-zA-Z0-9_./:-]{1,256}", x))


def _helper(x: object) -> bool:
    return (_token(x) and len(x) <= 120 and not x.lower().startswith("direct:")
            and x.lower() not in ("unknown", "error", "helper_id", "none", "null",
                                  "undefined", "n/a", "unavailable"))


def _sha(x: object) -> bool:
    return type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x) is not None


def _completion(x: object) -> bool:
    return type(x) is str and x.startswith("chatcmpl-") and _sha(x[9:])


def _path(x: object) -> bool:
    return (_token(x) and ":" not in x
            and all(c not in ("", ".", "..") for c in x.split("/")))


@dataclass(frozen=True)
class Binding:
    owner: str
    actor: str
    project: str
    task: str
    revision: str
    path: str
    scope: str         # The authenticated, binding-specific provider scope
    remote: str        # Pinned transport target, not a title or a display name
    thread: str        # Exact channel/thread of that target


class Authority(Protocol):
    def active_grant(self, binding: Binding) -> dict | None:
        """Return the sole trusted durable active grant for this exact task, or None.
        Must verify revocation, isolation, sanitized copy, and operator controls.
        Must not take policy from request bodies, workspace code or model output.
        """


class Ledger(Protocol):
    def previous(self, scope: str, remote: str) -> tuple | None: ...
    def accept_helper(self, scope: str, remote: str, helper: str, expected: str) -> bool: ...


class Continuation061(Protocol):
    def __call__(self, body: dict, parts: tuple, prev: tuple, /) -> tuple: ...


@dataclass(frozen=True)
class Observation:
    """Trusted monitor record, NEVER deserialize from a provider/tool/model reply.

    transcript_sha binds the complete authorized transcript through this reply;
    input_sha covers just the messages actually delivered to the helper this turn.
    instance is a non-recycled native instance ID, not the relay's helper label.
    All hashes here use this module's compact canonical encoding.
    """
    binding: Binding
    grant_sha: str
    completion: str
    previous: str | None
    kind: Literal["fresh", "continue"]
    helper: str
    instance: str
    model_requested: str
    effort_requested: str
    input_sha: str
    answer_sha: str
    transcript_sha: str
    terminal: bool


class Monitor(Protocol):
    def completed(self, binding: Binding, completion: str) -> Observation | None:
        """Return independently observed, immutable native turn data for this key."""


@dataclass(frozen=True)
class Request:
    binding: Binding
    previous: str
    completion: str
    model: str
    effort: str
    # (role, content) pairs after provider061 prepare; strict text-only subset.
    messages: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Plan:
    expected_helper: str
    instance: str
    grant_sha: str
    request_sha: str
    prior_sha: str
    new_input_sha: str


@dataclass(frozen=True)
class Evidence:
    helper: str
    instance: str
    domain: Literal["offline_fixture", "independent_host"]
    model_requested: str
    effort_requested: str
    # A matched identity, recalled fact or command-line label cannot fill these.
    served_model: None = None
    served_effort: None = None
    serving_runtime: None = None


class Guard:
    def __init__(self, *, authority: Authority, ledger: Ledger,
                 continuation: Continuation061, monitor: Monitor,
                 utc_seconds: Callable[[], int],
                 domain: Literal["offline_fixture", "independent_host"]):
        need(domain in ("offline_fixture", "independent_host"), "unknown evidence domain")
        self._authority, self._ledger, self._check = authority, ledger, continuation
        self._monitor, self._now, self._domain = monitor, utc_seconds, domain

    def _grant(self, b: Binding) -> str:
        need(type(b) is Binding and all(_token(x) for x in
             (b.owner, b.actor, b.project, b.task, b.revision, b.scope, b.remote, b.thread))
             and _path(b.path), "invalid binding")
        now, g = self._now(), self._authority.active_grant(b)
        fields = ("owner", "actor", "project", "task", "revision")
        need(type(g) is dict and set(g) == {*fields, "expires", "operations", "paths"}
             and all(g[f] == getattr(b, f) for f in fields), "grant unavailable")
        need(type(now) is int and 0 <= now and type(g["expires"]) is int
             and now < g["expires"], "grant expired or clock unavailable")
        for field, validator, expected in (("operations", _token, "helper.resume"),
                                           ("paths", _path, b.path)):
            vals = g[field]
            need(type(vals) is list and all(validator(v) for v in vals)
                 and len(set(vals)) == len(vals) and expected in vals, "outside grant")
        return digest(g)

    def _obs(self, b: Binding, ident: str, g: str, r: Request) -> Observation:
        o = self._monitor.completed(b, ident)
        need(type(o) is Observation and o.terminal is True and o.binding == b
             and o.completion == ident and o.grant_sha == g
             and _helper(o.helper) and _token(o.instance)
             and o.model_requested == r.model and o.effort_requested == r.effort
             and all(_sha(x) for x in (o.input_sha, o.answer_sha, o.transcript_sha))
             and ((o.kind == "fresh" and o.previous is None)
                  or (o.kind == "continue" and _completion(o.previous)
                      and o.previous != ident)), "independent observation unavailable")
        return o

    @staticmethod
    def _parts(r: Request) -> tuple:
        need(type(r) is Request and _completion(r.previous) and _completion(r.completion)
             and r.previous != r.completion, "invalid completion binding")
        need(r.model == "gpt-6.2-astra" and r.effort in
             ("low", "medium", "high", "xhigh", "max", "ultra"), "unsupported settings")
        need(type(r.messages) is tuple and len(r.messages) >= 3, "full history required")
        msgs = []
        for m in r.messages:
            need(type(m) is tuple and len(m) == 2 and type(m[0]) is str
                 and m[0] in ("system", "developer", "user", "assistant")
                 and type(m[1]) is str and bool(m[1]), "unsupported message")
            msgs.append({"role": m[0], "content": m[1]})
        need(msgs[-2]["role"] == "assistant" and msgs[-1]["role"] == "user",
             "expected one new user turn")
        return msgs, {}, {"type": "text"}, r.model, r.effort

    def _plan(self, r: Request) -> Plan:
        parts = self._parts(r)
        b = r.binding
        g = self._grant(b)
        prev = self._ledger.previous(b.scope, b.remote)
        msgs = parts[0]
        need(type(prev) is tuple and len(prev) == 8 and type(prev[0]) is int
             and prev[0] == len(msgs) - 1 and _sha(prev[1]) and _sha(prev[2])
             and _helper(prev[3]) and prev[4] == r.previous
             and type(prev[5]) in (int, bool) and prev[5] == 0,
             "no matching provider context")
        # Use the actual provider061 algorithm, with its OWN legacy digest.
        # Do not substitute our canonical hash or permit a fresh fallback.
        cfg, resume = self._check({"model": r.model, "reasoning_effort": r.effort},
                                  parts, prev)
        need(resume is True and type(cfg) is list
             and cfg == [{}, {"type": "text"}, "auto", True, r.model, r.effort]
             and cfg[3] is True, "provider refused continuation")
        prior = self._obs(b, r.previous, g, r)
        need(prior.helper == prev[3] and prior.transcript_sha == digest(msgs[:-1])
             and prior.answer_sha == digest(msgs[-2]["content"]), "prior context mismatch")
        return Plan(prior.helper, prior.instance, g,
                    digest([b.__dict__, r.previous, r.completion, r.model, r.effort, msgs]),
                    prior.transcript_sha, digest(msgs[-1:]))

    def prepare(self, r: Request) -> Plan:
        """Refuse before allowing the host to build a continuation-only prompt."""
        try:
            return self._plan(r)
        except Refused:
            raise
        except Exception:
            raise Refused("continuation check unavailable") from None

    def finish(self, r: Request, plan: Plan, *, relay_helper: str, answer: str) -> Evidence:
        """Call before streaming/exposure/commit, ONCE, under the same host fence.
        No buffered payload becomes verified on a partial or unknown observation.
        """
        try:
            current = self._plan(r)
            need(type(plan) is Plan and current == plan, "stale continuation plan")
            need(_helper(relay_helper) and relay_helper == current.expected_helper
                 and type(answer) is str and bool(answer), "invalid relay result")
            o = self._obs(r.binding, r.completion, current.grant_sha, r)
            msgs = self._parts(r)[0]
            need(o.kind == "continue" and o.previous == r.previous
                 and o.helper == relay_helper and o.instance == current.instance
                 and o.input_sha == current.new_input_sha and o.answer_sha == digest(answer)
                 and o.transcript_sha == digest([*msgs, {"role": "assistant", "content": answer}]),
                 "continuation evidence mismatch")
            need(self._grant(r.binding) == current.grant_sha, "grant changed")
            need(self._ledger.accept_helper(r.binding.scope, r.binding.remote, relay_helper,
                                            current.expected_helper) is True,
                 "provider rejected helper")
            return Evidence(relay_helper, o.instance, self._domain, r.model, r.effort)
        except Refused:
            raise
        except Exception:
            raise Refused("continuation check unavailable") from None
