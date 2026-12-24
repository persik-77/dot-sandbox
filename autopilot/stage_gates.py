"""Pure planning and verification gates for one Autopilot stage.

Labels are opaque data, never expressions, commands or filesystem requests.
The coordinator supplies the approved stage, its current Binding and current
decision flags. One independent verifier batch supplies the evidence Binding
and all three status dictionaries. Never construct these from agent claims.
This gate compares references; it does not authenticate receipts, run tests,
verify artifacts, grant permissions or authorize a task state transition.
"""

from dataclasses import dataclass, fields
import re

from autopilot.contracts import Binding, CheckStatus, ContractError, PolicyError, digest


__all__ = (
    "StageCriteriaError", "StageCriteriaDenied", "StageEvaluation",
    "validate_stage_criteria", "evaluate_stage_criteria", "require_stage_criteria",
)


class StageCriteriaError(ContractError):
    """The stage, binding, decision flags or typed evidence are malformed."""


class StageCriteriaDenied(PolicyError):
    """Well-formed inputs do not establish that the stage can advance."""


_Rows = tuple[tuple[str, CheckStatus], ...]


@dataclass(frozen=True, slots=True)
class StageEvaluation:
    """Detached evidence in label order and fixed-order, non-sensitive blockers.

    Only passed (or the equivalent truth value) indicates stage acceptance.
    binding_digest identifies the current attempt, not a stale submission.
    """

    stage_id: str
    binding_digest: str
    results: _Rows
    outcomes: _Rows
    criteria: _Rows
    blockers: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.blockers

    def __bool__(self) -> bool:
        return self.passed


def _text(value: object, field: str) -> str:
    if type(value) is not str or not value.strip():
        raise StageCriteriaError(f"Expected nonblank text in {field}")
    if not value.replace("\t", " ").replace("\n", " ").isprintable():
        raise StageCriteriaError(f"Invalid control character in {field}")
    return value


def _identifier(value: object, field: str) -> str:
    name = _text(value, field)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", name):
        raise StageCriteriaError(f"Invalid identifier in {field}")
    return name


def _labels(value: object, field: str) -> tuple[str, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise StageCriteriaError(f"Expected a list or tuple in {field}")
    parse = _identifier if field == "required_checks" else _text
    labels = tuple(parse(item, field) for item in value)
    if not labels or len(set(labels)) != len(labels):
        raise StageCriteriaError(f"Expected nonempty, unique labels in {field}")
    return tuple(sorted(labels))


def _dictionary(value: object, field: str) -> dict:
    # Do not let a custom mapping provide a different answer on indexed reads.
    if type(value) is not dict:
        raise StageCriteriaError(f"Expected a plain dictionary in {field}")
    snapshot = value.copy()
    if any(type(key) is not str for key in snapshot):
        raise StageCriteriaError(f"Expected plain string keys in {field}")
    return snapshot


def validate_stage_criteria(stage: dict) -> dict:
    """Return a detached, reusable projection or raise StageCriteriaError.

    Accept a plain stage dict. Each of expected_results, required_checks and
    completion_criteria must be a nonempty plain list or tuple of unique,
    nonblank strings. Descriptions allow printable text, LF and tab; compare
    them exactly without trimming. Stage and check IDs use 1 to 128 ASCII
    alphanumerics or _.:- and start with an alphanumeric. The three namespaces
    are independent. Other plan fields never count as evidence.
    """
    raw = _dictionary(stage, "stage")
    stage_id = _identifier(raw.get("stage_id"), "stage_id")
    approval = raw.get("approval_required")
    if type(approval) is not bool:
        raise StageCriteriaError("approval_required must be a boolean")
    return {
        "stage_id": stage_id,
        "expected_results": _labels(raw.get("expected_results"), "expected_results"),
        "required_checks": _labels(raw.get("required_checks"), "required_checks"),
        "completion_criteria": _labels(raw.get("completion_criteria"), "completion_criteria"),
        "approval_required": approval,
    }


def _binding(value: Binding) -> dict[str, str]:
    if type(value) is not Binding:
        raise StageCriteriaError("Expected an exact Binding")
    # Compare every reference, including the attempt, plan and candidate.
    refs = {}
    for item in fields(Binding):
        ref = getattr(value, item.name, None)
        if item.name in ("task_id", "stage_id"):
            refs[item.name] = _identifier(ref, item.name)
        else:
            if type(ref) is not str or not ref.strip() or not ref.isprintable():
                raise StageCriteriaError("Invalid binding reference")
            refs[item.name] = ref
    return refs


def _rows(
    names: tuple[str, ...], reported: dict, field: str, current: bool,
) -> _Rows:
    statuses = _dictionary(reported, field)
    if not statuses.keys() <= set(names):
        raise StageCriteriaError(f"Undeclared evidence label in {field}")
    for status in statuses.values():
        if not any(status is member for member in CheckStatus):
            raise StageCriteriaError(f"Expected CheckStatus members in {field}")
    if not current:
        statuses = {}
    return tuple((name, statuses.get(name, CheckStatus.NOT_RUN)) for name in names)


def evaluate_stage_criteria(
    stage: dict, *, current_binding: Binding, evidence_binding: Binding,
    results: dict[str, CheckStatus], outcomes: dict[str, CheckStatus],
    criteria: dict[str, CheckStatus], approved: bool, cancelled: bool,
) -> StageEvaluation:
    """Assess one batch without advancing state; malformed input raises StageCriteriaError.

    Supply plain dictionaries of exact CheckStatus members: results for
    required_checks, outcomes for expected_results, criteria for
    completion_criteria. Reject undeclared labels. Missing or stale evidence
    becomes NOT_RUN. Only three fully PASSED groups can pass; cancellation or
    missing mandatory approval always blocks. approved must refer to the
    current plan. Repeat calls never accumulate evidence from earlier calls.
    """
    plan = validate_stage_criteria(stage)
    if type(approved) is not bool or type(cancelled) is not bool:
        raise StageCriteriaError("approved and cancelled must be booleans")
    binding = _binding(current_binding)
    if binding["stage_id"] != plan["stage_id"]:
        raise StageCriteriaError("Current Binding does not identify this stage")
    current = binding == _binding(evidence_binding)
    checks = _rows(plan["required_checks"], results, "results", current)
    outputs = _rows(plan["expected_results"], outcomes, "outcomes", current)
    goals = _rows(plan["completion_criteria"], criteria, "criteria", current)

    blockers = []
    if cancelled:
        blockers.append("cancelled")
    if plan["approval_required"] and not approved:
        blockers.append("approval_required")
    if not current:
        blockers.append("stale_evidence")
    for field, rows in (
        ("required_checks", checks),
        ("expected_results", outputs),
        ("completion_criteria", goals),
    ):
        if any(status is not CheckStatus.PASSED for _, status in rows):
            blockers.append(field)
    return StageEvaluation(
        plan["stage_id"], digest(binding), checks, outputs, goals, tuple(blockers)
    )


def require_stage_criteria(
    stage: dict, *, current_binding: Binding, evidence_binding: Binding,
    results: dict[str, CheckStatus], outcomes: dict[str, CheckStatus],
    criteria: dict[str, CheckStatus], approved: bool, cancelled: bool,
) -> StageEvaluation:
    """Return the passing evaluation, or raise StageCriteriaDenied on refusal.

    Takes the same inputs as evaluate_stage_criteria. Malformed input raises
    StageCriteriaError rather than being mistaken for a failed verification.
    """
    evaluation = evaluate_stage_criteria(
        stage, current_binding=current_binding, evidence_binding=evidence_binding,
        results=results, outcomes=outcomes, criteria=criteria,
        approved=approved, cancelled=cancelled,
    )
    if not evaluation.passed:
        raise StageCriteriaDenied("Stage blocked: " + ", ".join(evaluation.blockers))
    return evaluation
