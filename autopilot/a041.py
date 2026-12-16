"""Correlate one already-delivered final reply with a trusted handoff (A041).

No inbox lookup, transport, signature scheme, artifact parsing or task transition.
The coordinator supplies the committed request, the *confirmed* destination,
current guard facts and the previous correlation receipt, if one exists.
"""

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Protocol


__all__ = (
    "Correlation", "CorrelationError", "CorrelationDenied", "CorrelationConflict",
    "ResponseVerifier", "correlate_response",
)

_IDS = ("task_id", "stage_id", "attempt_id", "request_id")
_REFERENCE = (*_IDS, "input_digest")
_ROUTE = ("profile_id", "chat_key", "window_id", "plugin_id", "session_id")
_TARGET = (*_ROUTE, "address", "sent_message_id")
_RESPONSE = (
    *_REFERENCE, *_ROUTE, "address", "reply_to", "message_id", "role", "final",
    "status", "body_digest", "signature",
)
_TERMINAL = ("SUCCEEDED", "FAILED", "REFUSED", "CANCELLED")
_DOMAIN = b"autopilot.a041.response.v1\0"


class CorrelationError(ValueError):
    """Malformed correlation input."""


class CorrelationDenied(CorrelationError):
    """Access, authenticity, finality or size prerequisites were not met."""


class CorrelationConflict(CorrelationError):
    """The response conflicts with the request, content or first receipt."""


class ResponseVerifier(Protocol):
    """Trusted, bounded offline verifier. Only literal True authenticates a reply."""

    def __call__(self, canonical: bytes, signature: bytes, /) -> bool: ...


@dataclass(frozen=True, slots=True)
class Correlation:
    """Detached request metadata, never a proof of execution or task success."""

    task_id: str
    stage_id: str
    attempt_id: str
    request_id: str
    input_digest: str
    status: str
    body_digest: str | None
    receipt_digest: str | None
    replayed: bool
    next_action: str | None


def _record(value: object, fields: tuple[str, ...]) -> dict:
    # Reject dynamic keys before a dictionary copy can rehash a sparse table.
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(key) is not str or key not in fields for key in value)):
        raise CorrelationError("expected a closed correlation record")
    return value.copy()


def _ids(record: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        value = record[key]
        if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
            raise CorrelationError("expected an opaque correlation identifier")


def _digest(value: object) -> None:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise CorrelationError("expected a lowercase SHA-256 digest")


def _destination(record: dict, message_key: str) -> None:
    _ids(record, (*_ROUTE, message_key))
    address = record["address"]
    # A039/A040 establish the destination. Do not normalize two addresses into one.
    if (type(address) is not str or not 1 <= len(address) <= 2048
            or not address.isprintable() or any(ch.isspace() for ch in address)):
        raise CorrelationError("invalid destination address")


def _envelope(reference: dict, target: dict, response: dict, body: bytes, limit: int) -> dict:
    reply = _record(response, _RESPONSE)
    _ids(reply, (*_IDS, "message_id"))
    _destination(reply, "reply_to")
    _digest(reply["input_digest"])
    _digest(reply["body_digest"])
    if any(reply[key] != reference[key] for key in _REFERENCE):
        raise CorrelationConflict("reply does not match the reserved request")
    if (any(reply[key] != target[key] for key in (*_ROUTE, "address"))
            or reply["reply_to"] != target["sent_message_id"]
            or reply["message_id"] == reply["reply_to"]):
        raise CorrelationConflict("reply is not a child of the confirmed destination message")
    if (type(reply["role"]) is not str or reply["role"] != "assistant"
            or reply["final"] is not True):
        raise CorrelationDenied("a final assistant response is required")
    if type(reply["status"]) is not str or reply["status"] not in _TERMINAL:
        raise CorrelationError("expected a terminal executor status")
    if type(reply["signature"]) is not bytes or not 1 <= len(reply["signature"]) <= 8192:
        raise CorrelationDenied("missing or malformed response signature")
    if type(body) is not bytes or not body:
        raise CorrelationError("expected nonempty immutable response bytes")
    if len(body) > limit:
        raise CorrelationDenied("response exceeds the byte budget")
    if hashlib.sha256(body).hexdigest() != reply["body_digest"]:
        raise CorrelationConflict("response bytes do not match the declared digest")
    return reply


def correlate_response(
    expected: dict, response: dict | None, *, target: dict, body: bytes | None,
    verify: ResponseVerifier, now_ms: int, deadline_ms: int, max_bytes: int,
    authorized: bool, draft_clear: bool, cancelled: bool,
    previous_receipt_digest: str | None = None,
) -> Correlation:
    """Authenticate and correlate one explicit final response; never search or send.

    expected is the A033/A034 reference: task_id, stage_id, attempt_id,
    request_id and input_digest. target is the trusted profile_id, chat_key,
    window_id, plugin_id, session_id, exact address and sent_message_id from
    an independently authenticated acceptance. Do not derive it from a reply.
    Supply current authorization (including ownership) and draft facts separately.

    Use closed, plain dictionaries and reject duplicate keys at decode time.
    response echoes the reference and destination, using reply_to in place
    of sent_message_id. It adds message_id, role='assistant', final=True,
    status (SUCCEEDED/FAILED/REFUSED/CANCELLED), SHA-256 body_digest and an
    opaque bytes signature. The verifier receives the domain prefix followed
    by compact, key-sorted UTF-8 JSON of every field except signature, and
    the detached signature. It must enforce its own time bound; now_ms is
    the coordinator's clock snapshot, not an assertion from the reply.

    Missing evidence or timeout means NEEDS_INPUT, not another send. COLLECT
    only authorizes the caller to consider these exact bytes for A034, never
    to skip its scope, freeze or independent verification checks. Serialize
    and journal receipt_digest per request before consumption; pass it back
    on recovery. It is not the A033 acknowledgment or A034 collection hash.
    """
    reference = _record(expected, _REFERENCE)
    _ids(reference, _IDS)
    _digest(reference["input_digest"])
    destination = _record(target, _TARGET)
    _destination(destination, "sent_message_id")
    if destination["sent_message_id"] == reference["request_id"]:
        raise CorrelationConflict("request ID cannot substitute for a sent message ID")
    if any(type(flag) is not bool for flag in (authorized, draft_clear, cancelled)):
        raise CorrelationError("expected boolean coordinator facts")
    if (type(now_ms) is not int or not 0 <= now_ms < 2**63
            or type(deadline_ms) is not int or not 1 <= deadline_ms < 2**63
            or type(max_bytes) is not int or not 1 <= max_bytes < 2**63):
        raise CorrelationError("invalid clock, deadline or response byte budget")
    if previous_receipt_digest is not None:
        _digest(previous_receipt_digest)
    if not callable(verify):
        raise CorrelationError("a response verifier is required")

    def unresolved(status: str, action: str) -> Correlation:
        return Correlation(**reference, status=status, next_action=action,
                           body_digest=None, receipt_digest=None, replayed=False)

    if cancelled:
        return unresolved("CANCELLED", "CANCELLED")
    if not authorized or not draft_clear:
        raise CorrelationDenied("confirmed access and a clear draft are required")
    if now_ms >= deadline_ms or (response is None and body is None):
        return unresolved("UNKNOWN", "NEEDS_INPUT")
    if response is None or body is None:
        raise CorrelationError("incomplete response evidence")

    reply = _envelope(reference, destination, response, body, max_bytes)
    signature = reply.pop("signature")
    encoded = json.dumps(reply, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    canonical = _DOMAIN + encoded.encode("utf-8")
    try:
        verified = verify(canonical, signature)
    except TimeoutError:
        return unresolved("UNKNOWN", "NEEDS_INPUT")
    except Exception:
        # Never expose adapter exceptions or treat them as retry authorization.
        verified = False
    if verified is not True:
        raise CorrelationDenied("response authenticity not confirmed")

    receipt = hashlib.sha256(canonical).hexdigest()
    replayed = previous_receipt_digest is not None
    if replayed and previous_receipt_digest != receipt:
        raise CorrelationConflict("conflicting response for a recorded request")
    return Correlation(**reference, status=reply["status"], body_digest=reply["body_digest"],
                       receipt_digest=receipt, replayed=replayed,
                       next_action=None if replayed else "COLLECT")
