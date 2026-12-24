"""Offline graph preflight tests, independent of the scheduler implementation."""

from copy import deepcopy
from itertools import permutations, product
from types import MappingProxyType
import unittest

from autopilot.contracts import ContractError
from autopilot.stage_graph import (
    DependencyCycleError, DependencyError, DuplicateDependencyError,
    DuplicateStageError, UnknownDependencyError, validate_dependencies,
)


class DependencyTests(unittest.TestCase):
    def test_isolated_stages_and_exact_ids(self):
        self.assertEqual(validate_dependencies({"one": []}), ("one",))
        ids = ("B", "b", "é", "e\u0301", "сборка 1")
        self.assertEqual(validate_dependencies({key: () for key in ids}), tuple(sorted(ids)))

    def test_ready_queue_includes_newly_unblocked_stages_immediately(self):
        graph = {"z": (), "d": ["c", "b"], "c": ["a"], "b": ["a"], "a": []}
        expected = ("a", "b", "c", "d", "z")
        original = deepcopy(graph)
        pairs = tuple((key, tuple(reversed(deps))) for key, deps in reversed(graph.items()))
        for stages in (graph, MappingProxyType(graph), pairs, [list(row) for row in pairs]):
            self.assertEqual(validate_dependencies(stages), expected)
        self.assertEqual(graph, original)

    def test_repeated_calls_do_not_reuse_or_mutate_a_plan(self):
        stages = {"a": ["b"], "b": []}
        first = validate_dependencies(stages)
        self.assertEqual(validate_dependencies(stages), first)
        stages["b"].append("a")
        for _ in range(2):
            with self.assertRaises(DependencyCycleError) as error:
                validate_dependencies(stages)
            self.assertEqual(error.exception.cycle, ("a", "b", "a"))
        stages["a"].clear()
        self.assertEqual(validate_dependencies(stages), ("a", "b"))
        self.assertEqual(first, ("b", "a"))

    def test_refuse_empty_or_malformed_graphs_and_rows(self):
        self.assertTrue(issubclass(DependencyError, ContractError))
        for value in (None, {}, [], (), "", b"a", 1, False, object(), iter(()),
                      ["ab"], [("a",)], [("a", [], "b")], [{"a": []}],
                      {"a": "b"}, {"a": None}, {"a": {}}, {"a": {"b"}},
                      {"a": [("b",)]}, {"a": [True]}, {"a": [[]]}):
            with self.subTest(value=value), self.assertRaises(DependencyError):
                validate_dependencies(value)

    def test_refuse_bad_stage_and_prerequisite_ids(self):
        for bad in (None, 1, True, "", " ", " a", "a ", "a\nb", "a\x00", "\ud800", []):
            for rows in ([(bad, [])], [("root", [bad])]):
                with self.subTest(rows=rows), self.assertRaises(DependencyError) as error:
                    validate_dependencies(rows)
                self.assertIs(type(error.exception), DependencyError)

    def test_duplicate_declarations_never_collapse(self):
        for deps in ([], ["b"]):
            with self.assertRaises(DuplicateStageError):
                validate_dependencies([("a", []), ("b", []), ("a", deps)])
        with self.assertRaises(DuplicateDependencyError):
            validate_dependencies({"b": ["a", "a"], "a": []})

    def test_unknown_references_precede_cycles_and_are_complete(self):
        graph = {"z": ["x", "a", "missing"], "a": ["a"], "b": ["x"]}
        expected = (("b", "x"), ("z", "missing"), ("z", "x"))
        for rows in (graph, [(k, v[::-1]) for k, v in reversed(graph.items())]):
            with self.assertRaises(UnknownDependencyError) as error:
                validate_dependencies(rows)
            self.assertEqual(error.exception.references, expected)

    def test_disconnected_self_cycle_refuses_the_whole_plan(self):
        with self.assertRaises(DependencyCycleError) as error:
            validate_dependencies({"a": [], "b": ["a"], "z": ["z"]})
        self.assertEqual(error.exception.cycle, ("z", "z"))

    def test_witness_excludes_blocked_tail_and_is_canonical(self):
        graph = {"0": ["free", "z", "d"], "a": ["e"], "d": ["a"], "e": ["d"],
                 "free": [], "z": ["z"]}
        for rows in (graph, [(k, v[::-1]) for k, v in reversed(graph.items())]):
            with self.assertRaises(DependencyCycleError) as error:
                validate_dependencies(rows)
            self.assertEqual(error.exception.cycle, ("a", "e", "d", "a"))

    def test_safe_messages_and_inconsistent_input(self):
        private = "/private/fixture/detail"

        class Broken(dict):
            def items(self):
                raise OSError(private)

        class Disagrees(dict):
            def items(self):
                return [("a", [])]

        for graph in (Broken(a=[]), Disagrees(a=["a"]), {"a": [private]},
                      {private: [private]}, {private: "not-an-array"}):
            with self.assertRaises(DependencyError) as error:
                validate_dependencies(graph)
            self.assertNotIn(private, str(error.exception))

    def test_deep_graphs_do_not_depend_on_python_recursion(self):
        ids = [f"s{i:04d}" for i in range(3000)]
        graph = {stage: ids[i + 1:i + 2] for i, stage in enumerate(ids)}
        self.assertEqual(validate_dependencies(graph), tuple(reversed(ids)))
        graph[ids[-1]] = [ids[0]]
        with self.assertRaises(DependencyCycleError) as error:
            validate_dependencies(graph)
        self.assertEqual(error.exception.cycle, (*ids, ids[0]))

    def test_all_three_stage_graphs_against_permutation_oracle(self):
        nodes = ("c", "a", "b")
        edges = tuple(product(nodes, repeat=2))
        for mask in range(1 << len(edges)):
            graph = {node: [] for node in nodes}
            for bit, (stage, dep) in enumerate(edges):
                if mask & (1 << bit):
                    graph[stage].append(dep)
            orders = [order for order in permutations(nodes) if all(
                order.index(dep) < order.index(stage)
                for stage, deps in graph.items() for dep in deps
            )]
            with self.subTest(mask=mask):
                if orders:
                    self.assertEqual(validate_dependencies(graph), min(orders))
                else:
                    with self.assertRaises(DependencyCycleError) as error:
                        validate_dependencies(graph)
                    witness = error.exception.cycle
                    self.assertGreaterEqual(len(witness), 2)
                    self.assertEqual(witness[0], witness[-1])
                    self.assertEqual(witness[0], min(witness))
                    self.assertEqual(len(set(witness)), len(witness) - 1)
                    for stage, dep in zip(witness, witness[1:]):
                        self.assertIn(dep, graph[stage])


if __name__ == "__main__":
    unittest.main()
