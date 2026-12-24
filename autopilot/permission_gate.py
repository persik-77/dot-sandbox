"""Opt-in Hermes permission boundary; no built-in tools or execution.

Bind a gate to a trusted session and draft. Submit one already assembled
and schema-checked function call at a time. Tool names, arguments, text
and tool output are never permissions. The host owns the durable journal,
policy, confirmation, signature verification, deadlines and final action.
"""

from dataclasses import dataclass, field
import hashlib
import json
import math
import re
from threading import Lock
from typing import Protocol


__all__ = (
    "HermesHost", "HermesGate", "ToolRequest", "Decision", "Receipt",
    "HermesError", "Refused", "Replay", "Unavailable", "OutcomeUnknown",
)


class HermesError(ValueError):
    """Invalid or ambiguous tool call."""


class Refused(HermesError):
    """Permission or binding missing; do not dispatch."""


class Replay(Refused):
    """A consumed call ID must never trigger another action."""


class Unavailable(Refused):
    """Host checks did not complete; no action was submitted."""


class OutcomeUnknown(HermesError):
    """Submission may have taken effect. Reconcile at the host; never retry."""


@dataclass(frozen=True, slots=True)
class ToolRequest:
    session_id: str
    draft_id: str
    call_id: str
    name: str
    arguments: str = field(repr=False)

    @property
    def digest(self) -> str:
        # Bind the original wire argument string, not a coerced JSON value.
        parts = ["hermes-tool-v1", self.session_id, self.draft_id,
                 self.call_id, self.name, self.arguments]
        text = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Decision:
    """Only Hermes can assert both permission and satisfied consent."""

    digest: str
    allowed: bool
    consent_satisfied: bool
    signature: bytes = field(default=b"", repr=False)


@dataclass(frozen=True, slots=True)
class Receipt:
    digest: str
    status: str
    content: str = field(default="", repr=False)


class HermesHost(Protocol):
    """Trusted, deadline-bounded adapter. Never source this from a message."""

    def reserve_once(self, request: ToolRequest) -> bool:
        """Commit a fresh (session_id, call_id) intent; false on any reuse."""
        ...

    def review(self, request: ToolRequest) -> Decision:
        """Check registered schema, scope, active draft, policy and consent."""
        ...

    def verify_signature(self, request: ToolRequest, decision: Decision) -> bool:
        """Authenticate the full decision for this exact, current request."""
        ...

    def dispatch_once(self, request: ToolRequest, decision: Decision) -> Receipt:
        """Recheck approval, expiry, cancellation and ownership at use.

        Atomically consume the single-use grant. Return DENIED or CANCELLED
        only if no action occurred, or OK with the bound output. Unknown
        outcomes must never be treated as denials or as retry permission.
        """
        ...


def _identifier(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise HermesError("invalid Hermes identifier")
    return value


def _record(raw: object, fields: tuple[str, ...]) -> dict:
    if type(raw) is dict:
        data = raw.copy()
        if (len(data) == len(fields)
                and all(type(k) is str and k in fields for k in data)):
            return data
    raise HermesError("expected a structured Hermes function call")


def _unique(pairs: list) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _finite(number: str) -> float:
    value = float(number)
    if not math.isfinite(value):
        raise ValueError
    return value


def _parse_call(raw: dict, session_id: str, draft_id: str) -> ToolRequest:
    call = _record(raw, ("id", "type", "function"))
    if type(call["type"]) is not str or call["type"] != "function":
        raise HermesError("only function calls are accepted")
    fn = _record(call["function"], ("name", "arguments"))
    name, args = fn["name"], fn["arguments"]
    if type(name) is not str or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise HermesError("invalid function name")
    if type(args) is not str or len(args) > 65536:
        raise HermesError("expected bounded JSON arguments")
    try:
        if len(args.encode("utf-8")) > 65536:
            raise ValueError
        data = json.loads(args, object_pairs_hook=_unique, parse_float=_finite,
                          parse_constant=_finite)
        if type(data) is not dict:
            raise ValueError
        # Reject escaped lone surrogate code points, even inside object keys.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError, OverflowError):
        raise HermesError("expected unambiguous UTF-8 JSON object arguments") from None
    return ToolRequest(session_id, draft_id, _identifier(call["id"]), name, args)


def _check(read):
    try:
        return read()
    except TimeoutError:
        raise Unavailable("Hermes permission check timed out") from None
    except Exception:
        raise Unavailable("Hermes permission check unavailable") from None


class HermesGate:
    """One trusted binding. Do not construct it from model-provided fields."""

    def __init__(self, host: HermesHost, *, session_id: str, draft_id: str,
                 enabled: bool = False):
        if type(enabled) is not bool:
            raise HermesError("Hermes enablement must be boolean")
        self._session = _identifier(session_id)
        self._draft = _identifier(draft_id)
        self._enabled = enabled
        self._host = host
        self._lock = Lock()
        self._seen: set[str] = set()

    def submit(self, call: dict, *, session_id: str, draft_id: str) -> Receipt:
        """Accept only a bound function call and a fresh, verified host grant.

        Reuse is forbidden even after refusal, timeout, lost receipt or
        changed arguments. A new ID always requires a new host decision.
        """
        if self._enabled is not True:
            raise Refused("Hermes tools disabled")
        if _identifier(session_id) != self._session or _identifier(draft_id) != self._draft:
            raise Refused("foreign Hermes session or draft")
        request = _parse_call(call, session_id, draft_id)
        digest = request.digest
        # Consume locally before callbacks, including reentrant callbacks.
        # The host reservation extends this protection across instances.
        with self._lock:
            if request.call_id in self._seen:
                raise Replay("Hermes call already seen")
            if len(self._seen) >= 4096:
                raise Refused("Hermes gate capacity exhausted")
            self._seen.add(request.call_id)

        host = self._host
        fresh = _check(lambda: host.reserve_once(request))
        if fresh is False:
            raise Replay("Hermes call already reserved")
        if fresh is not True:
            raise Unavailable("Hermes intent not confirmed")
        decision = _check(lambda: host.review(request))
        if (type(decision) is not Decision or type(decision.digest) is not str
                or decision.digest != digest or decision.allowed is not True
                or decision.consent_satisfied is not True):
            raise Refused("Hermes permission or consent not granted")
        if (type(decision.signature) is not bytes
                or not 1 <= len(decision.signature) <= 4096
                or _check(lambda: host.verify_signature(request, decision)) is not True):
            raise Refused("Hermes approval not authenticated")
        return self._dispatch(request, decision, digest)

    def _dispatch(self, request: ToolRequest, decision: Decision, digest: str) -> Receipt:
        try:
            receipt = self._host.dispatch_once(request, decision)
        except Exception:
            raise OutcomeUnknown("Hermes outcome unknown; reconcile without retry") from None
        if (type(receipt) is not Receipt or type(receipt.digest) is not str
                or receipt.digest != digest or type(receipt.status) is not str
                or type(receipt.content) is not str):
            raise OutcomeUnknown("missing or unbound Hermes receipt")
        if receipt.status in ("DENIED", "CANCELLED") and receipt.content == "":
            raise Refused("Hermes refused at point of use")
        if receipt.status != "OK":
            raise OutcomeUnknown("unconfirmed Hermes outcome")
        # A051 cannot deliver oversized or malformed UTF-8 content as a tool
        # message. A dispatch already happened: do not classify this as denial.
        try:
            if len(receipt.content) <= 65536 and len(receipt.content.encode("utf-8")) <= 65536:
                return receipt
        except UnicodeError:
            pass
        raise OutcomeUnknown("undeliverable Hermes receipt; reconcile without retry")
