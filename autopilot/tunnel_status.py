"""A038: one read-only observation of an already owned tunnel.

No client startup, discovery, network code, keys, browser or MCP operations.
Only the trusted coordinator may supply a session pin and a probe. A positive
result describes a point in time; it does not authorize a call or a handoff.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
import re
from threading import Lock
from typing import Protocol

from autopilot.contracts import CheckStatus, ConflictError, ContractError, PolicyError

__all__ = (
    "TunnelSession", "TunnelProbe", "ConnectProbe", "TunnelReadiness",
    "Readiness", "TunnelError", "TunnelConflict", "TunnelDenied",
)


class TunnelError(ContractError):
    """Invalid local request, clock configuration or adapter contract."""


class TunnelConflict(TunnelError, ConflictError):
    """An observation is in progress or the request ID has been spent."""


class TunnelDenied(TunnelError, PolicyError):
    """Unsafe listener or exhausted local observation budget."""


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# Same restricted listener grammar as remote.connect.HEALTH_URL. Never accept
# a hostname, resolve a name, pass a URL to a backend or follow a redirect.
_LISTENER = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?")


def _identifier(value: object) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _counter(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value < 2**63


@dataclass(frozen=True, slots=True)
class TunnelSession:
    """Trusted owner plus the live journal label, PID, start ticks and listener.

    session_id is the per-launch label from sessions.journal, not a tunnel
    credential. The observer must verify current ownership and proc_identity,
    rather than replay the journal or copy the expected pin.
    """

    session_id: str
    owner_id: str
    pid: int = field(repr=False)
    start: str = field(repr=False)
    health_url: str = field(repr=False)
    port: int = field(init=False, repr=False)

    def __post_init__(self):
        if (not _identifier(self.owner_id) or type(self.session_id) is not str
                or not re.fullmatch(r"run-[A-Za-z0-9_]{1,124}", self.session_id)
                or not _counter(self.pid, 2) or type(self.start) is not str
                or not re.fullmatch(r"[0-9]{1,20}", self.start)):
            raise TunnelError("Invalid tunnel owner or process identity")
        match = _LISTENER.fullmatch(self.health_url) if type(self.health_url) is str else None
        if not match or int(match[1]) > 65535:
            raise TunnelDenied("Expected a pinned loopback health listener")
        object.__setattr__(self, "port", int(match[1]))


class TunnelProbe(Protocol):
    """Trusted read-only port. Both operations must honor the absolute deadline."""

    def current(self, *, deadline_ms: int) -> TunnelSession | None:
        """Observe the current live session independently; None means inactive."""
        ...

    def ready(self, port: int, *, deadline_ms: int) -> bool:
        """Check BOTH control-plane polling and local readiness, not just liveness."""
        ...


@dataclass(frozen=True, slots=True)
class ConnectProbe:
    """Adapt injected Core-compatible functions without installing a backend.

    observe() checks the active owner and process. ready_fn(port) has the
    remote.connect.ready contract: True only after a successful control-plane
    poll with no consecutive failures AND a positive readyz response. Supply
    the corresponding rejection exception class. run_until(deadline_ms, fn)
    must enforce the deadline for one call, without retries or detached work;
    a socket timeout alone is not an end-to-end deadline. No default live I/O.
    """

    observe: Callable[[], TunnelSession | None] = field(repr=False)
    ready_fn: Callable[[int], bool] = field(repr=False)
    run_until: Callable[[int, Callable], object] = field(repr=False)
    rejected: type[Exception] = field(default=PermissionError, repr=False)

    def __post_init__(self):
        if (not all(map(callable, (self.observe, self.ready_fn, self.run_until)))
                or not isinstance(self.rejected, type)
                or not issubclass(self.rejected, Exception) or self.rejected is Exception
                or issubclass(self.rejected, TimeoutError)):
            raise TunnelError("Expected bounded read-only callbacks and a rejection type")

    def current(self, *, deadline_ms: int) -> TunnelSession | None:
        return self.run_until(deadline_ms, self.observe)

    def ready(self, port: int, *, deadline_ms: int) -> bool:
        if type(port) is not int or not 1 <= port <= 65535:
            raise TunnelDenied("Invalid loopback health port")
        try:
            return self.run_until(deadline_ms, partial(self.ready_fn, port))
        except TimeoutError:
            raise
        except self.rejected:
            raise PermissionError("Control plane refused the tunnel") from None


@dataclass(frozen=True, slots=True)
class Readiness:
    """Local diagnostic only. Never accept this object as proof from a peer."""

    request_id: str
    session_id: str
    owner_id: str
    status: CheckStatus
    reason: str
    checked_ms: int | None

    def __bool__(self) -> bool:
        return self.status is CheckStatus.PASSED


class TunnelReadiness:
    """One bounded, sequential gate per coordinator; no cached successes.

    The coordinator supplies a monotonic millisecond clock and a finite
    request budget. It owns durable intent/receipt journaling, authentication
    and replay protection across restarts. IDs are consumed here before the
    first observation, even on denial, expiry or an uncertain result.
    """

    def __init__(self, *, probe: TunnelProbe, clock_ms: Callable[[], int], max_requests: int):
        if not callable(clock_ms) or not _counter(max_requests, 1):
            raise TunnelError("Expected a clock and a positive request budget")
        self._probe = probe
        self._clock = clock_ms
        self._limit = max_requests
        self._spent: set[str] = set()
        self._lock = Lock()

    def check(self, *, request_id: str, expected: TunnelSession, deadline_ms: int) -> Readiness:
        """Sample once before an exclusive absolute deadline in the clock's domain.

        Only exact True between two independent matches can pass. A failure
        never triggers another probe, a new process or a change of permissions.
        """
        if (not _identifier(request_id) or type(expected) is not TunnelSession
                or not _counter(deadline_ms)):
            raise TunnelError("Invalid readiness request, pin or deadline")
        pin = replace(expected)  # Revalidate and detach before invoking any callback.
        if not self._lock.acquire(blocking=False):
            raise TunnelConflict("Another tunnel check is in progress")
        try:
            if request_id in self._spent:
                raise TunnelConflict("Tunnel readiness request already consumed")
            if len(self._spent) >= self._limit:
                raise TunnelDenied("Tunnel readiness budget exhausted")
            self._spent.add(request_id)
            return self._sample(request_id, pin, deadline_ms)
        finally:
            self._lock.release()

    def _sample(self, request_id: str, pin: TunnelSession, deadline: int) -> Readiness:
        now = None

        def result(status, reason):
            return Readiness(request_id, pin.session_id, pin.owner_id, status, reason, now)

        def tick():
            nonlocal now
            value = self._clock()
            if not _counter(value) or (now is not None and value < now):
                raise TunnelError("Invalid monotonic clock")
            now = value
            if now >= deadline:
                raise TimeoutError

        def identity():
            current = self._probe.current(deadline_ms=deadline)
            tick()
            if current is None:
                return result(CheckStatus.UNAVAILABLE, "inactive")
            if type(current) is not TunnelSession:
                return result(CheckStatus.INCONCLUSIVE, "invalid_session")
            if replace(current) != pin:
                return result(CheckStatus.FAILED, "session_mismatch")
            return None

        try:
            tick()
            failure = identity()
            if failure is not None:
                return failure
            ready = self._probe.ready(pin.port, deadline_ms=deadline)
            tick()
            if ready is False:
                return result(CheckStatus.UNAVAILABLE, "not_ready")
            if ready is not True:
                return result(CheckStatus.INCONCLUSIVE, "invalid_readiness")
            failure = identity()
            if failure is not None:
                return failure
            return result(CheckStatus.PASSED, "ready")
        except TimeoutError:
            return result(CheckStatus.UNAVAILABLE, "timeout")
        except (PermissionError, PolicyError):
            return result(CheckStatus.FAILED, "denied")
        except OSError:
            return result(CheckStatus.UNAVAILABLE, "unavailable")
        except Exception:
            # Callback text, unknown data, local paths and stack traces stay private.
            return result(CheckStatus.INCONCLUSIVE, "invalid_observation")
