"""Versioned, offline Autopilot plan format (A025).

A v1 plan has exactly version (integer 1), task_id and a nonempty stages
array. Each stage has exactly these fields:

* stage_id, goal: an ID and a nonblank description;
* dependencies: stage IDs, possibly empty; forward references are allowed;
* allowed_paths: exact relative POSIX names; [] means no paths, never all;
* expected_results, completion_criteria: nonempty arrays of descriptions;
* required_checks: a nonempty array of trusted-catalog check IDs, not commands;
* max_attempts: a positive SQLite integer, including the initial attempt;
* approval_required: a literal boolean requirement, never proof of approval.

IDs match [A-Za-z0-9][A-Za-z0-9_.:-]{0,127} exactly and are case-sensitive.
Descriptions allow tabs and LF. Arrays are ordered and duplicate-free. Object
order is immaterial. The input JSON and its canonical UTF-8 form must each
fit in 1 MiB. No fields are inferred from goals or other free text.

All entry points raise PlanFormatError on bad data or PlanDependencyError
on ambiguous IDs, missing references or cycles. Both derive from PlanError.
A valid plan is a proposal, not authority to execute. The coordinator must
check task binding, policy, actual filesystem scope, check definitions,
effective budgets and approvals independently before dispatch.
"""

from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
import json
import re

from autopilot.contracts import ContractError, canonical_json, digest


__all__ = (
    "PLAN_VERSION", "PlanError", "PlanFormatError", "PlanDependencyError",
    "validate_stage", "validate_plan", "parse_plan", "serialize_plan", "plan_digest",
)

PLAN_VERSION = 1
_MAX_BYTES = 1 << 20
_PLAN_FIELDS = ("version", "task_id", "stages")
_STAGE_FIELDS = (
    "stage_id", "goal", "dependencies", "allowed_paths", "expected_results",
    "required_checks", "completion_criteria", "max_attempts", "approval_required",
)


class PlanError(ContractError):
    """Base error for a rejected plan. Input values are not diagnostic text."""


class PlanFormatError(PlanError):
    """The input is not an unambiguous, well-formed v1 plan."""


class PlanDependencyError(PlanError):
    """The stage IDs and references do not define a directed acyclic graph."""


def _fields(value: object, required: tuple[str, ...], scope: str) -> None:
    if type(value) is not dict:
        raise PlanFormatError(f"{scope} must be an object")
    for field in required:
        if field not in value:
            raise PlanFormatError(f"{scope} is missing {field}")
    if len(value) != len(required):
        raise PlanFormatError(f"{scope} has unknown fields")


def _identifier(value: object, field: str) -> None:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise PlanFormatError(f"{field} must contain a valid ID")


def _description(value: object, field: str) -> None:
    if type(value) is not str or not value.strip() or not (
        value.replace("\t", " ").replace("\n", " ").isprintable()
    ):
        raise PlanFormatError(f"{field} requires nonblank text without control characters")


def _path(value: str) -> None:
    # Validate spelling before any path normalization. No filesystem access.
    if not value.isprintable() or any(char in value for char in "\\*?[]"):
        raise PlanFormatError("allowed_paths requires literal POSIX names")
    for part in value.split("/"):
        if not part or part in (".", "..") or part != part.strip() or re.match(r"[A-Za-z]:", part):
            raise PlanFormatError("allowed_paths requires unambiguous relative paths")


def _strings(stage: dict, field: str, *, allow_empty: bool = False) -> None:
    values = stage[field]
    if type(values) is not list:
        raise PlanFormatError(f"{field} must be an array")
    if not values and not allow_empty:
        raise PlanFormatError(f"{field} must be nonempty")
    seen = set()
    for value in values:
        if type(value) is not str:
            raise PlanFormatError(f"{field} must contain strings")
        if field in ("dependencies", "required_checks"):
            _identifier(value, field)
        elif field == "allowed_paths":
            _path(value)
        else:
            _description(value, field)
        if value in seen:
            raise PlanFormatError(f"{field} contains a duplicate")
        seen.add(value)


def _stage(stage: dict, index: int) -> None:
    _fields(stage, _STAGE_FIELDS, f"stages[{index}]")
    _identifier(stage["stage_id"], "stage_id")
    _description(stage["goal"], "goal")
    _strings(stage, "dependencies", allow_empty=True)
    _strings(stage, "allowed_paths", allow_empty=True)
    for field in ("expected_results", "required_checks", "completion_criteria"):
        _strings(stage, field)
    attempts = stage["max_attempts"]
    if type(attempts) is not int or not 1 <= attempts < 2**63:
        raise PlanFormatError("max_attempts must be a positive SQLite integer")
    if type(stage["approval_required"]) is not bool:
        raise PlanFormatError("approval_required must be a boolean")


def _validate(plan: dict) -> None:
    _fields(plan, _PLAN_FIELDS, "plan")
    if type(plan["version"]) is not int or plan["version"] != PLAN_VERSION:
        raise PlanFormatError("unsupported plan version")
    _identifier(plan["task_id"], "task_id")
    stages = plan["stages"]
    if type(stages) is not list or not stages:
        raise PlanFormatError("stages must be a nonempty array")

    graph = {}
    for index, stage in enumerate(stages):
        _stage(stage, index)
        name = stage["stage_id"]
        if name in graph:
            raise PlanDependencyError("duplicate stage_id")
        graph[name] = stage["dependencies"]
    # TopologicalSorter would silently add undeclared predecessors.
    if any(dep not in graph for deps in graph.values() for dep in deps):
        raise PlanDependencyError("unknown stage dependency")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise PlanDependencyError("cyclic stage dependencies") from None


def _document(raw: Mapping) -> tuple[dict, str]:
    # Use A009's validated mapping observation exactly once. Validate, encode
    # and bind the same detached data, never a later view of caller input.
    try:
        encoded = canonical_json(raw)
    except Exception:
        raise PlanFormatError("plan must be consistent UTF-8 JSON data") from None
    if len(encoded.encode("utf-8")) > _MAX_BYTES:
        raise PlanFormatError("canonical plan exceeds 1 MiB")
    return json.loads(encoded), encoded


def validate_stage(raw: Mapping) -> dict:
    """Detach one exact v1 stage for handoff, without inventing a one-stage plan.

    An isolated stage may name earlier dependencies. Only validate_plan can
    establish that they exist and form a DAG; neither function grants access.
    """
    stage, _ = _document(raw)
    _stage(stage, 0)
    if stage["stage_id"] in stage["dependencies"]:
        raise PlanDependencyError("stage cannot depend on itself")
    return stage


def _snapshot(raw: Mapping) -> tuple[dict, str]:
    plan, encoded = _document(raw)
    _validate(plan)
    return plan, encoded


def validate_plan(raw: Mapping) -> dict:
    """Return a fresh plain dict/list snapshot, or raise PlanError.

    Accept A009 mapping data, including tuples as arrays. Stage order is a
    scheduling preference, not permission to run before a dependency.
    """
    return _snapshot(raw)[0]


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for name, value in pairs:
        if name in result:
            raise PlanFormatError("duplicate JSON field")
        result[name] = value
    return result


def _reject_number(_token: str) -> None:
    raise PlanFormatError("only integer JSON numbers are allowed")


def parse_plan(text: str | bytes) -> dict:
    """Decode a strict UTF-8 JSON document into a validated dict or raise PlanError."""
    if type(text) is not str and type(text) is not bytes:
        raise PlanFormatError("expected JSON text or UTF-8 bytes")
    try:
        if len(text) > _MAX_BYTES:
            raise PlanFormatError("plan document exceeds 1 MiB")
        if type(text) is bytes:
            text = text.decode("utf-8")
        elif len(text.encode("utf-8")) > _MAX_BYTES:
            raise PlanFormatError("plan document exceeds 1 MiB")
        data = json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_reject_number, parse_float=_reject_number)
    except PlanError:
        raise
    except (ValueError, RecursionError, OverflowError):
        raise PlanFormatError("invalid UTF-8 JSON plan document") from None
    return validate_plan(data)


def serialize_plan(raw: Mapping) -> str:
    """Validate and return A009 canonical JSON without a newline, or raise PlanError."""
    return _snapshot(raw)[1]


def plan_digest(raw: Mapping) -> str:
    """Return the validated plan's A009 SHA-256 for Binding, or raise PlanError."""
    return digest(validate_plan(raw))
