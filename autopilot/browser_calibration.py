"""Read-only browser calibration. A matching snapshot is not a send permit.

An independently configured coordinator supplies the approved target, consent,
clock, one-shot ID reservation and signature verifier. The observation port
reports the already active view; it never receives the expected target, a
message, a draft or an instruction to select anything. No live browser SDK,
profile discovery, sign-in or transport is part of this module.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import re
from threading import Lock
from typing import Protocol


__all__ = (
    "BrowserTarget", "BrowserObservation", "ReadOnlyBrowser", "Calibration",
    "BrowserCalibrator", "CalibrationClaims", "observation_payload",
    "CalibrationError", "CalibrationDenied", "CalibrationReplay",
    "CalibrationUnavailable", "CalibrationTimeout",
)


class CalibrationError(ValueError):
    """Malformed inputs or evidence. Never echo observer data."""


class CalibrationDenied(CalibrationError):
    """Consent, authentication, integrity or readiness was not established."""


class CalibrationReplay(CalibrationDenied):
    """The coordinator has already reserved this calibration request."""


class CalibrationUnavailable(CalibrationError):
    """A trusted dependency is unavailable; there is no usable snapshot."""


class CalibrationTimeout(CalibrationUnavailable):
    """The bounded observation did not finish in time."""


@dataclass(frozen=True, slots=True, repr=False)
class BrowserTarget:
    """Opaque stable IDs, not display names, filesystem paths or cookies."""

    profile_id: str
    origin: str
    window_id: str
    chat_key: str
    plugin_id: str
    address: str
    browser_id: str
    tab_id: str


@dataclass(frozen=True, slots=True, repr=False)
class BrowserObservation:
    """One coherent sample of the active browser, profile, window, tab and chat.

    target.plugin_id is the selected plugin's stable ID, not an installed
    plugin name. selected_plugin_count counts all selected plugins. Adapters
    must refuse incomplete/ambiguous observations, never infer missing facts.
    """

    target: BrowserTarget
    request_id: str
    input_digest: str
    observed_ms: int
    authenticated: bool
    window_active: bool
    tab_active: bool
    plugin_enabled: bool
    selected_plugin_count: int
    draft_empty: bool
    chat_busy: bool
    signature: bytes = b""


class ReadOnlyBrowser(Protocol):
    """Report the current view or raise; no navigation, focus or composer changes."""

    def observe(
        self, *, request_id: str, input_digest: str, deadline_ms: int,
    ) -> BrowserObservation: ...


@dataclass(frozen=True, slots=True)
class Calibration:
    """Point-in-time evidence only. Recheck ownership and the live view before use."""

    target: BrowserTarget = field(repr=False)
    request_id: str
    input_digest: str
    observed_ms: int
    evidence_digest: str


def _identifier(value: object) -> bool:
    return (type(value) is str
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) is not None)


def _request(request_id: str, input_digest: str) -> None:
    if (not _identifier(request_id) or type(input_digest) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", input_digest)):
        raise CalibrationError("invalid calibration request binding")


class CalibrationClaims:
    """Atomic, bounded single-process claim port. Never evict or refund a claim.

    Share one instance across local calibrators. Across restarts or processes
    inject a durable atomic claim_once instead, scoped to calibration only.
    """

    def __init__(self, capacity: int = 4096):
        if type(capacity) is not int or not 1 <= capacity <= 65536:
            raise CalibrationError("invalid calibration claim capacity")
        self._capacity = capacity
        self._seen: set[str] = set()
        self._lock = Lock()

    def __call__(self, request_id: str) -> bool:
        if not _identifier(request_id):
            raise CalibrationError("invalid calibration request identifier")
        with self._lock:
            if request_id in self._seen:
                return False
            if len(self._seen) >= self._capacity:
                raise CalibrationUnavailable("calibration claim capacity exhausted")
            self._seen.add(request_id)
            return True


def _address(origin: str, address: str) -> bool:
    # Deliberately narrow canonical HTTPS subset. Never normalize a raw URL
    # (including leading controls, encoded separators or a trailing '?'/'#').
    if (type(origin) is not str or len(origin) > 261 or not origin.startswith("https://")
            or type(address) is not str or len(address) > 2048
            or not address.startswith(origin + "/")):
        return False
    labels = origin[8:].split(".")
    if len(labels) < 2 or not re.fullmatch(r"[a-z]{2,63}", labels[-1]):
        return False
    for label in labels:
        if (label.startswith("xn--")
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)):
            return False
    path = address[len(origin) + 1:]
    return all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.~-]+", part)
               for part in path.split("/"))


def _target(raw: BrowserTarget) -> BrowserTarget:
    if type(raw) is not BrowserTarget:
        raise CalibrationError("expected a typed browser target")
    try:
        target = replace(raw)
    except AttributeError:
        raise CalibrationError("incomplete browser target") from None
    ids = (target.browser_id, target.profile_id, target.window_id, target.tab_id,
           target.chat_key, target.plugin_id)
    if not all(map(_identifier, ids)) or not _address(target.origin, target.address):
        raise CalibrationError("invalid target identifiers or noncanonical HTTPS address")
    return target


def _timestamp(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _snapshot(raw: BrowserObservation) -> BrowserObservation:
    if type(raw) is not BrowserObservation:
        raise CalibrationError("expected a typed browser observation")
    try:
        sample = replace(raw, target=_target(raw.target))
    except AttributeError:
        raise CalibrationError("incomplete browser observation") from None
    _request(sample.request_id, sample.input_digest)
    flags = (sample.authenticated, sample.window_active, sample.tab_active,
             sample.plugin_enabled, sample.draft_empty, sample.chat_busy)
    if (not _timestamp(sample.observed_ms) or any(type(flag) is not bool for flag in flags)
            or type(sample.selected_plugin_count) is not int
            or not 0 <= sample.selected_plugin_count < 2**31
            or type(sample.signature) is not bytes or len(sample.signature) > 4096):
        raise CalibrationError("invalid browser observation fields")
    return sample


def observation_payload(sample: BrowserObservation) -> bytes:
    """Canonical bytes for the independent signer/verifier, excluding signature."""
    record = asdict(_snapshot(sample))
    del record["signature"]
    body = {"domain": "autopilot.browser-observation.v1", "observation": record}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _call(operation: Callable):
    # Raise outside the handler: even the chained exception must not retain
    # a transport message with a private path, URL or draft.
    try:
        return operation()
    except TimeoutError:
        problem = CalibrationTimeout("calibration dependency timed out")
    except PermissionError:
        problem = CalibrationDenied("calibration access was refused")
    except Exception:
        problem = CalibrationUnavailable("calibration dependency unavailable")
    raise problem


class BrowserCalibrator:
    """Validate a signed, read-only observation under one total time budget.

    The authority for verify(payload, signature) and the approved target are
    independent of the observation. claim_once(request_id) must reserve a
    previously unused calibration ID atomically. Both must return literal True.
    All ports must be bounded; observe enforces the supplied absolute deadline
    in the clock_ms domain. Late results are discarded, not retried.
    """

    def __init__(
        self, observer: ReadOnlyBrowser, *, verify: Callable[[bytes, bytes], bool],
        clock_ms: Callable[[], int], claim_once: Callable[[str], bool],
    ):
        if not all(map(callable, (verify, clock_ms, claim_once))):
            raise CalibrationError("expected verifier, clock and one-shot reservation ports")
        self._observer = observer
        self._verify = verify
        self._clock = clock_ms
        self._claim = claim_once

    def _time(self, previous: int = 0, deadline: int = 2**63) -> int:
        now = _call(self._clock)
        if not _timestamp(now) or now < previous:
            raise CalibrationUnavailable("calibration clock invalid or regressed")
        if now >= deadline:
            raise CalibrationTimeout("calibration deadline expired")
        return now

    def calibrate(
        self, target: BrowserTarget, *, authorized: bool, request_id: str,
        input_digest: str, timeout_ms: int,
    ) -> Calibration:
        """Check the approved view once. No lease, account ownership or write right.

        Consent must come from the trusted coordinator, not from observed text.
        The observation must be captured during this call. A failed read,
        denial or timeout also consumes the ID. A new read requires a new ID.
        """
        if authorized is not True:
            raise CalibrationDenied("explicit browser calibration consent required")
        expected = _target(target)
        _request(request_id, input_digest)
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 30_000:
            raise CalibrationError("expected a calibration timeout of 1 to 30000 ms")
        started = self._time()
        deadline = started + timeout_ms
        if deadline >= 2**63:
            raise CalibrationError("calibration deadline out of range")
        claimed = _call(lambda: self._claim(request_id))
        if claimed is False:
            raise CalibrationReplay("calibration request already reserved")
        if claimed is not True:
            raise CalibrationUnavailable("calibration reservation not confirmed")

        issued = self._time(started, deadline)
        raw = _call(lambda: self._observer.observe(
            request_id=request_id, input_digest=input_digest, deadline_ms=deadline,
        ))
        received = self._time(issued, deadline)
        sample = _snapshot(raw)
        if sample.request_id != request_id or sample.input_digest != input_digest:
            raise CalibrationDenied("observation belongs to another request")
        if not issued <= sample.observed_ms <= received:
            raise CalibrationDenied("stale or future browser observation")
        payload = observation_payload(sample)
        if not sample.signature or _call(lambda: self._verify(payload, sample.signature)) is not True:
            raise CalibrationDenied("browser observation signature not verified")
        self._time(received, deadline)

        if sample.target != expected:
            raise CalibrationDenied("browser view differs from the approved target")
        if not sample.authenticated:
            raise CalibrationDenied("authorized browser session required")
        if not sample.window_active or not sample.tab_active:
            raise CalibrationDenied("approved window and tab must be active")
        if sample.selected_plugin_count != 1 or not sample.plugin_enabled:
            raise CalibrationDenied("one enabled approved plugin must be selected")
        if not sample.draft_empty or sample.chat_busy:
            raise CalibrationDenied("idle chat and empty composer required")
        return Calibration(expected, request_id, input_digest, sample.observed_ms,
                           hashlib.sha256(payload).hexdigest())
