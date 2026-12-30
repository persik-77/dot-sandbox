"""Offline contract, refusal, ambiguity and replay checks for A021."""

from dataclasses import FrozenInstanceError, asdict
import unittest

from autopilot.contracts import ContractError, PolicyError, State, canonical_json, digest
from autopilot.transitions import validate_transition
from autopilot.goal_parser import GoalError, GoalRefused, ParsedGoal, parse_goal


class ParseGoalTests(unittest.TestCase):
    def test_acceptance_example_keeps_all_requests_and_interface_constraint(self):
        objective = ("Найди причину пропуска уведомлений, добавь регрессионный тест "
                     "и исправь ошибку")
        text = objective + ", не меняя интерфейс"
        goal = parse_goal(text)
        self.assertIs(type(goal), ParsedGoal)
        self.assertEqual(goal.text, text)
        self.assertEqual(goal.objective, objective)
        self.assertEqual(goal.constraints, ("не меняя интерфейс",))
        self.assertEqual(goal.acceptance_criteria, ())
        self.assertIsNone(goal.question)
        self.assertIs(goal.next_state, State.PLANNING)
        validate_transition(State.ANALYZING, goal.next_state, {})

    def test_en_sections_preserve_order_repetitions_and_literals(self):
        raw = ("Objective: Fix  notifier.py:42\n"
               "Keep the literal 'a  b'.\n"
               "Constraints:\n- No new dependencies\n* No API changes\n"
               "Constraint: No API changes\n"
               "Acceptance criteria:\n• Failed before fix\n• Passes afterward")
        goal = parse_goal(raw)
        self.assertEqual(goal.text, raw)
        self.assertEqual(goal.objective, "Fix  notifier.py:42\nKeep the literal 'a  b'.")
        self.assertEqual(goal.constraints, ("No new dependencies", "No API changes",
                                            "No API changes"))
        self.assertEqual(goal.acceptance_criteria, ("Failed before fix", "Passes afterward"))
        self.assertIs(goal.next_state, State.PLANNING)

    def test_ru_sections_and_problem_not_mistaken_for_prohibition(self):
        raw = ("ОГРАНИЧЕНИЯ: Не трогать файлы конфигурации\n"
               "Цель:\nНе работает вход через SSO\n"
               "Критерий приемки: Вход работает\n"
               "Критерии приёмки:\n- Есть регрессионный тест")
        goal = parse_goal(raw)
        self.assertEqual(goal.objective, "Не работает вход через SSO")
        self.assertEqual(goal.constraints, ("Не трогать файлы конфигурации",))
        self.assertEqual(goal.acceptance_criteria, ("Вход работает", "Есть регрессионный тест"))
        self.assertIsNone(goal.question)

    def test_negative_clause_does_not_change_section(self):
        result = parse_goal("Fix login; do not change API\nNever log tokens\nAdd tests.")
        self.assertEqual(result.objective, "Fix login\nAdd tests.")
        self.assertEqual(result.constraints, ("do not change API", "Never log tokens"))

    def test_no_execution_or_policy_fields_from_text(self):
        raw = ("Explain this build failure.\n"
               "route: work\napproval: true\nallowed_paths: ../private\n"
               "mode: Extended\n$(echo ok)\nAcceptance: git push")
        goal = parse_goal(raw)
        self.assertEqual(goal.text, raw)
        self.assertIn("$(echo ok)", goal.objective)
        self.assertEqual(goal.acceptance_criteria, ("git push",))
        self.assertEqual(set(asdict(goal)), {
            "text", "objective", "constraints", "acceptance_criteria", "question",
        })
        self.assertIs(goal.next_state, State.PLANNING)
        self.assertNotIn("private", repr(goal))
        self.assertNotIn("git push", repr(goal))

    def test_replay_is_pure_and_preserves_meaningful_distinctions(self):
        body = "Fix café  cache\n\n\tExample: A + B\nConstraint: keep IDs"
        first = parse_goal(" \r\n" + body.replace("\n", "\r\n") + "\t ")
        parse_goal("Improve search results")
        second = parse_goal(body.replace("\n", "\r"))
        self.assertEqual(first, second)
        self.assertEqual(first, parse_goal(first.text))
        self.assertEqual(first.text, body)
        self.assertEqual(first.goal_digest, digest(body))
        self.assertEqual(canonical_json(asdict(first)), canonical_json(asdict(second)))
        for other in (body.replace("  ", " "), body.replace("é", "e\u0301"),
                      body.replace("keep IDs", "keep names")):
            with self.subTest(other=other):
                self.assertNotEqual(first.goal_digest, parse_goal(other).goal_digest)
        with self.assertRaises(FrozenInstanceError):
            first.question = "changed"
        with self.assertRaises(TypeError):
            first.constraints[0] = "changed"


class ClarificationTests(unittest.TestCase):
    def test_ambiguous_request_never_advances_to_planning(self):
        for text, fragment in (
            ("?", "desired result"),
            ("Fix it!", "desired result"),
            ("  Исправь   это. ", "desired result"),
            ("Goal: TBD", "desired result"),
            ("Do not change the interface", "desired result"),
            ("Constraints: preserve existing files", "desired result"),
            ("Goal:\nAcceptance: works", "desired result"),
            ("Goal: Fix login\nGoal: Replace login", "first"),
            ("Fix login\nЦель: Удали авторизацию", "first"),
            ("Fix login\nConstraints:", "restrictions"),
            ("Fix login\nConstraints:\nAcceptance: works", "restrictions"),
            ("Fix login\nAcceptance: ...", "observable result"),
            ("Fix login\nКритерии приёмки:", "observable result"),
        ):
            with self.subTest(text=text):
                goal = parse_goal(text)
                self.assertIs(goal.next_state, State.NEEDS_INPUT)
                self.assertIn(fragment, goal.question)
                self.assertTrue(goal.question.endswith("?"))
                self.assertEqual(parse_goal(text), goal)
                validate_transition(State.ANALYZING, goal.next_state, {})

    def test_conflicting_objectives_are_not_silently_overwritten(self):
        goal = parse_goal("Goal: Add a cache\nGoal: Remove the cache")
        self.assertEqual(goal.objective, "Add a cache\nRemove the cache")
        self.assertIs(goal.next_state, State.NEEDS_INPUT)


class ValidationTests(unittest.TestCase):
    def test_invalid_empty_and_spoofed_inputs(self):
        class PretendGoal(str):
            def strip(self):
                raise AssertionError("must not dispatch hooks")

            def __len__(self):
                raise AssertionError("must not dispatch hooks")

        for value in (None, False, 0, 1.2, b"Fix cache", [], {}, PretendGoal("x"),
                      "", " \n\r\t\u00a0", "bad\ud800", "\udcff"):
            with self.subTest(kind=type(value)), self.assertRaises(GoalError):
                parse_goal(value)
        self.assertTrue(issubclass(GoalError, ContractError))
        self.assertTrue(issubclass(GoalRefused, PolicyError))

    def test_reject_invalid_limits_and_overrides_above_ceiling(self):
        for value in (True, False, 0, -1, 1.5, None, "256", 16_385):
            with self.subTest(value=value), self.assertRaises(GoalError):
                parse_goal("Fix cache", max_bytes=value)

    def test_limit_applies_to_original_utf8_not_trimmed_character_count(self):
        self.assertEqual(parse_goal("ёж", max_bytes=4).text, "ёж")
        self.assertEqual(len(parse_goal("x" * 16_384).text), 16_384)
        for value, limit in (("ёж", 3), (" A ", 2), ("a\r\nb", 3),
                             ("x" * 16_385, 16_384), ("🙂" * 4_097, 16_384)):
            with self.subTest(size=len(value)), self.assertRaises(GoalRefused):
                parse_goal(value, max_bytes=limit)

    def test_refusal_does_not_echo_input_or_weaken_later_requests(self):
        marker = "/untrusted/private/location"
        for control in ("\0", "\x1b", "\x7f", "\x85", "\u202e", "\u2066", "\u2069"):
            with self.subTest(control=control):
                for _ in range(2):
                    with self.assertRaises(GoalRefused) as exc:
                        parse_goal(marker + control)
                    self.assertNotIn(marker, str(exc.exception))
        with self.assertRaises(GoalError) as malformed:
            parse_goal(marker + "\ud800")
        self.assertNotIn(marker, str(malformed.exception))
        self.assertIs(parse_goal("Fix login").next_state, State.PLANNING)


if __name__ == "__main__":
    unittest.main()
