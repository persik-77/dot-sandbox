"""A048: offline acceptance contract for a separately packaged public Bridge.

No installer, client, credentials, subprocess or filesystem access. The caller
pins an approved public release and injects trusted ports (in-memory in tests).
A receipt alone never proves a state change. Each check needs a fresh target;
the coordinator owns durable reservations, isolation and real time enforcement.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from typing import Protocol


__all__ = (
    "Release", "Request", "Snapshot", "Models", "BridgeAdapter", "InstallReport",
    "InstallError", "InstallRefused", "InstallTimeout", "InstallConflict",
    "check_clean_install",
)


class InstallError(ValueError):
    """Sanitized failure; cleanup is NOT_RUN, PASSED or INCONCLUSIVE."""

    def __init__(self, step: str, reason: str):
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.cleanup = "NOT_RUN"
        self.cleanup_error: str | None = None
        self.steps: tuple[str, ...] = ()


class InstallRefused(InstallError):
    """A policy, identity or trust check did not grant access."""


class InstallTimeout(InstallError):
    """The operation may have taken effect. Never retry a mutation blindly."""


class InstallConflict(InstallError):
    """Stale evidence, a duplicate run or a different installation."""


def _matches(pattern: str, value: object) -> bool:
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _inventory(files: object) -> bool:
    if type(files) is not tuple or not 1 <= len(files) <= 512:
        return False
    names = set()
    for entry in files:
        if type(entry) is not tuple or len(entry) != 2:
            return False
        path, checksum = entry
        if (type(path) is not str or len(path) > 256 or not _matches("[0-9a-f]{64}", checksum)
                or any(not _matches(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part)
                       or part.endswith(".") for part in path.split("/"))):
            return False
        name = path.lower()
        if (name in names or name.endswith((".key", ".pem", ".session", ".log", ".env"))
                or any(p in {"private", "personal", "secrets", "credentials", "profiles"}
                       for p in name.split("/"))):
            return False
        names.add(name)
    return (files == tuple(sorted(files))
            and not any(p[:i] in names for p in names for i, c in enumerate(p) if c == "/"))


@dataclass(frozen=True, slots=True)
class Release:
    """Reviewed artifact pin and sorted regular-file inventory after installation."""

    distribution: str
    version: str
    artifact_sha256: str
    files: tuple[tuple[str, str], ...] = field(repr=False)

    def signed_message(self) -> bytes:
        """Detached approval covers the public purpose, package and exact inventory."""
        if (not _matches(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", self.distribution)
                or not _matches(r"[0-9][A-Za-z0-9.+_-]{0,63}", self.version)
                or not _matches("[0-9a-f]{64}", self.artifact_sha256)
                or not _inventory(self.files)):
            raise InstallError("release", "invalid public release or inventory")
        fields = ["public-bridge/v1", self.distribution, self.version,
                  self.artifact_sha256, self.files]
        return json.dumps(fields, separators=(",", ":")).encode("ascii")


@dataclass(frozen=True, slots=True)
class Request:
    run_id: str
    step: str
    request_id: str
    release: Release
    timeout_ms: int
    bind: str = "127.0.0.1"
    auth_required: bool = True
    offline: bool = True


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Complete independent observation of a leased, disposable target.

    settled excludes outstanding writes and delayed operations. owner covers
    both distribution and process. files contains ALL regular files in scope.
    None fields mean absent, not unknown; incomplete observations must fail.
    """

    request_id: str
    target_id: str
    isolated: bool
    offline: bool
    settled: bool
    private_state: bool
    draft_present: bool
    owner: str | None
    installed: tuple[str, str, str] | None  # distribution, version, artifact SHA
    files: tuple[tuple[str, str], ...] = field(repr=False)
    running: bool
    bind: str | None
    auth_required: bool | None


@dataclass(frozen=True, slots=True)
class Models:
    """Minimal model-list smoke evidence, not an HTTP implementation."""

    request_id: str
    status_code: int
    model_ids: tuple[str, ...] = field(repr=False)


class BridgeAdapter(Protocol):
    """Trusted offline boundary; no default provider or ambient credentials.

    Hold exclusive ownership of the target named by run_id. Enforce timeout,
    no network, no shared configuration, no links and no extra dependencies.
    Mutations must recheck ownership and preconditions atomically and return
    the exact request_id. Refuse unsafe work with PermissionError. A timeout
    is ambiguous; inspect must not report settled until all effects are known.
    The models probe uses only a synthetic authorization decision.
    """

    def inspect(self, request: Request) -> Snapshot: ...
    def install(self, request: Request, artifact: bytes) -> str: ...
    def start(self, request: Request) -> str: ...
    def models(self, request: Request, *, authorized: bool) -> Models: ...
    def stop(self, request: Request) -> str: ...
    def uninstall(self, request: Request) -> str: ...


@dataclass(frozen=True, slots=True)
class InstallReport:
    run_id: str
    release_digest: str
    steps: tuple[str, ...]
    model_count: int
    status: str = "PASSED"
    cleanup: str = "PASSED"


def _guard(step, operation):
    try:
        return operation()
    except TimeoutError:
        failure = InstallTimeout(step, "adapter timeout")
    except PermissionError:
        failure = InstallRefused(step, "operation refused")
    except Exception:
        failure = InstallError(step, "adapter unavailable or invalid")
    # Raise outside the handler: do not retain the adapter's error context.
    raise failure


def _echo(step: str, actual: object, expected: str) -> None:
    if type(actual) is not str or actual != expected:
        raise InstallConflict(step, "stale or unbound evidence")


class _Trial:
    def __init__(self, adapter, run_id, release, pin, clock):
        self.adapter = adapter
        self.run_id = run_id
        self.release = release
        self.pin = pin
        self.clock = clock
        self.last = 0
        self.steps = []

    def now(self) -> int:
        value = _guard("clock", self.clock)
        if type(value) is not int or not self.last <= value < 2**63:
            raise InstallError("clock", "invalid or regressing monotonic clock")
        self.last = value
        return value

    def remaining(self, step: str) -> int:
        left = self.deadline - self.now()
        if left <= 0:
            raise InstallTimeout(step, "deadline exceeded")
        return left

    def call(self, step, operation):
        request_id = sha256(f"{self.pin}:{self.run_id}:{step}".encode("ascii")).hexdigest()
        request = Request(self.run_id, step, request_id, self.release, self.remaining(step))
        self.steps.append(step)
        reply = _guard(step, lambda: operation(request))
        self.remaining(step)
        return request_id, reply

    def change(self, step, operation):
        request_id, reply = self.call(step, operation)
        _echo(step, reply, request_id)

    def observe(self, step: str) -> str:
        request_id, state = self.call(step, lambda r: self.adapter.inspect(r))
        if type(state) is not Snapshot:
            raise InstallError(step, "missing target evidence")
        _echo(step, state.request_id, request_id)
        _echo(step, state.target_id, self.run_id)
        if (state.isolated is not True or state.offline is not True
                or state.settled is not True or state.private_state is not False
                or state.draft_present is not False):
            raise InstallRefused(step, "unsafe, occupied or unsettled environment")
        if state.running is False:
            if state.bind is not None or state.auth_required is not None:
                raise InstallConflict(step, "unexpected service residue")
            if (state.owner is None and state.installed is None
                    and type(state.files) is tuple and not state.files):
                return "empty"
        _echo(step, state.owner, self.run_id)
        release = self.release
        if (type(state.installed) is not tuple or len(state.installed) != 3
                or not all(type(v) is str for v in state.installed)
                or state.installed != (release.distribution, release.version, release.artifact_sha256)
                or not _inventory(state.files) or state.files != release.files):
            raise InstallConflict(step, "unexpected installation or file inventory")
        if state.running is False:
            return "installed"
        if state.running is not True:
            raise InstallError(step, "unknown service state")
        # A proven owned service with unsafe defaults still needs to be stopped.
        if (type(state.bind) is not str or state.bind != "127.0.0.1"
                or state.auth_required is not True):
            return "unsafe"
        return "running"

    def expect(self, step: str, expected: str) -> None:
        if self.observe(step) != expected:
            raise InstallConflict(step, "unexpected installation state")

    def probe(self, authorized: bool) -> int:
        step = "models" if authorized else "denied_models"
        request_id, reply = self.call(step, lambda r: self.adapter.models(r, authorized=authorized))
        if type(reply) is not Models:
            raise InstallError(step, "no model-list evidence")
        _echo(step, reply.request_id, request_id)
        ids = reply.model_ids
        if (type(reply.status_code) is not int or type(ids) is not tuple
                or reply.status_code != (200 if authorized else 401)
                or (not authorized and ids)):
            raise InstallRefused(step, "unexpected authorization response")
        if authorized and (not 1 <= len(ids) <= 256
                           or not all(_matches(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", m) for m in ids)
                           or len(set(ids)) != len(ids)):
            raise InstallError(step, "empty or invalid model list")
        return len(ids)

    def cleanup(self) -> str:
        state = self.observe("reconcile")
        if state in ("running", "unsafe"):
            self.change("stop", lambda r: self.adapter.stop(r))
            self.expect("stopped", "installed")
        if state != "empty":
            self.change("uninstall", lambda r: self.adapter.uninstall(r))
        self.expect("removed", "empty")
        return state


def check_clean_install(
    *, run_id: str, release: Release, artifact: bytes, signature: bytes,
    verify_signature: Callable[[bytes, bytes], bool],
    reserve: Callable[[str, str], bool], adapter: BridgeAdapter,
    clock_ms: Callable[[], int], timeout_ms: int = 30_000, cleanup_ms: int = 5_000,
) -> InstallReport:
    """Check one authorized, offline, stand-alone installation scenario.

    verify_signature(message, signature) is a trusted approval verifier, not a
    checksum comparison. reserve(run_id, release_digest) must atomically grant
    only a fresh ID; an ambiguous prior claim cannot be retried. Consult the
    coordinator on any failure. A separate bounded teardown window permits
    reconciliation after timeout, never a repeated mutation. Only a fully
    observed return to the empty baseline yields a report. On InstallError
    inspect cleanup and cleanup_error as well as the original failed step.
    """
    if (not _matches(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", run_id)
            or type(release) is not Release or type(artifact) is not bytes
            or not 1 <= len(artifact) <= 64 * 1024 * 1024
            or type(signature) is not bytes or not 1 <= len(signature) <= 8192
            or any(type(t) is not int or not 1 <= t <= 60_000 for t in (timeout_ms, cleanup_ms))):
        raise InstallError("input", "invalid run, artifact, signature or budget")
    message = release.signed_message()
    pin = sha256(message).hexdigest()
    trial = _Trial(adapter, run_id, release, pin, clock_ms)
    trial.deadline = trial.now() + timeout_ms
    if sha256(artifact).hexdigest() != release.artifact_sha256:
        raise InstallConflict("artifact", "artifact digest mismatch")
    trial.remaining("signature")
    if _guard("signature", lambda: verify_signature(message, signature)) is not True:
        raise InstallRefused("signature", "public release approval not verified")
    ports = ("inspect", "install", "start", "models", "stop", "uninstall")
    if not _guard("adapter", lambda: all(callable(getattr(adapter, p, None)) for p in ports)):
        raise InstallRefused("adapter", "complete lifecycle and teardown ports required")
    trial.remaining("reserve")
    if _guard("reserve", lambda: reserve(run_id, pin)) is not True:
        raise InstallConflict("reserve", "run already claimed or unavailable")

    failure = None
    try:
        trial.expect("baseline", "empty")
        trial.change("install", lambda r: adapter.install(r, artifact))
        trial.expect("installed", "installed")
        trial.change("start", lambda r: adapter.start(r))
        trial.expect("started", "running")
        trial.probe(False)
        count = trial.probe(True)
    except InstallError as exc:
        failure = exc

    if "install" in trial.steps:
        try:
            trial.deadline = trial.now() + cleanup_ms
            prior = trial.cleanup()
        except InstallError as exc:
            if failure is None:
                failure = exc
            failure.cleanup = "INCONCLUSIVE"
            failure.cleanup_error = str(exc)
            # If a teardown reply is lost, inspect once under the SAME budget.
            # Do not retry stop/uninstall or treat a missing receipt as a pass.
            if (exc.step in ("stop", "uninstall") and exc.step in trial.steps
                    and not isinstance(exc, InstallRefused)):
                try:
                    observed = trial.observe("audit_cleanup")
                except InstallError as audit:
                    failure.cleanup_error += f"; {audit}"
                else:
                    failure.cleanup_error += f"; observed {observed}"
        else:
            if failure is None and prior != "running":
                failure = InstallConflict("reconcile", "running service changed before teardown")
            if failure is not None:
                failure.cleanup = "PASSED"
    if failure is not None:
        failure.steps = tuple(trial.steps)
        raise failure
    return InstallReport(run_id, pin, tuple(trial.steps), count)
