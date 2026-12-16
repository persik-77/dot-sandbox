"""One local authority, pinned sessions, bounded single-flight direct requests."""

from collections.abc import Callable
from dataclasses import dataclass, fields
import hashlib
import re
from threading import Event, Lock
import time
from typing import Protocol

from . import _protocol as wire


@dataclass(frozen=True, slots=True, repr=False)
class Session:
    """Trusted configuration, never supplied by a chat body or discovered here."""

    session_id: str
    profile_id: str
    chat_key: str
    window_id: str
    plugin_id: str
    origin: str
    address: str
    model: str  # explicit local API label, not a selection of a direct Dot model


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    session: Session
    request_id: str
    input_digest: str  # SHA-256 of exact incoming body bytes


@dataclass(frozen=True, slots=True, repr=False)
class Reply:
    request: Request
    content: str


class Backend(Protocol):
    """Trusted bounded local ports; must honor the deadline and session fence."""

    sessions: tuple[Session, ...]

    def reserve(self, request: Request, *, deadline_ms: int) -> bool:
        """Atomically claim a fresh ID and persist intent; never replay an offer."""
        ...

    def ready(self, request: Request, *, deadline_ms: int) -> bool:
        """Check consent and exact current target, empty draft and idle chat."""
        ...

    def complete(self, request: Request, messages: tuple[tuple[str, str], ...], *,
                 deadline_ms: int, cancelled: Callable[[], bool]) -> Reply:
        """Recheck the fence, offer once and correlate an authenticated reply."""
        ...


def _valid_session(item, bearer):
    if type(item) is not Session or not all(wire.identifier(v) for v in (
            item.session_id, item.profile_id, item.chat_key, item.window_id,
            item.plugin_id, item.model)):
        return False
    # Match the narrow A039 approved-address subset without a Core dependency.
    origin, address = item.origin, item.address
    if (type(origin) is not str or len(origin) > 261 or not origin.startswith("https://")
            or type(address) is not str or len(address) > 2048
            or not address.startswith(origin + "/")
            or any(bearer in getattr(item, field.name) for field in fields(item))):
        return False
    labels = origin[8:].split(".")
    return (len(labels) >= 2 and bool(re.fullmatch(r"[a-z]{2,63}", labels[-1]))
            and all(not label.startswith("xn--")
                    and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in labels)
            and all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.~-]+", part)
                    for part in address[len(origin) + 1:].split("/")))


def _sessions(backend, bearer):
    if backend is None:
        return {}
    try:
        sessions = backend.sessions
        if (type(sessions) is tuple and 1 <= len(sessions) <= 64
                and all(callable(getattr(backend, name)) for name in ("reserve", "ready", "complete"))
                and all(_valid_session(s, bearer) for s in sessions)
                and len({s.session_id for s in sessions}) == len(sessions)
                and len({s.chat_key for s in sessions}) == len(sessions)
                and len({s.address for s in sessions}) == len(sessions)):
            return {s.session_id: s for s in sessions}
    except Exception:
        pass
    raise ValueError("Invalid local backend or ambiguous session configuration.")


def _now_ms():
    return time.monotonic_ns() // 1_000_000


def _check_cancel(event):
    if event.is_set():
        raise wire.Problem(499, "cancelled", "Request cancelled.")


def _check(event, deadline):
    _check_cancel(event)
    if _now_ms() >= deadline:
        raise wire.Problem(504, "timeout", "Backend deadline expired; reconcile before retry.")


def _call(event, deadline, operation, *args, **kwargs):
    # Even a backend exception shaped like a protocol error is untrusted.
    try:
        return operation(*args, **kwargs)
    except TimeoutError:
        problem = wire.Problem(504, "timeout", "Local backend timed out; reconcile before retry.")
    except PermissionError:
        problem = wire.Problem(403, "refused", "The local backend refused the operation.")
    except Exception:
        problem = wire.Problem(502, "backend_error", "Local backend failed; reconcile before retry.")
    # A failing callback or descriptor can consume the whole budget too.
    _check(event, deadline)
    raise problem


def _port(backend, name, event, deadline):
    # Resolving a property is itself backend code. Sanitize its faults, then
    # recheck immediately before the callback, not just before looking it up.
    _check_cancel(event)
    operation = _call(event, deadline, getattr, backend, name)
    _check(event, deadline)
    if not callable(operation):
        raise wire.Problem(502, "backend_error", "Local backend unavailable.")
    return operation


def _advance(source):
    try:
        return False, next(source)
    except StopIteration as end:
        return True, end.value


class _Output:
    """One HTTP response. Never send a second status after a partial write."""

    def __init__(self, send):
        if not callable(send):
            raise TypeError("A local output callback is required.")
        self.send = send
        self.started = False

    def write(self, data, status=None, headers=None):
        self.started = True
        try:
            if self.send(status, headers, data) is True:
                return
        except Exception:
            pass
        raise wire.Problem(499, "disconnected", "Response delivery interrupted.")


def _pump(source, request, bearer, output, event, deadline):
    """Emit authenticated deltas, never a stop frame before a bound receipt."""
    close = _call(event, deadline, getattr, source, "close", None)
    invalid = wire.Problem(502, "invalid_stream", "Invalid or incomplete backend stream.")
    if not callable(close):
        raise invalid
    disconnected = False
    try:
        base = wire.identity(request.request_id, request.session.model)
        pieces = []
        pending = ""
        size = 0

        def emit(text):
            if not text:
                return
            _check(event, deadline)
            if not output.started:
                output.write(wire.chunk(base, {"role": "assistant"}), 200, {
                    "Content-Type": "text/event-stream",
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                })
            _check(event, deadline)
            output.write(wire.chunk(base, {"content": text}))
            _check(event, deadline)

        while True:
            _check(event, deadline)
            final, part = _call(event, deadline, _advance, source)
            _check(event, deadline)
            if (type(part) is not Reply or part.request is not request
                    or type(part.content) is not str):
                raise invalid
            if final:
                # A normal EOF, mismatched receipt or empty transcript is not success.
                if (not pieces or part.content != "".join(pieces)
                        or not wire.valid_text(part.content)):
                    raise invalid
                break
            text = part.content
            if not text or len(text) > wire.LIMIT or "\x00" in text or len(pieces) >= 4096:
                raise invalid
            try:
                size += len(text.encode("utf-8"))
            except UnicodeError:
                raise invalid from None
            if size > wire.LIMIT:
                raise invalid
            pieces.append(text)
            # Retain exactly the suffix that might complete the local bearer
            # in a later delta. A *split* occurrence must never reach the sink.
            pending += text
            if bearer in pending:
                raise invalid
            keep = min(len(pending), len(bearer) - 1)
            while keep and not pending.endswith(bearer[:keep]):
                keep -= 1
            cut = len(pending) - keep
            emit(pending[:cut])
            pending = pending[cut:]
    except wire.Problem as problem:
        disconnected = problem.code == "disconnected"
        raise
    finally:
        # Always close the producer, but a secondary cleanup fault cannot
        # reverse the sink's already-failed handoff or change its 499 outcome.
        try:
            _call(event, deadline, close)
        except wire.Problem:
            if not disconnected:
                raise
    emit(pending)
    return 200, None, wire.finish(base)


class _Bridge:
    bind = "127.0.0.1"  # requirement on the embedding host, NOT a listening socket
    auth_required = True
    _capacity = 4096
    _timeout_ms = 30_000

    def __init__(self, token, backend):
        if type(token) is not str or not wire.TOKEN.fullmatch(token):
            raise ValueError("A local 64-character lowercase hex bearer is required.")
        self._key = hashlib.sha256(token.encode("ascii")).digest()
        self._sessions = _sessions(backend, token)
        self._backend = backend
        self._lock = Lock()
        self._seen: set[str] = set()
        self._active: dict[str, tuple[str, Event]] = {}
        self._unresolved: set[str] = set()

    def handle(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        """Accept only a complete request from a trusted local framing adapter."""
        return self._dispatch(method, path, headers, body, http=False)

    def handle_http(self, method: str, path: str, headers: tuple[tuple[str, str], ...],
                    body: bytes) -> tuple[int, dict, bytes]:
        """Local HTTP client boundary. Pass unmerged pairs, never a flattened mapping."""
        return self._dispatch(method, path, headers, body, http=True)

    def stream_http(self, method: str, path: str, headers: tuple[tuple[str, str], ...],
                    body: bytes, *, send: Callable) -> int:
        """Deliver to send(status, headers, bytes) -> True, synchronously.

        On continuation status and headers are None. A non-200 local outcome
        after SSE starts means abort, not a second HTTP response. Do not retry.
        """
        output = _Output(send)
        status, fields, data = self._dispatch(method, path, headers, body, http=True,
                                              output=output)
        if not output.started:
            try:
                output.write(data, status, fields)
            except wire.Problem as problem:
                return problem.status
        return status

    def _dispatch(self, method, path, headers, body, *, http, output=None):
        try:
            fields, bearer = wire.authenticate(headers, self._key, http=http)
            sid, rid = wire.route(method, path, fields, body)
            if http and body and "content-length" not in fields:
                raise wire.Problem(400, "length", "Content length required.")
            if path == wire.MODELS:
                return wire.models({s.model for s in self._sessions.values()})
            if self._backend is None:
                raise wire.Problem(503, "not_configured", "No local backend configured.")
            session = self._sessions.get(sid)
            if session is None:
                raise wire.Problem(404, "session", "Unknown session.")
            if bearer in rid:
                raise wire.Problem(400, "identity", "Invalid request identifier.")
            if path != wire.CHAT:
                return self._cancel(sid, rid)
            model, messages, stream = wire.parse(body)
            if model != session.model:
                raise wire.Problem(404, "model", "Model not available in this session.")
            if any(bearer in text for _, text in messages):
                raise wire.Problem(400, "messages", "Invalid or unsupported text completion.")
            request = Request(session, rid, hashlib.sha256(body).hexdigest())
            return self._deliver(request, messages, stream, bearer, output)
        except wire.Problem as problem:
            return wire.error(problem)
        except Exception:
            return wire.error(wire.Problem(500, "unavailable", "Local handler unavailable."))

    def _cancel(self, sid, rid):
        with self._lock:
            active = self._active.get(sid)
            if active is None or active[0] != rid:
                raise wire.Problem(404, "not_active", "No matching active request.")
            active[1].set()
        # This is only a cooperative cancellation request, never proof of rollback.
        return wire.response(202, {"id": rid, "status": "cancelling"})

    def _claim(self, sid, rid):
        with self._lock:
            if rid in self._seen:
                raise wire.Problem(409, "replay", "Request ID already claimed.")
            if sid in self._unresolved:
                raise wire.Problem(409, "reconcile", "Session needs independent reconciliation.")
            if sid in self._active:
                raise wire.Problem(409, "busy", "Session already in use.")
            if len(self._seen) >= self._capacity:
                raise wire.Problem(503, "capacity", "Request ledger full; no IDs evicted.")
            event = Event()
            self._seen.add(rid)
            self._active[sid] = rid, event
            return event

    def _deliver(self, request, messages, stream, bearer, output=None):
        sid = request.session.session_id
        deadline = _now_ms() + self._timeout_ms
        event = self._claim(sid, request.request_id)
        offered = prepared = False
        progressive = output is not None and stream
        try:
            if progressive:
                # Streaming is explicit on both sides. A missing provider
                # must never trigger a second, buffered offer.
                operation = _call(event, deadline, getattr, self._backend, "stream", None)
                _check(event, deadline)
                if not callable(operation):
                    raise wire.Problem(503, "not_streaming", "Streaming backend unavailable.")
            reserve = _port(self._backend, "reserve", event, deadline)
            if _call(event, deadline, reserve, request, deadline_ms=deadline) is not True:
                _check(event, deadline)
                raise wire.Problem(409, "reservation", "Fresh reservation not established.")
            ready = _port(self._backend, "ready", event, deadline)
            if _call(event, deadline, ready, request, deadline_ms=deadline) is not True:
                _check(event, deadline)
                raise wire.Problem(403, "not_ready", "Local session not authorized and ready.")

            # No lock over external code. From invocation onward a failed
            # response may conceal an action and requires reconciliation.
            if not progressive:
                operation = _port(self._backend, "complete", event, deadline)
            else:
                _check(event, deadline)
            offered = True
            reply = _call(event, deadline, operation, request, messages,
                          deadline_ms=deadline, cancelled=event.is_set)
            if progressive:
                result = _pump(reply, request, bearer, output, event, deadline)
            else:
                _check(event, deadline)
                try:
                    valid = (type(reply) is Reply and reply.request is request
                             and wire.valid_text(reply.content) and bearer not in reply.content)
                except UnicodeError:
                    valid = False
                if not valid:
                    raise wire.Problem(502, "invalid_reply", "Invalid or unbound local reply.")
                result = wire.completion(request.request_id, request.session.model, reply.content, stream)
            prepared = True
        except wire.Problem as problem:
            result = wire.error(problem)
        finally:
            # Commit under the same lock as cancellation. Fence first so
            # even a clock failure cannot free an uncertain session.
            with self._lock:
                del self._active[sid]
                if offered:
                    self._unresolved.add(sid)
                if prepared:
                    _check(event, deadline)
                    if output is None:
                        self._unresolved.remove(sid)
        _check_cancel(event)
        if prepared and output is not None:
            # Cancellation has lost at the commit point. Keep the chat fenced
            # through the synchronous terminal write, without holding the lock.
            _check(event, deadline)
            if progressive:
                output.write(result[2])
            else:
                output.write(result[2], result[0], result[1])
            with self._lock:
                _check(event, deadline)
                self._unresolved.remove(sid)
        return result


def create_bridge(*, token: str, backend: Backend | None) -> _Bridge:
    """Create one isolated handler. None gives authenticated empty discovery only."""
    return _Bridge(token, backend)
