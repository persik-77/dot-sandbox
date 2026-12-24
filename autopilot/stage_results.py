"""Collect an already delivered stage result without running code or opening paths.

Only the coordinator supplies the binding, exact output scope, byte budget,
freeze/cancellation facts and prior *collection* digest. The executor supplies
untrusted data, never transition proofs. Authentication, durable recording
and independent verification are separate responsibilities.
"""

from dataclasses import asdict, dataclass
import hashlib
import json
import re

from autopilot.contracts import State


__all__ = (
    "Artifact", "CollectedResult", "ResultError", "ResultConflict",
    "ResultRefused", "collect_result",
)

_IDS = ("task_id", "stage_id", "attempt_id", "request_id")
_BINDING = (*_IDS, "input_digest")
_MAX_FILES = 128
_TARGETS = {
    "SUCCEEDED": State.VERIFYING, "FAILED": State.FAILED, "REFUSED": State.NEEDS_INPUT,
    "CANCELLED": State.CANCELLED, "UNKNOWN": State.NEEDS_INPUT,
}


class ResultError(ValueError):
    """Malformed inputs, including empty or ambiguous metadata."""


class ResultConflict(ResultError):
    """Evidence does not match the request, supplied bytes or prior result."""


class ResultRefused(ResultError):
    """A scope, byte budget or freeze prerequisite forbids collection."""


@dataclass(frozen=True, slots=True)
class Artifact:
    """Verified byte count and raw SHA-256, with coordinator-authorized labels."""

    name: str
    path: str
    digest: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class CollectedResult:
    """Detached metadata. next_state is advisory, never a completion proof."""

    task_id: str
    stage_id: str
    attempt_id: str
    request_id: str
    input_digest: str
    status: str
    next_state: State | None
    result_digest: str | None
    artifacts: tuple[Artifact, ...]
    replayed: bool

    def execution_receipt(self) -> dict:
        """Return A036's closed receipt, never a new transition on replay.

        Only for a fresh collection on the same request. Unknown outcomes
        and cancellation without a receipt have no digest to acknowledge.
        """
        if self.replayed is not False or self.result_digest is None:
            raise ResultRefused("no fresh collection receipt")
        if (type(self.status) is not str or self.status == "UNKNOWN"
                or type(self.next_state) is not State
                or self.next_state is not _TARGETS.get(self.status)):
            raise ResultConflict("invalid collection outcome")
        binding = _binding({key: getattr(self, key) for key in _BINDING})
        _digest(self.result_digest)
        return binding | {"next_state": self.next_state, "result_digest": self.result_digest}


def _record(value: object, fields: tuple[str, ...], label: str) -> dict:
    # Do not evaluate user-defined mapping, equality or formatting hooks.
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(key) is not str or key not in fields for key in value)):
        raise ResultError(f"invalid {label} fields")
    return value.copy()


def _identifier(value: object) -> None:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise ResultError("invalid result identifier")


def _digest(value: object) -> None:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ResultError("expected lowercase SHA-256")


def _binding(record: dict) -> dict:
    for key in _IDS:
        _identifier(record[key])
    _digest(record["input_digest"])
    return {key: record[key] for key in _BINDING}


def _scope(value: object) -> dict[str, str]:
    if type(value) is not dict or not 1 <= len(value) <= _MAX_FILES:
        raise ResultError("expected 1 to 128 named outputs")
    for name in value:
        _identifier(name)
    paths = {}
    seen = set()
    for name in sorted(value):
        path = value[name]
        if (type(path) is not str or len(path) > 1024 or not path.isprintable()
                or "\\" in path or ":" in path
                or any(not part or part in (".", "..") or part.strip() != part
                       or part.endswith(".") for part in path.split("/"))):
            raise ResultRefused("expected an unambiguous relative output path")
        key = path.casefold()
        if key in seen or any(key.startswith(p + "/") or p.startswith(key + "/") for p in seen):
            raise ResultRefused("overlapping output paths")
        seen.add(key)
        paths[name] = path
    return paths


def _collect_artifacts(
    rows: list, data: dict, scope: dict, complete: bool, max_bytes: int,
) -> tuple[Artifact, ...]:
    if type(data) is not dict or len(data) > _MAX_FILES or any(type(k) is not str for k in data):
        raise ResultError("expected artifact bytes by path")
    blobs = data.copy()
    by_name = {}
    for raw in rows:
        row = _record(raw, ("name", "path", "digest", "size_bytes"), "artifact")
        name, path = row["name"], row["path"]
        _identifier(name)
        if type(path) is not str or name not in scope or path != scope[name]:
            raise ResultRefused("artifact is outside the authorized outputs")
        if name in by_name:
            raise ResultError("duplicate artifact name")
        _digest(row["digest"])
        if type(row["size_bytes"]) is not int or row["size_bytes"] <= 0:
            raise ResultError("expected positive artifact size in bytes")
        by_name[name] = row

    if complete and by_name.keys() != scope.keys():
        raise ResultConflict("missing required stage output")
    if blobs.keys() != {scope[name] for name in by_name}:
        raise ResultConflict("artifact bytes do not match the manifest")

    result = []
    remaining = max_bytes
    for name in sorted(by_name):
        row = by_name[name]
        path = scope[name]
        content = blobs[path]
        if type(content) is not bytes:
            raise ResultError("expected immutable artifact bytes")
        size = len(content)
        if size > remaining:
            raise ResultRefused("result byte budget exceeded")
        remaining -= size
        if size != row["size_bytes"] or hashlib.sha256(content).hexdigest() != row["digest"]:
            raise ResultConflict("artifact size or digest mismatch")
        result.append(Artifact(name, path, row["digest"], size))
    return tuple(result)


def collect_result(
    expected: dict[str, str],
    evidence: dict | None,
    *,
    expected_artifacts: dict[str, str],
    artifacts: dict[str, bytes],
    max_bytes: int,
    writers_stopped: bool,
    frozen: bool,
    cancelled: bool,
    previous_result_digest: str | None = None,
) -> CollectedResult:
    """Validate one response to a previously issued stage request.

    expected contains exactly task_id, stage_id, attempt_id, request_id and
    input_digest. Evidence echoes these plus status and an artifacts list of
    {name, path, digest, size_bytes}. Use plain built-in data, with duplicate
    keys rejected at decode time. expected_artifacts maps logical names to
    exact relative paths; artifacts supplies the corresponding raw bytes.

    SUCCEEDED requires every planned output, stopped writers and a frozen
    snapshot. FAILED, REFUSED and CANCELLED can carry a subset under the
    same freeze rules. None/UNKNOWN means NEEDS_INPUT, not another send.
    Trusted cancellation takes precedence over any executor response.
    Save result_digest with the collection event, not the handoff receipt.
    Supplying that digest again suppresses a second transition on replay.

    Raises ResultError for malformed data, ResultConflict for stale or
    inconsistent evidence, ResultRefused for scope, freeze or budget denial.
    """
    binding = _binding(_record(expected, _BINDING, "request"))
    scope = _scope(expected_artifacts)
    if type(max_bytes) is not int or not 1 <= max_bytes < 2**63:
        raise ResultError("expected a positive byte budget")
    if any(type(flag) is not bool for flag in (cancelled, writers_stopped, frozen)):
        raise ResultError("expected boolean coordinator facts")
    if previous_result_digest is not None:
        _digest(previous_result_digest)

    def no_receipt(status: str) -> CollectedResult:
        return CollectedResult(**binding, status=status, next_state=_TARGETS[status],
                               result_digest=None, artifacts=(), replayed=False)

    if cancelled:
        return no_receipt("CANCELLED")
    if evidence is None:
        return no_receipt("UNKNOWN")

    result = _record(evidence, (*_BINDING, "status", "artifacts"), "result")
    if _binding(result) != binding:
        raise ResultConflict("result belongs to different request inputs")
    status = result["status"]
    if type(status) is not str or status not in _TARGETS:
        raise ResultError("unsupported executor status")
    rows = result["artifacts"]
    if type(rows) is not list or len(rows) > _MAX_FILES:
        raise ResultError("expected a bounded artifact list")
    rows = rows.copy()
    if status == "UNKNOWN":
        if rows:
            raise ResultError("uncertain response cannot claim artifacts")
        return no_receipt(status)

    complete = status == "SUCCEEDED"
    if (complete or rows) and not (writers_stopped and frozen):
        raise ResultRefused("collection requires stopped writers and a frozen snapshot")
    entries = _collect_artifacts(rows, artifacts, scope, complete, max_bytes)

    # A009 canonical JSON for this closed, plain data schema. Neither runtime
    # flags nor input ordering change the identity of the collected evidence.
    record = {**binding, "status": status, "artifacts": [asdict(item) for item in entries]}
    encoded = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    replayed = previous_result_digest is not None
    if replayed and previous_result_digest != digest:
        raise ResultConflict("conflicting result for an already collected request")
    return CollectedResult(**binding, status=status, next_state=None if replayed else _TARGETS[status],
                           result_digest=digest, artifacts=entries, replayed=replayed)
