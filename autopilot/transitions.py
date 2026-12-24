"""Pure Autopilot transition graph and edge-specific proof requirements.

For productive recovery the trusted coordinator must derive recovery_origin
from the validated journal for the same task and version, under its current
fence and in the transaction that consumes the proofs. Starting at RECOVERING,
walk back through the uninterrupted hold sequence (RECOVERING, PAUSED,
NEEDS_INPUT) to its entry from a workflow state. Do not copy origin or proof
fields from user/agent input, or infer them from the target state.

Returning to an interrupted phase resumes that phase, not its entry side
effects. For PREPARING the coordinator must confirm the same still-open
attempt and its preparation binding before supplying resume_existing_attempt.
It must not call begin_attempt on that path. Reconciliation alone is never a
retry or next-stage grant. This pure validator does not read or authenticate
journal rows, attempts, or approval receipts.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence

from autopilot.contracts import CheckStatus, ContractError, PolicyError, State
from autopilot.state_guards import validate_context


__all__ = ["ALLOWED", "validate_transition"]


# Cancellation and failure never need a decision or a recovery receipt.
_STOP = frozenset({State.FAILED, State.CANCELLED})
_HOLD_OR_STOP = _STOP | {State.PAUSED, State.NEEDS_INPUT}
_INTERRUPT = _HOLD_OR_STOP | {State.RECOVERING}

_GRAPH: dict[State, frozenset[State]] = {
    State.CREATED: _INTERRUPT | {State.ANALYZING},
    State.ANALYZING: _INTERRUPT | {State.PLANNING},
    State.PLANNING: _INTERRUPT | {State.APPROVAL_REQUIRED, State.PREPARING},
    State.APPROVAL_REQUIRED: _STOP | {State.PREPARING},
    State.PREPARING: _INTERRUPT | {State.RUNNING},
    State.RUNNING: _INTERRUPT | {State.VERIFYING},
    State.VERIFYING: _INTERRUPT | {
        State.PREPARING, State.REVIEW_REQUIRED, State.COMPLETED,
    },
    State.REVIEW_REQUIRED: _STOP | {State.PREPARING, State.COMPLETED},
    State.PAUSED: _STOP | {State.RECOVERING},
    State.NEEDS_INPUT: _STOP | {State.RECOVERING},
    State.RECOVERING: _HOLD_OR_STOP | {
        State.ANALYZING, State.PLANNING, State.PREPARING, State.VERIFYING,
        State.APPROVAL_REQUIRED, State.REVIEW_REQUIRED,
    },
    State.FAILED: frozenset(),
    State.CANCELLED: frozenset(),
    State.COMPLETED: frozenset(),
}

# Export an inspectable dict without making callers able to grant new edges.
ALLOWED: dict[State, frozenset[State]] = _GRAPH.copy()

_RECOVERY_ORIGINS = frozenset({
    State.CREATED, State.ANALYZING, State.PLANNING, State.APPROVAL_REQUIRED,
    State.PREPARING, State.RUNNING, State.VERIFYING, State.REVIEW_REQUIRED,
})

_DECISIONS = {
    State.APPROVAL_REQUIRED: "approved",
    State.REVIEW_REQUIRED: "reviewed",
}


_BOOLEAN_FACTS = frozenset({
    "cancelled", "approval_required", "approved", "review_required", "reviewed",
    "writers_stopped", "frozen", "binding_current", "source_unchanged",
    "scope_valid", "protected_unchanged", "suite_valid", "replay_passed",
    "artifacts_valid", "all_stages_done",
    "reconciled", "resume_existing_attempt", "retry_authorized", "next_stage_ready",
})


def _key_text(key: object) -> str:
    if not issubclass(type(key), str):
        raise ContractError("facts and checks must have string keys")
    # Take the stored text without invoking subclass conversion or comparison.
    return str.__str__(key)


def _declared_keys(keys: Iterable[object], source: str) -> dict[str, object]:
    result: dict[str, object] = {}
    for original in keys:
        name = _key_text(original)
        if name in result:
            raise ContractError(f"duplicate fact key in {source}")
        result[name] = original
    return result


def _same_proof(left: object, right: object) -> bool:
    # Only the detached forms returned by the validators reach this function.
    if type(left) is not type(right):
        return False
    if type(left) is tuple:
        return left == right
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            status is right[name] for name, status in left.items()
        )
    return left is right


def _verified_map(
    raw: object, field: str, validate_value: Callable[[str, object], object],
) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        raise ContractError(f"{field} must be a mapping")
    try:
        index = _declared_keys(raw, "mapping iteration")
        listed = _declared_keys(raw.keys(), "keys()")
        if index.keys() != listed.keys() or len(raw) != len(index):
            raise ContractError(f"{field} enumeration, keys() and length disagree")

        pairs: dict[str, tuple[object, object]] = {}
        for pair in raw.items():
            key, value = pair
            name = _key_text(key)
            if name in pairs:
                raise ContractError("duplicate fact key in items()")
            if name not in index:
                raise ContractError(f"{field}.items() supplies an unlisted key")
            # Preserve the raw key and snapshot the pair's value at this point.
            pairs[name] = (key, validate_value(name, value))
        if pairs.keys() != index.keys():
            raise ContractError(f"{field}.items() omits a listed key")

        result: dict[str, object] = {}
        for name, original in index.items():
            paired_key, paired_value = pairs[name]
            seen: set[int] = set()
            for key in (original, listed[name], paired_key):
                # Equivalent textual names do not prove that these original
                # objects are equivalent for indexed access to this Mapping.
                identity = id(key)
                if identity in seen:
                    continue
                seen.add(identity)
                value = validate_value(name, raw[key])
                if not _same_proof(value, paired_value):
                    if type(value) is bool or type(value) is State:
                        raise ContractError("inconsistent boolean or state proof")
                    raise ContractError(f"inconsistent typed value in {field}")
            result[name] = paired_value
        return result
    except ContractError:
        raise
    except Exception:
        raise ContractError(f"{field} could not be read consistently") from None


def _check_id(raw: object) -> str:
    name = _key_text(raw)
    if not name or name.isspace():
        raise ContractError("check IDs must be nonempty and nonblank")
    return name


def _required_checks(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ContractError("required_checks must be a sequence of check IDs")
    count = len(value)
    listed = tuple(_check_id(item) for item in value)
    indexed = tuple(_check_id(value[pos]) for pos in range(count))
    if not indexed or listed != indexed or len(set(indexed)) != count:
        raise ContractError("required_checks must be nonempty, consistent and unique")
    return indexed


def _result_value(name: str, value: object) -> CheckStatus:
    _check_id(name)
    if type(value) is not CheckStatus:
        raise ContractError("results must contain exact CheckStatus members")
    return value


def _fact_value(name: str, value: object) -> object:
    if name in _BOOLEAN_FACTS:
        if type(value) is not bool:
            raise ContractError(f"{name} must be a bool")
        return value
    if name == "recovery_origin":
        if type(value) is not State:
            raise ContractError("recovery_origin must be a State")
        return value
    if name == "required_checks":
        return _required_checks(value)
    if name == "results":
        return _verified_map(value, "results", _result_value)
    raise ContractError("unknown transition fact")


def _snapshot(facts: Mapping[str, object]) -> dict[str, object]:
    # Validate both representations before dropping the edge-specific fields.
    return _verified_map(facts, "facts", _fact_value)


def _check_edge_proofs(
    source: State,
    target: State,
    context: Mapping[str, object],
    attempt_granted: bool,
) -> None:
    decision = _DECISIONS.get(source)
    if decision and target not in _STOP and context.get(decision) is not True:
        raise PolicyError(f"{source.name} requires explicit {decision} proof")
    if (
        target is State.PREPARING
        and source in (State.VERIFYING, State.REVIEW_REQUIRED)
        and not attempt_granted
    ):
        raise PolicyError("return to preparation requires a retry or a ready next stage")


def validate_transition(
    current: State, target: State, facts: Mapping[str, object]
) -> None:
    """Check one edge and its target invariants without changing the caller's facts."""
    # StrEnum also compares equal to a bare string. Reject bare strings up front.
    if type(current) is not State or type(target) is not State:
        raise ContractError("transition endpoints must be State members")
    if target not in _GRAPH[current]:
        raise PolicyError(f"forbidden transition: {current.name} -> {target.name}")

    # Edge-only keys do not belong to A010's state context. Proof is literal
    # True, never a truthy string, number, container, or absent key.
    context = _snapshot(facts)
    reconciled = context.pop("reconciled", None) is True
    origin = context.pop("recovery_origin", None)
    resume = context.pop("resume_existing_attempt", None) is True
    retry = context.pop("retry_authorized", None) is True
    next_stage = context.pop("next_stage_ready", None) is True
    attempt_granted = retry or next_stage

    if current is State.RECOVERING and target not in _HOLD_OR_STOP:
        if not reconciled:
            raise PolicyError("recovery requires reconciliation before continuation")
        if type(origin) is not State or origin not in _RECOVERY_ORIGINS:
            raise PolicyError("productive recovery requires a journal-derived State origin")
        same_preparation = origin is State.PREPARING and target is State.PREPARING
        if same_preparation and not resume:
            raise PolicyError("preparation recovery requires the same open attempt")
        if resume and not same_preparation:
            raise PolicyError("existing preparation can only resume the PREPARING phase")
        if target is not origin:
            if target not in _GRAPH[origin]:
                raise PolicyError(f"recovery cannot bypass {origin.name} -> {target.name}")
            _check_edge_proofs(origin, target, context, attempt_granted)
    else:
        _check_edge_proofs(current, target, context, attempt_granted)

    validate_context(target, context)
