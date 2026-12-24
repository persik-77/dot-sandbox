"""Pure target-state guards. The transition graph and evidence collection live elsewhere."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TypeVar, cast

from autopilot.contracts import CheckStatus, ContractError, PolicyError, State


_COMPLETION_PROOFS = (
    "binding_current",
    "source_unchanged",
    "scope_valid",
    "protected_unchanged",
    "suite_valid",
    "replay_passed",
    "artifacts_valid",
    "all_stages_done",
)


_BOOLEAN_FACTS = frozenset((
    "cancelled", "approval_required", "approved", "review_required", "reviewed",
    "writers_stopped", "frozen", *_COMPLETION_PROOFS,
))
_T = TypeVar("_T")


def _exact_text(value: object, error: str) -> str:
    if not isinstance(value, str):
        raise ContractError(error)
    # Read the string's actual characters, not its overridden __str__,
    # __hash__, equality, truthiness or whitespace behavior.
    try:
        return str.__str__(value)
    except TypeError as exc:
        raise ContractError(error) from exc


def _key_view(keys: Iterable[object], name: str) -> dict[str, object]:
    captured: dict[str, object] = {}
    for raw_key in keys:
        key = _exact_text(raw_key, f"Expected string keys in {name}")
        if key in captured:
            raise ContractError(f"Duplicate key in {name}")
        captured[key] = raw_key
    return captured


def _snapshot(
    mapping: object,
    name: str,
    capture: Callable[[str, object], _T],
    agree: Callable[[str, _T, _T], bool],
) -> dict[str, _T]:
    """Capture only values supported by all observable mapping views."""
    if not isinstance(mapping, Mapping):
        raise ContractError(f"Expected a {name} mapping")
    try:
        # Keep the original key objects for indexed reads. Text identity,
        # however, always comes from their exact built-in strings.
        iterated = _key_view(mapping, name)
        keys_method = _key_view(mapping.keys(), name)
        if len(mapping) != len(iterated) or keys_method.keys() != iterated.keys():
            raise ContractError(f"Inconsistent key enumeration in {name}")

        entries: dict[str, _T] = {}
        paired_keys: dict[str, object] = {}
        for raw_key, value in mapping.items():
            key = _exact_text(raw_key, f"Expected string keys in {name}")
            if key not in iterated:
                raise ContractError(f"Inconsistent key enumeration in {name}")
            if key in entries:
                raise ContractError(f"Duplicate entry in {name}")
            # Capture before advancing an iterator that may reuse containers.
            entries[key] = capture(key, value)
            paired_keys[key] = raw_key
        if entries.keys() != iterated.keys():
            raise ContractError(f"Incomplete item enumeration in {name}")

        for key, paired_value in entries.items():
            read_keys: list[object] = []
            for raw_key in (iterated[key], keys_method[key], paired_keys[key]):
                if any(raw_key is previous for previous in read_keys):
                    continue
                indexed_value = capture(key, mapping[raw_key])
                if not agree(key, paired_value, indexed_value):
                    raise ContractError(f"Conflicting value for {key} in {name}")
                read_keys.append(raw_key)
    except ContractError:
        raise
    except Exception as exc:
        # Exceptions from mapping callbacks are malformed input, not evidence.
        raise ContractError(f"Invalid {name} mapping") from exc
    return entries


def _flag(facts: dict[str, object], name: str) -> bool:
    value = facts.get(name)
    if type(value) is not bool:
        raise ContractError(f"Missing or invalid boolean: {name}")
    return value


def _require(facts: dict[str, object], name: str) -> None:
    if not _flag(facts, name):
        raise PolicyError(f"Unsatisfied proof: {name}")


def _decision(facts: dict[str, object], requirement: str, decision: str) -> None:
    # Absence of the policy flag is not an exemption from the decision.
    if _flag(facts, requirement):
        _require(facts, decision)
    elif decision in facts:
        _flag(facts, decision)


def _check_id(value: object) -> str:
    text = _exact_text(value, "Expected a nonblank check ID")
    if not text or text.isspace():
        raise ContractError("Expected a nonblank check ID")
    return text


def _capture_checks(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ContractError("Expected a sequence of mandatory check IDs")
    try:
        size = len(value)
        ordered = tuple(_check_id(item) for item in value)
        if len(ordered) != size or any(
            _check_id(value[index]) != check_id
            for index, check_id in enumerate(ordered)
        ):
            raise ContractError("Inconsistent sequence of mandatory check IDs")
    except ContractError:
        raise
    except Exception as exc:
        raise ContractError("Invalid sequence of mandatory check IDs") from exc
    # The field may be absent before completion, but not explicitly empty.
    if not ordered:
        raise ContractError("Expected a nonempty sequence of mandatory check IDs")
    if len(set(ordered)) != len(ordered):
        raise ContractError("Duplicate mandatory check ID")
    return ordered


def _capture_status(key: str, value: object) -> CheckStatus:
    _check_id(key)
    if type(value) is not CheckStatus:
        raise ContractError("Expected a CheckStatus for each result")
    return value


def _capture_fact(key: str, value: object) -> object:
    if key in _BOOLEAN_FACTS:
        if type(value) is not bool:
            raise ContractError(f"Missing or invalid boolean: {key}")
        return value
    if key == "required_checks":
        return _capture_checks(value)
    if key == "results":
        return _snapshot(value, "check results", _capture_status, lambda _key, a, b: a is b)
    # Other context is opaque here and does not authorize a target state.
    return value


def _same_fact(key: str, left: object, right: object) -> bool:
    if key == "required_checks":
        return left == right  # both are detached tuples of exact built-in strings
    if key == "results":
        a = cast(dict[str, CheckStatus], left)
        b = cast(dict[str, CheckStatus], right)
        return a.keys() == b.keys() and all(b[k] is status for k, status in a.items())
    # Exact boolean identity, or a reference to auxiliary opaque context.
    return left is right


def _require_checks(facts: dict[str, object]) -> None:
    if "required_checks" not in facts:
        raise ContractError("Expected a sequence of mandatory check IDs")
    required = cast(tuple[str, ...], facts["required_checks"])
    if "results" not in facts:
        raise ContractError("Expected a check results mapping")
    results = cast(dict[str, CheckStatus], facts["results"])
    if any(results.get(check_id) is not CheckStatus.PASSED for check_id in required):
        raise PolicyError("Missing or non-passing mandatory checks")


def validate_context(target: State, facts: Mapping) -> None:
    """Raise ContractError for malformed facts or an unsatisfied target guard."""
    if type(target) is not State:
        raise ContractError("Expected a State target")
    supplied = _snapshot(facts, "state facts", _capture_fact, _same_fact)

    # Earlier states need only their own prerequisites. In particular a failed
    # or cancelled task need not manufacture a complete verification record.
    if target in (State.PREPARING, State.RUNNING, State.COMPLETED):
        _decision(supplied, "approval_required", "approved")
    if target in (State.VERIFYING, State.COMPLETED):
        _require(supplied, "writers_stopped")
        _require(supplied, "frozen")
    if target is State.COMPLETED:
        if _flag(supplied, "cancelled"):
            raise PolicyError("A cancelled task cannot complete")
        _decision(supplied, "review_required", "reviewed")
        for name in _COMPLETION_PROOFS:
            _require(supplied, name)
        _require_checks(supplied)


def completion_allowed(facts: Mapping) -> bool:
    """Return False for missing, malformed, stale or insufficient evidence."""
    try:
        validate_context(State.COMPLETED, facts)
    except ContractError:
        return False
    return True
