"""Direct Dot handoff contract for a local test port, not a transport.

A033 owns authorization of the prepared stage, reservation and recovery.
This adapter pins the approved conversation, requires a fresh guard before
the one offer, and authenticates a transport receipt, never an agent result.
It cannot establish user consent, observe a browser or stop a stale writer.
"""

from collections.abc import Callable, Mapping
import json
import re
import sqlite3
from types import MethodType
from typing import Protocol

from autopilot.contracts import ConflictError, ContractError, Fence, PolicyError, canonical_json, digest
from autopilot.task_journal import append_event, history, transaction
from autopilot.action_reservations import lookup
from autopilot.task_ownership import assert_fence
from autopilot.stage_handoff import handoff_stage

__all__ = (
    "DirectPort", "DirectError", "DirectDenied", "DirectConflict", "handoff_direct",
)

_CHAT = ("profile_id", "origin", "window_id", "chat_key", "plugin_id", "address")
_TARGET = (*_CHAT, "session_id")
_ID = ("task_id", "stage_id", "attempt_id", "request_id", "input_digest")
_INTENT = "STAGE_HANDOFF_INTENT"
_RESERVED = "DIRECT_DOT_OFFER_RESERVED"
_VERIFIED = "DIRECT_DOT_RECEIPT_VERIFIED"
_ACK = "STAGE_HANDOFF_ACKNOWLEDGED"


class DirectError(ContractError):
    """Invalid direct handoff contract or unavailable ledger."""


class DirectDenied(DirectError, PolicyError):
    """No applicable approval, route, time or policy grant."""


class DirectConflict(DirectError, ConflictError):
    """Stale owner, changed preparation or inconsistent direct receipt."""


class DirectPort(Protocol):
    """Inject a bounded local fake. Neither operation may retry or reroute."""

    def offer(self, target: dict, packet: dict, *, deadline_ms: int) -> object:
        """Observe the detached A033 packet once; return a signed receipt or None."""
        ...

    def lookup(self, target: dict, identity: dict, *, deadline_ms: int) -> object:
        """Read only the original receipt. No new offer, draft or conversation."""
        ...


def _target(raw: dict) -> dict:
    if (type(raw) is not dict or len(raw) != len(_TARGET)
            or any(type(k) is not str or k not in _TARGET for k in raw)):
        raise DirectError("expected an exact direct conversation target")
    target = raw.copy()
    if any(type(s) is not str or not 1 <= len(s) <= 2048 or s.strip() != s
           or not s.isprintable() for s in target.values()):
        raise DirectError("invalid direct conversation target")
    # Only a structural check. The trusted guard must check the actual address.
    origin, address = target["origin"], target["address"]
    if (not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", origin)
            or not address.startswith(origin + "/") or "\\" in address):
        raise DirectDenied("address is not bound to the approved secure origin")
    return target


def _body(identity: dict, pin: str, status: str, message: str | None) -> dict:
    if type(status) is not str or status not in ("ACCEPTED", "REFUSED"):
        raise DirectError("not a direct handoff receipt")
    if status == "ACCEPTED":
        if type(message) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", message):
            raise DirectError("missing or invalid opaque message reference")
    elif message is not None:
        raise DirectError("a refused handoff cannot claim a sent message")
    return {
        **identity, "kind": "dot.direct.receipt.v1", "route": "direct", "target_digest": pin,
        "status": status, "sent_message_id": message,
    }


def _verified(raw: object, identity: dict, pin: str, verify: Callable) -> dict:
    if type(raw) is not dict or len(raw) != len(_ID) + 6:
        raise DirectError("invalid direct envelope")
    data = raw.copy()
    if any(type(k) is not str for k in data):
        raise DirectError("invalid direct envelope fields")
    signature = data.pop("signature", None)
    if type(signature) is not bytes or not 1 <= len(signature) <= 4096:
        raise DirectError("missing direct receipt signature")
    body = _body(identity, pin, data.get("status"), data.get("sent_message_id"))
    if any(v is not None and type(v) is not str for v in data.values()) or data != body:
        raise DirectConflict("receipt is not for this direct request and conversation")
    if verify(canonical_json(body).encode("utf-8"), signature) is not True:
        raise DirectDenied("unverified direct receipt")
    return body


def _evidence(
    db: sqlite3.Connection, identity: dict, pin: str, started: int, *, acknowledged: bool = False,
) -> tuple[bool, dict | None]:
    """A033 intent alone cannot imply that the direct port was ever eligible."""
    rows = [
        e for e in history(db, identity["task_id"])
        if e.kind in (_INTENT, _RESERVED, _VERIFIED, _ACK)
        and (e.payload.get("request_id") == identity["request_id"]
             or e.payload.get("attempt_id") == identity["attempt_id"])
    ]
    kinds = tuple(e.kind for e in rows)
    if (not rows or rows[0].payload != identity or rows[-1].at_ms > started
            or any(a.at_ms > b.at_ms for a, b in zip(rows, rows[1:]))):
        raise DirectConflict("missing or inconsistent direct handoff intent")
    if not acknowledged and kinds == (_INTENT,):
        return False, None
    if (kinds[:2] != (_INTENT, _RESERVED)
            or rows[1].payload != identity | {"target_digest": pin}):
        raise DirectConflict("missing or inconsistent direct reservation")
    if not acknowledged and len(rows) == 2:
        return True, None
    if kinds[2:] != ((_VERIFIED, _ACK) if acknowledged else (_VERIFIED,)):
        raise DirectConflict("missing or inconsistent authenticated receipt history")
    record = dict(rows[2].payload)
    checksum = record.pop("body_digest", None)
    body = _body(identity, pin, record.get("status"), record.get("sent_message_id"))
    if record != body or checksum != digest(body):
        raise DirectConflict("inconsistent authenticated receipt binding")
    return True, body


def handoff_direct(
    db: sqlite3.Connection, fence: Fence, *, expected_version: int, stage_id: str,
    attempt_id: str, request_id: str, policy: Mapping, proofs: Mapping,
    target: dict, approved_target_digest: str, port: DirectPort, guard: Callable,
    verify: Callable[[bytes, bytes], bool], clock_ms: Callable[[], int], deadline_ms: int,
) -> dict:
    """Request a direct-only handoff; use the same inputs and ID for recovery.

    The coordinator supplies a protected A012 ledger, A033 policy and proofs,
    and the digest from an independent connection approval, not from task text.
    The A015 binding must additionally contain direct_target_digest = A009
    digest(target), and chat_key must match. Target has exactly profile_id,
    origin, window_id, chat_key, plugin_id, address and session_id.

    guard(fence, chat, request_id, input_digest, deadline_ms=...) is a trusted
    readiness wrapper. chat is target without session_id. Return True only for
    a fresh authorized, active, exact profile/window/chat/plugin/address with
    no conflicting draft or busy chat. Guard readiness never grants consent.
    A lookup is metadata-only and cannot offer. All callbacks must respect
    the exclusive deadline and the owner lease; a clock check cannot preempt
    a blocked port. All times use the same trusted millisecond clock.

    A receipt echoes A033's five identity fields plus kind=dot.direct.receipt.v1,
    route=direct, target_digest, status, sent_message_id and signature (bytes).
    verify checks the canonical UTF-8 bytes of everything except signature.
    The safe opaque message ID is mandatory for ACCEPTED, null for REFUSED.
    The coordinator journal retains that ID but not target data or signatures.

    Returns the A033 record plus sent_message_id. receipt_digest covers the
    original A033 receipt only. ACCEPTED does not prove a reply, result or
    verification. NEEDS_INPUT requires a pause, not another offer. No error
    authorizes a retry under a new ID.
    """
    if not isinstance(db, sqlite3.Connection) or type(fence) is not Fence:
        raise DirectError("expected a direct ledger and owner fence")
    if type(stage_id) is not str or type(attempt_id) is not str:
        raise DirectError("invalid direct attempt reference")
    target = _target(target)
    pin = digest(target)
    if type(approved_target_digest) is not str or approved_target_digest != pin:
        raise DirectDenied("the exact conversation requires connection approval")
    if type(deadline_ms) is not int or not 0 < deadline_ms < 2**63:
        raise DirectError("invalid exclusive direct deadline")
    try:
        offer, read = port.offer, port.lookup
    except Exception:
        raise DirectError("missing local direct port") from None
    same_method = (type(offer) is MethodType and type(read) is MethodType
                   and offer.__self__ is read.__self__ and offer.__func__ is read.__func__)
    if (offer is read or same_method
            or not all(callable(f) for f in (offer, read, guard, verify, clock_ms))):
        raise DirectError("distinct offer and read ports and trusted checks are required")

    last_ms = 0

    def now() -> int:
        nonlocal last_ms
        try:
            tick = clock_ms()
        except Exception:
            raise DirectDenied("direct clock unavailable") from None
        if type(tick) is not int or not last_ms <= tick < deadline_ms:
            raise DirectDenied("direct deadline expired or clock invalid")
        last_ms = tick
        return tick

    def preparation() -> tuple:
        row = db.execute(
            """SELECT a.binding_json, a.number, t.version, t.state, t.config_json,
                      s.spec_json, o.workspace_key
               FROM attempts a JOIN tasks t ON t.task_id = a.task_id
               JOIN owners o ON o.task_id = t.task_id
               JOIN stages s ON s.task_id = a.task_id AND s.stage_id = a.stage_id
               WHERE a.task_id = ? AND a.stage_id = ? AND a.attempt_id = ?
                 AND a.status = 'OPEN' AND a.ended_ms IS NULL AND o.chat_key = ?
                 AND o.owner_id = ? AND o.generation = ? AND o.expires_ms >= ?""",
            (fence.task_id, stage_id, attempt_id, target["chat_key"],
             fence.owner_id, fence.generation, deadline_ms),
        ).fetchone()
        if row is None:
            raise DirectConflict("missing prepared attempt or insufficient chat lease")
        return tuple(row)

    def check_open(identity: dict) -> None:
        assert_fence(db, fence, now())
        entry = lookup(db, identity["request_id"])
        if (preparation() != initial or not entry or entry["status"] != "INTENT"
                or entry["action"] != "handoff_stage" or entry["attempt_id"] != attempt_id
                or entry["input_digest"] != identity["input_digest"]):
            raise DirectConflict("direct handoff is no longer current")

    def observe(identity: dict, raw: object) -> dict:
        check_open(identity)
        body = _verified(raw, identity, pin, verify)
        # Pin the signed message reference before A033 projects away this field.
        # If interrupted after this commit, only reconciliation may finish the ACK.
        with transaction(db):
            check_open(identity)
            reserved, prior = _evidence(db, identity, pin, started)
            if not reserved:
                raise DirectConflict("no direct reservation for this receipt")
            if prior is None:
                append_event(db, fence.task_id, _VERIFIED,
                             body | {"body_digest": digest(body)}, started)
            elif prior != body:
                raise DirectConflict("contradictory direct receipts")
            check_open(identity)
            if _evidence(db, identity, pin, started) != (True, body):
                raise DirectConflict("direct receipt did not persist")
        return identity | {"status": body["status"]}

    # A033 probes after any ambiguous callback. No same-call probe after
    # a failed guard, rejected signature, denial or ledger error.
    may_read = True

    def submit(packet: dict) -> dict | None:
        nonlocal may_read
        may_read = False
        identity = {k: packet[k] for k in _ID}
        check_open(identity)
        if (packet["route"] != "direct" or deadline_ms - started > packet["limits"]["time_s"] * 1000
                or _evidence(db, identity, pin, started)[0]):
            return None
        chat = {k: target[k] for k in _CHAT}
        if guard(fence, chat, request_id, identity["input_digest"], deadline_ms=deadline_ms) is not True:
            return None
        # Distinguish an eligible offer from an intent stopped at the guard.
        # This marker is not evidence that the callback ran or a message exists.
        with transaction(db):
            check_open(identity)
            if _evidence(db, identity, pin, started)[0]:
                raise DirectConflict("direct offer already reserved")
            append_event(db, fence.task_id, _RESERVED, identity | {"target_digest": pin}, started)
            check_open(identity)
            if _evidence(db, identity, pin, started) != (True, None):
                raise DirectConflict("direct reservation did not persist")
        check_open(identity)
        if db.in_transaction:
            return None
        try:
            raw = offer(target.copy(), packet, deadline_ms=deadline_ms)
        except TimeoutError:
            raw = None
        if raw is None:
            may_read = True
            return None
        return observe(identity, raw)

    def reconcile(identity: dict) -> dict | None:
        if not may_read:
            return None
        check_open(identity)
        reserved, saved = _evidence(db, identity, pin, started)
        if not reserved:
            return None
        if saved is not None:
            return identity | {"status": saved["status"]}
        if db.in_transaction:
            return None
        raw = read(target.copy(), identity.copy(), deadline_ms=deadline_ms)
        return observe(identity, raw) if raw is not None else None

    try:
        started = now()
        assert_fence(db, fence, started)
        initial = preparation()
        binding = json.loads(initial[0])
        facts = json.loads(canonical_json(proofs))
        if (type(binding) is not dict or type(facts) is not dict
                or binding.get("direct_target_digest") != pin
                or binding.get("chat_key") != target["chat_key"]
                or facts.get("binding_digest") != digest(binding)):
            raise DirectConflict("conversation is not pinned to this prepared attempt")
        if {"model", "reasoning_effort", "delegate", "delegation"}.intersection(binding):
            raise DirectDenied("direct preparation cannot select a model or delegation")
        result = handoff_stage(
            db, fence, expected_version=expected_version, stage_id=stage_id,
            attempt_id=attempt_id, request_id=request_id, policy=policy, proofs=facts,
            now_ms=started, submit=submit, reconcile=reconcile,
        )
        if result["status"] == "NEEDS_INPUT":
            return result | {"sent_message_id": None}
        identity = {k: result[k] for k in _ID}
        _, saved = _evidence(db, identity, pin, started, acknowledged=True)
        if saved is None or saved["status"] != result["status"]:
            raise DirectConflict("direct receipt and handoff status disagree")
        return result | {"sent_message_id": saved["sent_message_id"]}
    except DirectError:
        raise
    except PolicyError:
        raise DirectDenied("direct handoff denied by preparation or policy") from None
    except ConflictError:
        raise DirectConflict("direct owner, preparation or ledger conflict") from None
    except Exception:
        raise DirectError("invalid direct handoff inputs or unavailable ledger") from None
