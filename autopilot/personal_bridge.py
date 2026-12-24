"""Opt-in personal Bridge: compose A039 and A041 with a protected direct port.

No transport, configuration discovery, browser access or delegation here.
A public Bridge install neither includes nor imports this optional adapter.
"""

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import hmac
import re
import time
from typing import Protocol

from bridge import Reply, Request, Session, create_bridge
from bridge._protocol import LIMIT, TOKEN, identifier, valid_text
from autopilot import browser_calibration, reply_correlation


@dataclass(frozen=True, slots=True, repr=False)
class Acceptance:
    """From the independently authenticated direct receipt, never the reply."""

    request: Request
    task_id: str
    stage_id: str
    attempt_id: str
    sent_message_id: str


class DirectCoordinator(Protocol):
    """Bounded, trusted operations. Missing evidence is never permission to repeat."""

    def reserve(self, request: Request, *, deadline_ms: int) -> bool:
        """Durable atomic ID + session + body-digest claim. Fence uncertain work."""
        ...

    def guard(self, request: Request, target: browser_calibration.BrowserTarget, *, deadline_ms: int) -> bool:
        """Require current consent, ownership, exact active target and clear draft."""
        ...

    def offer_once(self, request: Request, target: browser_calibration.BrowserTarget,
                   messages: tuple[tuple[str, str], ...], *, deadline_ms: int,
                   cancelled: Callable[[], bool]) -> Acceptance:
        """Recheck readiness, idle state, cancellation and ownership atomically.
        Offer direct only. Bind the independent authenticated receipt to request.
        """
        ...

    def read_reply(self, accepted: Acceptance, *, deadline_ms: int,
                   cancelled: Callable[[], bool]) -> tuple[dict, bytes]:
        """Read only the original signed A041 envelope and exact response bytes."""
        ...

    def commit_receipt(self, accepted: Acceptance, receipt: reply_correlation.Correlation, *,
                       deadline_ms: int, cancelled: Callable[[], bool]) -> bool:
        """Persist first evidence once under current ownership; refuse any replay."""
        ...


def _contains_bearer(content, digest):
    # Mirror the outer handler's rejection *before* committing the receipt.
    # Check overlapping candidates, without retaining the bearer itself.
    for match in re.finditer(f"(?=({TOKEN.pattern}))", content):
        candidate = hashlib.sha256(match[1].encode("ascii")).digest()
        if hmac.compare_digest(candidate, digest):
            return True
    return False


def _now():
    return time.monotonic_ns() // 1_000_000


def _check(deadline, cancelled):
    if cancelled():
        raise PermissionError
    now = _now()
    if now >= deadline:
        raise TimeoutError
    return now


def _calibration_clock(started):
    # A039 derives its absolute deadline from its first clock sample. Include
    # the time spent constructing the calibrator in the outer Bridge budget.
    yield started
    while True:
        yield _now()


class _Journal:
    """Optional second fence, one private file per immutable personal binding.

    All writes are single SQLite statements in autocommit. The direct host
    remains responsible for authorization and its own atomic delivery log.
    """

    def __init__(self, db, session, target):
        import sqlite3

        if type(db) is not sqlite3.Connection or db.isolation_level is not None:
            raise ValueError("expected a dedicated autocommit connection")
        self.db = db
        if (db.in_transaction or not db.execute("PRAGMA database_list").fetchone()[2]
                or db.execute("PRAGMA busy_timeout").fetchone()[0] != 0
                or db.execute("PRAGMA synchronous").fetchone()[0] < 2
                or db.execute("PRAGMA journal_mode").fetchone()[0] in ("memory", "off")):
            raise ValueError("expected a durable, non-waiting file connection")

        # Every component is already validated as a nonempty ASCII field
        # without NUL. Do not retain raw routes, prompts, replies or credentials.
        binding = (session.session_id, session.profile_id, session.chat_key,
                   session.window_id, session.plugin_id, session.origin, session.address,
                   session.model, target.browser_id, target.tab_id)
        digest = hashlib.sha256(b"personal.v1\0" + "\0".join(binding).encode("ascii")).digest()
        db.execute("""CREATE TABLE IF NOT EXISTS personal_binding_v1 (
                      slot INTEGER PRIMARY KEY CHECK(slot=1), digest BLOB NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO personal_binding_v1 VALUES (1, ?)", (digest,))
        if db.execute("SELECT digest FROM personal_binding_v1 WHERE slot=1").fetchone()[0] != digest:
            raise ValueError("personal binding changed")
        db.execute("""CREATE TABLE IF NOT EXISTS personal_requests_v1 (
                      rid BLOB PRIMARY KEY NOT NULL, input_digest TEXT NOT NULL,
                      state TEXT NOT NULL CHECK(state IN ('claimed','pending','confirmed')),
                      receipt TEXT UNIQUE)""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS personal_single_pending_v1
                      ON personal_requests_v1(state) WHERE state='pending'""")

    def _write(self, sql, request, *params):
        if self.db.in_transaction or self.db.isolation_level is not None:
            raise ValueError("journal must commit independently")
        rid = hashlib.sha256(request.request_id.encode("ascii")).digest()
        result = self.db.execute(sql, (*params, rid, request.input_digest))
        return not self.db.in_transaction and result.rowcount == 1

    def claim(self, request):
        return self._write("""
            INSERT OR IGNORE INTO personal_requests_v1(rid, input_digest, state)
            SELECT ?, ?, 'claimed' WHERE NOT EXISTS (
                SELECT 1 FROM personal_requests_v1 WHERE state='pending')""", request)

    def start(self, request):
        return self._write("""
            UPDATE OR IGNORE personal_requests_v1 SET state='pending'
            WHERE rid=? AND input_digest=? AND state='claimed'""", request)

    def confirm(self, request, receipt):
        return self._write("""
            UPDATE personal_requests_v1 SET state='confirmed', receipt=?
            WHERE rid=? AND input_digest=? AND state='pending'""", request, receipt.receipt_digest)


class _Personal:
    def __init__(self, session, target, coordinator, make_calibrator, verifier, bearer_digest):
        self.sessions = (session,)
        self.target = target
        self.coordinator = coordinator
        self.make_calibrator = make_calibrator
        self.verify = verifier
        self._bearer_digest = bearer_digest
        self.journal = None

    def reserve(self, request, *, deadline_ms):
        if self.journal is not None:
            if not self.journal.claim(request):
                return False
            if _now() >= deadline_ms:
                raise TimeoutError
        return self.coordinator.reserve(request, deadline_ms=deadline_ms)

    def ready(self, request, *, deadline_ms):
        consent = self.coordinator.guard(request, self.target, deadline_ms=deadline_ms)
        if consent is not True:
            return False
        started = _now()
        remaining = deadline_ms - started
        if remaining <= 0:
            raise TimeoutError
        try:
            calibrator = self.make_calibrator(_calibration_clock(started).__next__)
            calibrator.calibrate(
                self.target, authorized=consent, request_id=request.request_id,
                input_digest=request.input_digest, timeout_ms=remaining,
            )
        except browser_calibration.CalibrationTimeout:
            raise TimeoutError from None
        except browser_calibration.CalibrationDenied:
            return False
        return True

    def complete(self, request, messages, *, deadline_ms, cancelled):
        def guard():
            _check(deadline_ms, cancelled)
            current = self.coordinator.guard(request, self.target, deadline_ms=deadline_ms)
            _check(deadline_ms, cancelled)
            if current is not True:
                raise PermissionError
            return current

        def invoke(operation, *args):
            # Also check after resolving the callback and before invoking it.
            _check(deadline_ms, cancelled)
            result = operation(*args, deadline_ms=deadline_ms, cancelled=cancelled)
            _check(deadline_ms, cancelled)
            return result

        guard()
        if self.journal is not None:
            if not self.journal.start(request):
                raise PermissionError
            # The journal has now committed intent. Recheck before any offer.
            guard()
        accepted = invoke(self.coordinator.offer_once, request, self.target, messages)
        if (type(accepted) is not Acceptance or accepted.request is not request
                or not all(map(identifier, (accepted.task_id, accepted.stage_id,
                                            accepted.attempt_id, accepted.sent_message_id)))
                or accepted.sent_message_id == request.request_id):
            raise ValueError("unbound direct acceptance")
        guard()
        envelope, body = invoke(self.coordinator.read_reply, accepted)
        current = guard()
        reference = dict(task_id=accepted.task_id, stage_id=accepted.stage_id,
                         attempt_id=accepted.attempt_id, request_id=request.request_id,
                         input_digest=request.input_digest)
        target = {key: getattr(request.session, key) for key in
                  ("profile_id", "chat_key", "window_id", "plugin_id", "session_id", "address")}
        target["sent_message_id"] = accepted.sent_message_id
        receipt = reply_correlation.correlate_response(
            reference, envelope, target=target, body=body, verify=self.verify,
            now_ms=_check(deadline_ms, cancelled), deadline_ms=deadline_ms,
            max_bytes=LIMIT, authorized=current, draft_clear=current,
            cancelled=cancelled(),
        )
        if receipt.status == "UNKNOWN":
            raise TimeoutError
        if receipt.status != "SUCCEEDED" or receipt.next_action != "COLLECT" or receipt.replayed:
            raise ValueError("unconfirmed direct response")
        content = body.decode("utf-8")
        if not valid_text(content) or _contains_bearer(content, self._bearer_digest):
            raise ValueError("invalid direct text")
        guard()
        if invoke(self.coordinator.commit_receipt, accepted, receipt) is not True:
            raise ValueError("response receipt not committed")
        # A committed receipt is evidence, not permission to publish text.
        # The approved chat or consent can change while commit is in flight.
        guard()
        if self.journal is not None:
            if not self.journal.confirm(request, receipt):
                raise ValueError("response journal not confirmed")
            guard()
        return Reply(request, content)


def create_personal_bridge(*, token: str, session: Session, target: browser_calibration.BrowserTarget,
                           coordinator: DirectCoordinator, observer: browser_calibration.ReadOnlyBrowser,
                           claim_observation: Callable[[str], bool],
                           verify_observation: Callable[[bytes, bytes], bool],
                           verify_response: reply_correlation.ResponseVerifier, journal=None):
    """Bind a direct session to an exact target. Optional journal: dedicated
    file-backed SQLite connection, isolation_level=None, timeout=0. The host
    owns its lifetime and must reopen the same protected file on restart.
    """
    pinned = ("profile_id", "origin", "window_id", "chat_key", "plugin_id", "address")
    if (type(session) is not Session or type(target) is not browser_calibration.BrowserTarget
            or type(token) is not str or TOKEN.fullmatch(token) is None
            or not all(map(callable, (verify_response, verify_observation, claim_observation)))
            or not callable(getattr(observer, "observe", None))
            or not all(callable(getattr(coordinator, name, None)) for name in
                       ("reserve", "guard", "offer_once", "read_reply", "commit_receipt"))
            or any(type(getattr(target, k)) is not str or getattr(target, k) != getattr(session, k)
                   for k in pinned)
            or any(not identifier(value) or token in value
                   for value in (target.browser_id, target.tab_id))):
        raise ValueError("personal binding is incomplete or inconsistent")

    def make_calibrator(clock):
        return browser_calibration.BrowserCalibrator(
            observer, verify=verify_observation, claim_once=claim_observation, clock_ms=clock,
        )

    digest = hashlib.sha256(token.encode("ascii")).digest()
    backend = _Personal(session, target, coordinator, make_calibrator, verify_response, digest)
    handler = create_bridge(token=token, backend=backend)
    if journal is not None:
        backend.journal = _Journal(journal, session, target)
    return handler
