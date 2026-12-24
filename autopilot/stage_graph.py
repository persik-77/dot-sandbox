"""Validate the entire stage graph before any scheduler or executor can start."""

from collections.abc import Mapping
from heapq import heapify, heappop, heappush
import json

from autopilot.contracts import ContractError, canonical_json

__all__ = (
    "DependencyError", "DuplicateStageError", "DuplicateDependencyError",
    "UnknownDependencyError", "DependencyCycleError", "validate_dependencies",
)

_Dependencies = list[str] | tuple[str, ...]
_Row = tuple[str, _Dependencies] | list[str | _Dependencies]
_Stages = Mapping[str, _Dependencies] | list[_Row] | tuple[_Row, ...]


class DependencyError(ContractError):
    """The graph is empty, malformed or unsafe to schedule."""


class DuplicateStageError(DependencyError):
    """Two rows declare the same stage ID, even if their dependencies agree."""


class DuplicateDependencyError(DependencyError):
    """A stage declares the same prerequisite more than once."""


class UnknownDependencyError(DependencyError):
    """references contains all (stage, missing prerequisite) pairs, sorted."""

    def __init__(self, references: tuple[tuple[str, str], ...]):
        self.references = references
        super().__init__(f"Unknown stage dependencies: {len(references)} reference(s)")


class DependencyCycleError(DependencyError):
    """cycle is a closed path of IDs, each depending on the next one."""

    def __init__(self, cycle: tuple[str, ...]):
        self.cycle = cycle
        super().__init__(f"Dependency cycle involving {len(cycle) - 1} stage(s)")


def _identifier(value: object) -> str:
    if (type(value) is not str or not value or value != value.strip()
            or not value.isprintable()):
        raise DependencyError("Expected a nonempty printable ID without surrounding whitespace")
    return value


def _graph(stages: _Stages) -> dict[str, tuple[str, ...]]:
    # Match A015: A009 detaches data, checks mapping views and enforces a
    # finite snapshot budget. Neither user callbacks nor raw IDs enter messages.
    try:
        data = json.loads(canonical_json(stages))
    except Exception:
        raise DependencyError("Invalid stage dependency data") from None
    if not isinstance(data, (dict, list)) or not data:
        raise DependencyError("Expected a nonempty stage mapping or sequence of pairs")

    graph = {}
    for row in data.items() if isinstance(data, dict) else data:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            raise DependencyError("Expected a pair of stage ID and dependencies")
        stage = _identifier(row[0])
        if stage in graph:
            raise DuplicateStageError("Duplicate stage ID")
        if not isinstance(row[1], list):
            raise DependencyError("Expected a list or tuple of prerequisite IDs")
        dependencies = tuple(_identifier(item) for item in row[1])
        if len(set(dependencies)) != len(dependencies):
            raise DuplicateDependencyError("Duplicate dependency within a stage")
        graph[stage] = dependencies

    missing = tuple(sorted(
        (stage, dep) for stage, deps in graph.items() for dep in deps if dep not in graph
    ))
    if missing:
        raise UnknownDependencyError(missing)
    return graph


def _cycle(graph: dict[str, tuple[str, ...]], blocked: set[str]) -> tuple[str, ...]:
    # Every remaining stage has a remaining prerequisite. Follow one canonical
    # edge until a repeat; the prefix may be blocked but is not on the cycle.
    positions = {}
    path = []
    stage = min(blocked)
    while stage not in positions:
        positions[stage] = len(path)
        path.append(stage)
        stage = min(dep for dep in graph[stage] if dep in blocked)
    loop = path[positions[stage]:]
    pivot = loop.index(min(loop))
    return tuple(loop[pivot:] + loop[:pivot] + [loop[pivot]])


def validate_dependencies(stages: _Stages) -> tuple[str, ...]:
    """Return the lexicographically least dependency-first order, or raise.

    Supply a nonempty mapping of stage ID to prerequisites, or a list/tuple
    of (ID, prerequisites) pairs. Use pairs before constructing a dict to catch
    duplicate stage IDs. Each prerequisite collection is a list or tuple; an
    empty one declares a root. IDs are nonempty printable UTF-8 strings without
    surrounding whitespace. Matching is exact, with no case or Unicode folding.

    Raises DependencyError for malformed data or A009 snapshot failures,
    DuplicateStageError or DuplicateDependencyError for repeated declarations,
    UnknownDependencyError for missing references (checked before cycles), and
    DependencyCycleError for any cycle, including self-dependencies. Diagnostics
    expose caller-supplied IDs as structured data only. No partial order is
    returned. An order is not permission to run or evidence of prior success.
    """
    graph = _graph(stages)
    remaining = {stage: len(deps) for stage, deps in graph.items()}
    dependents = {stage: [] for stage in graph}
    for stage, deps in graph.items():
        for dep in deps:
            dependents[dep].append(stage)

    ready = [stage for stage, count in remaining.items() if not count]
    heapify(ready)
    order = []
    while ready:
        stage = heappop(ready)
        order.append(stage)
        for child in dependents[stage]:
            remaining[child] -= 1
            if remaining[child] == 0:
                heappush(ready, child)

    if len(order) != len(graph):
        blocked = {stage for stage, count in remaining.items() if count}
        raise DependencyCycleError(_cycle(graph, blocked))
    return tuple(order)
