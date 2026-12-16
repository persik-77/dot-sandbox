"""Shared, offline Autopilot value types and canonical wire encoding."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
import hashlib
import json
from uuid import uuid4

__all__ = (
    "State", "CheckStatus", "ContractError", "ConflictError", "PolicyError",
    "new_id", "canonical_json", "digest", "Fence", "Binding", "Event",
)


class State(StrEnum):
    CREATED = "CREATED"
    ANALYZING = "ANALYZING"
    PLANNING = "PLANNING"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    PREPARING = "PREPARING"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    COMPLETED = "COMPLETED"
    PAUSED = "PAUSED"
    NEEDS_INPUT = "NEEDS_INPUT"
    RECOVERING = "RECOVERING"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class CheckStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    UNAVAILABLE = "UNAVAILABLE"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_RUN = "NOT_RUN"


class ContractError(ValueError):
    """Malformed data or a violated domain invariant."""


class ConflictError(ContractError):
    """The proposed change conflicts with existing state."""


class PolicyError(ContractError):
    """A policy disallows the requested operation."""


def new_id() -> str:
    """Allocate a fresh internal ID; callers persist it, including across retries."""
    return uuid4().hex


def _read_only(*args, **kwargs):
    raise TypeError("event payload is read-only")


class _Object(dict):
    # Keep dict/list equality, json.dumps and dataclasses.asdict interoperability.
    __setitem__ = __delitem__ = __ior__ = _read_only
    clear = pop = popitem = setdefault = update = _read_only


class _Array(list):
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _read_only
    append = clear = extend = insert = pop = remove = reverse = sort = _read_only


def _unique_key(table, key) -> str:
    if not issubclass(type(key), str):
        raise ContractError("expected string mapping keys")
    # Use the exact underlying text, not user code or Unicode normalization.
    name = str.__str__(key)
    if name in table:
        raise ContractError("duplicate string mapping key")
    return name


# At most one linear probe and one full observation pass per encoding.
# The sum of their limits bounds the total, including abandoned probe work.
_LINEAR_SNAPSHOT_STEP_LIMIT = 131_072
_SNAPSHOT_STEP_LIMIT = 131_072
_PLAIN_VALUE_TYPES = (type(None), bool, int, str, dict, list, tuple, _Object, _Array)


class _SnapshotWork:
    def __init__(self, *, linear: bool = False):
        self.remaining = _LINEAR_SNAPSHOT_STEP_LIMIT if linear else _SNAPSHOT_STEP_LIMIT
        self.diagnostic = (
            "JSON linear snapshot work limit exceeded" if linear
            else "JSON snapshot work limit exceeded"
        )

    def take(self, steps: int = 1) -> None:
        if steps > self.remaining:
            raise ContractError(self.diagnostic)
        self.remaining -= steps


def _view_stream(open_view, work: _SnapshotWork):
    work.take()
    try:
        iterator = iter(open_view())
    except Exception:
        raise ContractError("could not enumerate JSON mapping") from None
    while True:
        work.take()
        try:
            entry = next(iterator)
        except StopIteration:
            return
        except Exception:
            raise ContractError("could not enumerate JSON mapping") from None
        yield entry


def _key_table(open_view, count: int, work: _SnapshotWork):
    table = {}
    for key in _view_stream(open_view, work):
        if len(table) == count:
            raise ContractError("inconsistent JSON mapping length")
        table[_unique_key(table, key)] = key
    if len(table) != count:
        raise ContractError("inconsistent JSON mapping length")
    return table


def _unpack_pair(pair):
    kind = type(pair)
    if issubclass(kind, tuple) and tuple.__len__(pair) == 2:
        return tuple.__getitem__(pair, 0), tuple.__getitem__(pair, 1)
    if issubclass(kind, list) and list.__len__(pair) == 2:
        return list.__getitem__(pair, 0), list.__getitem__(pair, 1)
    raise ContractError("expected key/value mapping pair")


def _same_tree(left, right, work: _SnapshotWork) -> bool:
    # Only detached JSON types reach this comparison, never input equality hooks.
    work.take()
    kind = type(left)
    if kind is not type(right):
        return False
    if kind is _Object:
        if len(left) != len(right):
            return False
        work.take(len(left))
        return left.keys() == right.keys() and all(
            _same_tree(item, right[key], work) for key, item in left.items()
        )
    if kind is _Array:
        return len(left) == len(right) and all(
            _same_tree(a, b, work) for a, b in zip(left, right)
        )
    return left == right


class _NeedsMappingValidation(Exception):
    """The observation contains a user-defined value requiring the full pass."""


def _index_snapshot(value, active: set[int], work: _SnapshotWork):
    # Detach each direct reading, even if it is the pair's original object.
    # A tree of exact built-in dictionaries and plain keys can be copied in
    # one pass: those dictionaries cannot supply conflicting lookup views.
    try:
        return _snapshot(value, active, work, plain_only=True)
    except _NeedsMappingValidation:
        return _snapshot(value, active, work)


def _mapping_snapshot(value: Mapping, active: set[int], work: _SnapshotWork) -> _Object:
    # This guards observed representations, not arbitrary Python code execution.
    work.take()
    try:
        count = len(value)
    except Exception:
        raise ContractError("could not enumerate JSON mapping") from None
    indexed_keys = _key_table(lambda: value, count, work)
    declared_keys = _key_table(lambda: value.keys(), count, work)
    paired = {}
    for pair in _view_stream(lambda: value.items(), work):
        if len(paired) == count:
            raise ContractError("inconsistent JSON mapping length")
        key, raw = _unpack_pair(pair)
        name = _unique_key(paired, key)
        # The next item may mutate this same object. Capture its value now.
        paired[name] = (key, _snapshot(raw, active, work))
    if len(paired) != count:
        raise ContractError("inconsistent JSON mapping length")
    work.take(2 * count)
    if not indexed_keys.keys() == declared_keys.keys() == paired.keys():
        raise ContractError("inconsistent JSON mapping keys")

    result = {}
    for name, (key, expected) in paired.items():
        seen = set()
        # If the views name the same text through different objects, look up
        # each original object. Never substitute its normalized text here.
        for original in (indexed_keys[name], declared_keys[name], key):
            marker = id(original)
            if marker in seen:
                continue
            seen.add(marker)
            work.take()
            try:
                raw_index = value[original]
            except Exception:
                raise ContractError("could not look up JSON mapping key") from None
            if not _same_tree(expected, _index_snapshot(raw_index, active, work), work):
                raise ContractError("inconsistent JSON mapping value")
        result[name] = expected
    return _Object(result)


def _snapshot(value, active: set[int], work: _SnapshotWork, *, plain_only: bool = False):
    """Recursively validate and detach a typed JSON value."""
    work.take()
    kind = type(value)
    if plain_only and not any(kind is trusted for trusted in _PLAIN_VALUE_TYPES):
        raise _NeedsMappingValidation
    if value is None or kind is bool:
        return value
    if issubclass(kind, str):
        return str.__str__(value)
    if issubclass(kind, int):
        return int.__int__(value)
    mapping = issubclass(kind, Mapping)
    if not mapping and not issubclass(kind, (list, tuple)):
        raise ContractError("expected JSON data without floats")

    marker = id(value)
    if marker in active:
        raise ContractError("circular JSON value")
    active.add(marker)
    try:
        if mapping:
            if not plain_only:
                return _mapping_snapshot(value, active, work)
            if kind is not dict and kind is not _Object:
                raise _NeedsMappingValidation
            result = {}
            work.take(dict.__len__(value))
            for key, raw in dict.items(value):
                if type(key) is not str:
                    raise _NeedsMappingValidation
                result[key] = _snapshot(raw, active, work, plain_only=True)
            return _Object(result)
        items = list.__iter__(value) if issubclass(kind, list) else tuple.__iter__(value)
        return _Array(_snapshot(item, active, work, plain_only=plain_only) for item in items)
    finally:
        active.remove(marker)


def _encode(value) -> tuple[object, str]:
    try:
        try:
            # Exact built-ins have one representation. Detach and validate
            # their contents once rather than re-reading every subtree.
            tree = _snapshot(value, set(), _SnapshotWork(linear=True), plain_only=True)
        except _NeedsMappingValidation:
            # A user-defined node prevents the linear result from being used.
            # Re-observe the source under the unchanged dynamic budget.
            tree = _snapshot(value, set(), _SnapshotWork())
        text = json.dumps(tree, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")  # JSON alone does not reject lone surrogates.
        return tree, text
    except ContractError:
        raise
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ContractError("invalid canonical UTF-8 JSON") from None


def canonical_json(value) -> str:
    """Encode compact sorted JSON without ASCII escaping or a trailing newline."""
    return _encode(value)[1]


def digest(value) -> str:
    """Return SHA-256 of canonical JSON, not the hash of a raw file."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _text(value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ContractError("expected a nonempty string")


_SQLITE_INT_MAX = (1 << 63) - 1


def _counter(value: int, minimum: int) -> None:
    if type(value) is not int or not minimum <= value <= _SQLITE_INT_MAX:
        raise ContractError("invalid integer counter or timestamp")


def _fence_id(value: str) -> str:
    if not issubclass(type(value), str):
        raise ContractError("expected a string fence identifier")
    # Validate the stored characters, not a subclass's rendering or truth value.
    text = str.__str__(value)
    _text(text)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ContractError("invalid UTF-8 fence identifier") from None
    return text


@dataclass(frozen=True)
class Fence:
    task_id: str
    owner_id: str
    generation: int

    def __post_init__(self):
        object.__setattr__(self, "task_id", _fence_id(self.task_id))
        object.__setattr__(self, "owner_id", _fence_id(self.owner_id))
        _counter(self.generation, 1)


@dataclass(frozen=True)
class Binding:
    """Opaque references. The verifier must check their actual provenance."""

    task_id: str
    stage_id: str
    attempt_id: str
    source_commit: str
    baseline: str
    image_id: str
    plan_digest: str
    policy_digest: str
    checks_digest: str
    verifier_digest: str
    candidate_digest: str
    patch_digest: str

    def __post_init__(self):
        for item in fields(self):
            _text(getattr(self, item.name))


@dataclass(frozen=True)
class Event:
    """Detached snapshot of journal metadata; supply only sanitized payloads."""

    task_id: str
    seq: int
    kind: str
    at_ms: int
    payload: dict = field(repr=False)

    def __post_init__(self):
        _text(self.task_id)
        _counter(self.seq, 1)
        _text(self.kind)
        _counter(self.at_ms, 0)
        if not isinstance(self.payload, dict):
            raise ContractError("expected a dictionary payload")
        tree, _ = _encode(self.payload)
        object.__setattr__(self, "payload", tree)
