"""Read-only chat preflight for a *fresh* A033 submit, never for reconciliation.

The only mutation is an A014 journal marker consuming one observation challenge.
No browser, composer text, network, signing key, send or clear operation here.
The caller must fence the actual action against the same target and editor
revision. A signed snapshot cannot prevent a later focus change or human edit.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Literal, Protocol
from urllib.parse import urlsplit

from autopilot.contracts import (
    ConflictError, ContractError, Event, Fence, PolicyError, canonical_json, digest,
)
from autopilot.task_journal import append_event, history, transaction
from autopilot.task_ownership import assert_fence

__all__ = [
    "ChatTarget", "ChatBinding", "DraftStamp", "ChatChallenge", "ChatObservation",
    "ChatObserver", "ChatAuthority", "ChatReadiness", "ChatGuard", "ChatGuardError",
    "ChatDenied", "ChatTimeout", "ChatConflict", "observation_message", "ownership_message",
]

_MARK = "CHAT_CHECK_STARTED"
_EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


class ChatGuardError(ContractError):
    """Missing or malformed evidence. Stop; never infer readiness."""


class ChatDenied(ChatGuardError, PolicyError):
    """The target, activity or draft is not positively authorized."""


class ChatTimeout(ChatGuardError):
    """The observation window elapsed or a port timed out."""


class ChatConflict(ChatGuardError, ConflictError):
    """Replay, stale intent or lost owner. Reconcile without resubmitting."""


@dataclass(frozen=True, slots=True, repr=False)
class ChatTarget:
    """Exact identifiers from approved calibration, not labels read from a page."""

    profile_id: str
    origin: str
    window_id: str
    chat_key: str
    plugin_id: str
    address: str


@dataclass(frozen=True, slots=True, repr=False)
class ChatBinding:
    fence: Fence
    target: ChatTarget
    request_id: str
    input_digest: str


@dataclass(frozen=True, slots=True, repr=False)
class DraftStamp:
    """Fingerprint of exact UTF-8 bytes, including whitespace. Require a revision
    which changes on every edit and cannot be reused after a reload or undo.
    """

    revision: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True, repr=False)
class ChatChallenge:
    request_id: str
    binding_digest: str
    started_ms: int
    deadline_ms: int


@dataclass(frozen=True, slots=True, repr=False)
class ChatObservation:
    """One coherent sample. Unknown or incomplete state is never empty."""

    request_id: str
    target: ChatTarget
    observed_ms: int
    authorized: bool
    active: bool
    busy: bool
    composer_ready: bool
    has_attachments: bool
    draft: DraftStamp


class ChatObserver(Protocol):
    def observe(
        self, target: ChatTarget, challenge: ChatChallenge,
    ) -> tuple[ChatObservation, bytes]:
        """Read only the already active approved target, or refuse before
        inspecting the composer. Never navigate, focus, interrupt or edit.
        Sign observation_message; include uploads and all non-text content
        in has_attachments. Refuse ambiguous editors, plugins or identities.
        Respect the deadline; no retries or cached observations.
        """
        ...


class ChatAuthority(Protocol):
    """Trusted coordinator ports, independent of observer and task text."""

    def approved(self, binding: ChatBinding) -> bool:
        """Check current consent, exact calibration, session and request binding."""
        ...

    def verify_observation(self, message: bytes, signature: bytes) -> bool:
        """Verify the trusted read-only observer's signature."""
        ...

    def verify_ownership(self, message: bytes, signature: bytes) -> bool:
        """Verify a separate writer's receipt for this exact revision.

        Only issued after a proven exclusive insertion into an empty editor,
        never on matching text, a page label or an observer's claim of ownership.
        """
        ...


@dataclass(frozen=True, slots=True, repr=False)
class ChatReadiness:
    """Ephemeral evidence, not a send capability or a delivery receipt."""

    request_id: str
    binding_digest: str
    observed_ms: int
    draft: DraftStamp
    state: Literal["EMPTY", "OWNED"]


def observation_message(challenge: ChatChallenge, sample: ChatObservation) -> bytes:
    """Canonical bytes covered by the observer signature."""
    return canonical_json({
        "domain": "a040.observation.v1", "challenge": asdict(challenge),
        "sample": asdict(sample),
    }).encode("utf-8")


def ownership_message(binding: ChatBinding, draft: DraftStamp) -> bytes:
    """Canonical bytes covered by the independent writer receipt."""
    return canonical_json({
        "domain": "a040.ownership.v1", "binding_digest": digest(asdict(binding)),
        "draft": asdict(draft),
    }).encode("utf-8")


def _number(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _text(value: object) -> bool:
    return (type(value) is str and 0 < len(value) <= 4096
            and value == value.strip() and value.isprintable())


def _sha(value: object) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _signature(value: object) -> bool:
    return type(value) is bytes and 0 < len(value) <= 4096


def _target(value: ChatTarget) -> None:
    if type(value) is not ChatTarget or not all(_text(v) for v in (
        value.profile_id, value.origin, value.window_id, value.chat_key,
        value.plugin_id, value.address,
    )):
        raise ChatGuardError("invalid or incomplete target")
    # Calibration owns the allowlist. Reject ambiguous or cross-origin bindings
    # here as well; never infer a chat ID from an address or a display name.
    url = urlsplit(value.address)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.port == 0 or value.origin != "https://" + url.netloc
            or not value.address.startswith(value.origin + "/")
            or "\\" in value.address or any(c.isspace() for c in value.address)):
        raise ChatGuardError("invalid calibrated address or origin")


def _binding(value: ChatBinding) -> None:
    if type(value) is not ChatBinding or type(value.fence) is not Fence:
        raise ChatGuardError("expected a fenced chat binding")
    _target(value.target)
    if (not _text(value.fence.owner_id) or not _number(value.fence.generation)
            or not value.fence.generation or not _sha(value.input_digest)
            or any(not _text(v) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", v)
                   for v in (value.fence.task_id, value.request_id))):
        raise ChatGuardError("invalid chat owner or request identity")


def _current(db: sqlite3.Connection, b: ChatBinding, now: int, marker: Event | None) -> int:
    """Inside A014 transaction, match both the lease *and* its actual chat key."""
    assert_fence(db, b.fence, now)
    row = db.execute(
        """SELECT a.stage_id, a.attempt_id, r.created_ms, o.expires_ms
           FROM owners o JOIN tasks t ON t.task_id = o.task_id
           JOIN attempts a ON a.task_id = t.task_id
           JOIN requests r ON r.attempt_id = a.attempt_id
           WHERE o.task_id = ? AND o.chat_key = ? AND t.state = 'RUNNING'
             AND a.status = 'OPEN' AND a.ended_ms IS NULL
             AND r.request_id = ? AND r.action = 'handoff_stage'
             AND r.status = 'INTENT' AND r.result_digest IS NULL
             AND r.input_digest = ? AND r.created_ms = r.updated_ms
             AND r.created_ms BETWEEN a.started_ms AND ?""",
        (b.fence.task_id, b.target.chat_key, b.request_id, b.input_digest, now),
    ).fetchone()
    if row is None:
        raise ChatConflict("chat lease or open handoff does not match")
    events = history(db, b.fence.task_id)
    if marker is not None:
        if not events or events.pop() != marker:
            raise ChatConflict("chat check or task changed during observation")
    if any(e.kind == _MARK and e.payload.get("request_id") == b.request_id for e in events):
        raise ChatConflict("chat check already consumed; reconcile the request")
    expected = {
        "task_id": b.fence.task_id, "stage_id": row[0], "attempt_id": row[1],
        "request_id": b.request_id, "input_digest": b.input_digest,
    }
    if (not events or events[-1].kind != "STAGE_HANDOFF_INTENT"
            or events[-1].at_ms != row[2] or events[-1].payload != expected):
        raise ChatConflict("a fresh committed handoff intent is required")
    return row[3]


def _call(port: Callable):
    try:
        return port()
    except TimeoutError:
        raise ChatTimeout("chat evidence timed out") from None
    except PermissionError:
        raise ChatDenied("chat access denied") from None
    except Exception:
        raise ChatGuardError("chat evidence unavailable") from None


def _sample(result: object) -> tuple[ChatObservation, bytes]:
    if (type(result) is not tuple or len(result) != 2
            or type(result[0]) is not ChatObservation or not _signature(result[1])):
        raise ChatGuardError("expected a signed observation")
    sample, signature = result
    _target(sample.target)
    draft = sample.draft
    if (not _text(sample.request_id) or not _number(sample.observed_ms)
            or type(draft) is not DraftStamp or not _text(draft.revision)
            or not _number(draft.size_bytes) or not _sha(draft.sha256)
            or (draft.size_bytes == 0) != (draft.sha256 == _EMPTY_SHA256)
            or any(type(flag) is not bool for flag in (
                sample.authorized, sample.active, sample.busy,
                sample.composer_ready, sample.has_attachments,
            ))):
        raise ChatGuardError("incomplete or inconsistent composer observation")
    # Detach the checked values before calling any further port.
    return replace(sample, target=replace(sample.target), draft=replace(draft)), signature


class ChatGuard:
    def __init__(
        self, db: sqlite3.Connection, *, observer: ChatObserver,
        authority: ChatAuthority, clock_ms: Callable[[], int],
    ):
        self._db = db
        self._observer = observer
        self._authority = authority
        self._clock = clock_ms

    def _time(self, deadline: int, minimum: int = 0) -> int:
        now = _call(self._clock)
        if not _number(now) or now < minimum:
            raise ChatGuardError("invalid or regressing coordinator clock")
        if now >= deadline:
            raise ChatTimeout("chat observation deadline expired")
        return now

    def check(
        self, binding: ChatBinding, *, deadline_ms: int, ownership_signature: bytes | None = None,
    ) -> ChatReadiness:
        """Once observation is attempted, even a timeout or refusal consumes it.

        Call only from the first A033 submit, using the same idle A012 connection.
        Supply a short absolute deadline on the lease clock. All injected ports
        must be bounded and trusted. An unexpected draft (even whitespace) or
        missing receipt stops the caller. Never clear, interrupt, retry or use
        this result after an editor, target, request or owner change.
        """
        try:
            _binding(binding)
            if not _number(deadline_ms):
                raise ChatGuardError("invalid observation deadline")
            if ownership_signature is not None and not _signature(ownership_signature):
                raise ChatGuardError("invalid writer receipt")
            fixed = replace(binding, target=replace(binding.target), fence=replace(binding.fence))
            return self._check(fixed, deadline_ms, ownership_signature)
        except ChatGuardError:
            raise
        except ConflictError:
            raise ChatConflict("chat owner or transaction is no longer current") from None
        except Exception:
            raise ChatGuardError("unable to validate chat state") from None

    def _check(self, b: ChatBinding, deadline: int, receipt: bytes | None) -> ChatReadiness:
        if _call(lambda: self._authority.approved(b)) is not True:
            raise ChatDenied("chat or request not approved")
        with transaction(self._db):
            start = self._time(deadline)
            deadline = min(deadline, _current(self._db, b, start, None))
            challenge = ChatChallenge(b.request_id, digest(asdict(b)), start, deadline)
            marker = append_event(self._db, b.fence.task_id, _MARK, {
                "request_id": b.request_id, "binding_digest": challenge.binding_digest,
            }, start)
            if _current(self._db, b, start, marker) < deadline:
                raise ChatConflict("chat lease shortened during reservation")

        # Only the successful, committed reservation reaches the read-only port.
        before = self._time(deadline, start)
        sample, signature = _sample(_call(
            lambda: self._observer.observe(replace(b.target), replace(challenge)),
        ))
        observed = self._time(deadline, before)
        if not before <= sample.observed_ms <= observed:
            raise ChatDenied("stale or future chat observation")
        message = observation_message(challenge, sample)
        if _call(lambda: self._authority.verify_observation(message, signature)) is not True:
            raise ChatDenied("unverified chat observation")
        if sample.request_id != b.request_id or sample.target != b.target:
            raise ChatDenied("wrong request, profile, window, plugin or chat")
        if not sample.authorized or not sample.active:
            raise ChatDenied("inactive or unauthorized chat")
        if sample.busy or not sample.composer_ready:
            raise ChatDenied("chat is busy or composer unavailable; do not interrupt")
        if sample.has_attachments:
            raise ChatDenied("non-text draft or pending upload; preserve it")

        draft = sample.draft
        if draft.size_bytes:
            if receipt is None or _call(
                lambda: self._authority.verify_ownership(ownership_message(b, draft), receipt),
            ) is not True:
                raise ChatDenied("foreign or unproven draft; preserve it")
            state = "OWNED"
        elif receipt is not None:
            raise ChatDenied("expected draft disappeared; reconcile without editing")
        else:
            state = "EMPTY"

        if _call(lambda: self._authority.approved(b)) is not True:
            raise ChatDenied("chat approval changed during observation")
        with transaction(self._db):
            now = self._time(deadline, observed)
            expires = _current(self._db, b, now, marker)
        self._time(min(deadline, expires), now)
        return ChatReadiness(
            b.request_id, challenge.binding_digest, sample.observed_ms, draft, state,
        )
