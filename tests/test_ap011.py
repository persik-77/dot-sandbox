"""Offline contract tests for the A011 matrix, using the real A009/A010."""

import unittest
from collections import UserDict, UserList
from collections.abc import Mapping, Sequence
from copy import deepcopy
from itertools import product
from types import MappingProxyType
from unittest.mock import patch

from autopilot.contracts import CheckStatus, ContractError, State as S
from autopilot.state_guards import completion_allowed, validate_context
from autopilot.transitions import ALLOWED, validate_transition


def _expected_edges():
    """Construct an oracle from the normal path plus independent cross-cutting rules."""
    edges = {
        (S.CREATED, S.ANALYZING),
        (S.ANALYZING, S.PLANNING),
        (S.PLANNING, S.APPROVAL_REQUIRED),
        (S.PLANNING, S.PREPARING),
        (S.APPROVAL_REQUIRED, S.PREPARING),
        (S.PREPARING, S.RUNNING),
        (S.RUNNING, S.VERIFYING),
        (S.VERIFYING, S.PREPARING),
        (S.VERIFYING, S.REVIEW_REQUIRED),
        (S.VERIFYING, S.COMPLETED),
        (S.REVIEW_REQUIRED, S.PREPARING),
        (S.REVIEW_REQUIRED, S.COMPLETED),
    }
    terminals = {S.CANCELLED, S.FAILED, S.COMPLETED}
    active = {S.CREATED, S.ANALYZING, S.PLANNING, S.PREPARING, S.RUNNING, S.VERIFYING}
    edges.update(product(set(S) - terminals, (S.FAILED, S.CANCELLED)))
    edges.update(product(active, (S.PAUSED, S.NEEDS_INPUT, S.RECOVERING)))
    edges.update((hold, S.RECOVERING) for hold in (S.PAUSED, S.NEEDS_INPUT))
    edges.update(
        (S.RECOVERING, target)
        for target in (
            S.ANALYZING, S.PLANNING, S.PREPARING, S.VERIFYING, S.APPROVAL_REQUIRED,
            S.REVIEW_REQUIRED, S.PAUSED, S.NEEDS_INPUT,
        )
    )
    return edges


def _facts(target, **changes):
    facts = dict(
        cancelled=target is S.CANCELLED,
        approval_required=True,
        approved=target is not S.APPROVAL_REQUIRED,
        review_required=True,
        reviewed=target is not S.REVIEW_REQUIRED,
        writers_stopped=True,
        frozen=True,
        binding_current=True,
        source_unchanged=True,
        scope_valid=True,
        protected_unchanged=True,
        suite_valid=True,
        replay_passed=True,
        artifacts_valid=True,
        all_stages_done=True,
        required_checks=["unit", "replay"],
        results={"unit": CheckStatus.PASSED, "replay": CheckStatus.PASSED},
    )
    facts.update(changes)
    return facts


# Concrete provenance making each productive recovery edge legal.
_VALID_ORIGINS = {
    S.ANALYZING: S.CREATED,
    S.PLANNING: S.ANALYZING,
    S.APPROVAL_REQUIRED: S.PLANNING,
    S.PREPARING: S.VERIFYING,
    S.VERIFYING: S.RUNNING,
    S.REVIEW_REQUIRED: S.VERIFYING,
}


class _ItemView(UserDict):
    """Use ordinary iteration and indexed values but a separate items() view."""

    def __init__(self, facts, entries):
        super().__init__(facts)
        self.entries = tuple(entries)

    def items(self):
        return self.entries


class _TextKey(str):
    def __new__(cls, text, hash_value, display):
        key = super().__new__(cls, text)
        key.hash_value = hash_value
        key.display = display
        return key

    def __hash__(self):
        return self.hash_value

    def __eq__(self, other):
        return self is other

    def __str__(self):
        return self.display


class _KeyView(UserDict):
    """Keep normal iteration/indexed reads but expose custom keys or length."""

    def __init__(self, facts, names, count):
        super().__init__(facts)
        self.names = tuple(names)
        self.count = count

    def keys(self):
        return self.names

    def __len__(self):
        return self.count


class _ShortIteration(Sequence):
    def __getitem__(self, index):
        return ("unit", "replay")[index]

    def __len__(self):
        return 2

    def __iter__(self):
        return iter(("unit",))


_UNREADABLE = object()


class _ProjectionMapping(Mapping):
    """Expose three differently readable keys with the same stored text."""

    def __init__(self, base, field, paired, indexed):
        self.rest = {key: value for key, value in base.items() if key != field}
        self.projections = (
            _TextKey(field, 11, "iteration"),
            _TextKey(field, 21, "keys view"),
            _TextKey(field, 31, "items view"),
        )
        self.paired = paired
        self.indexed = indexed
        self.reads = [0, 0, 0]

    def __iter__(self):
        yield self.projections[0]
        yield from self.rest

    def keys(self):
        return (*reversed(self.rest), self.projections[1])

    def items(self):
        return (*self.rest.items(), (self.projections[2], self.paired))

    def __len__(self):
        return len(self.rest) + 1

    def __getitem__(self, key):
        for pos, original in enumerate(self.projections):
            if key is original:
                self.reads[pos] += 1
                value = self.indexed[pos]
                if value is _UNREADABLE:
                    raise OSError("test read error")
                return value
        return self.rest[key]


def _projection_facts(field, paired, indexed):
    complete = _facts(S.COMPLETED)
    if field == "results.replay":
        statuses = dict(complete["results"], optional=CheckStatus.FAILED)
        projection = _ProjectionMapping(statuses, "replay", paired, indexed)
        return dict(complete, results=projection), projection
    projection = _ProjectionMapping(complete, field, paired, indexed)
    return projection, projection


class TransitionTests(unittest.TestCase):
    def assert_denied(self, current, target, facts):
        with self.assertRaises(ContractError):
            validate_transition(current, target, facts)

    def test_all_state_pairs_even_with_every_edge_grant(self):
        edges = _expected_edges()
        self.assertEqual(len(edges), 62)
        self.assertIsInstance(ALLOWED, dict)
        self.assertEqual(set(ALLOWED), set(S))
        for state, targets in ALLOWED.items():
            self.assertIsInstance(state, S)
            self.assertIsInstance(targets, frozenset)
            self.assertTrue(all(isinstance(t, S) for t in targets))
        for current, target in product(S, repeat=2):
            with self.subTest(current=current, target=target):
                allowed = (current, target) in edges
                self.assertEqual(target in ALLOWED[current], allowed)
                facts = _facts(target, retry_authorized=True)
                if current is S.RECOVERING and target in _VALID_ORIGINS:
                    facts.update(reconciled=True, recovery_origin=_VALID_ORIGINS[target])
                if allowed:
                    self.assertIsNone(validate_transition(current, target, facts))
                else:
                    self.assert_denied(current, target, facts)

    def test_decisions_are_explicit_even_if_requirement_flag_changes(self):
        for current, target, key in (
            (S.APPROVAL_REQUIRED, S.PREPARING, "approved"),
            (S.REVIEW_REQUIRED, S.PREPARING, "reviewed"),
            (S.REVIEW_REQUIRED, S.COMPLETED, "reviewed"),
        ):
            facts = _facts(target, approval_required=False, review_required=False,
                           next_stage_ready=True)
            del facts[key]
            self.assert_denied(current, target, facts)
            for value in (False, None, 1, "true", [True]):
                with self.subTest(state=current, target=target, value=value):
                    self.assert_denied(current, target, {**facts, key: value})

    def test_productive_recovery_requires_both_reconciliation_and_valid_origin(self):
        for target, origin in _VALID_ORIGINS.items():
            facts = _facts(target, recovery_origin=origin, retry_authorized=True)
            self.assert_denied(S.RECOVERING, target, facts)
            for value in (False, 1, None, "yes", [True]):
                with self.subTest(target=target, value=value):
                    self.assert_denied(S.RECOVERING, target, dict(facts, reconciled=value))
            positive = dict(facts, reconciled=True)
            self.assertIsNone(validate_transition(S.RECOVERING, target, positive))
            del positive["recovery_origin"]
            self.assert_denied(S.RECOVERING, target, positive)
            for invalid in (
                None, origin.value, S.PAUSED, S.NEEDS_INPUT, S.RECOVERING,
                S.COMPLETED, S.FAILED, S.CANCELLED, True, [],
            ):
                with self.subTest(target=target, origin=invalid):
                    self.assert_denied(
                        S.RECOVERING, target, dict(positive, recovery_origin=invalid)
                    )
        for target in (S.PAUSED, S.NEEDS_INPUT):
            self.assertIsNone(validate_transition(S.RECOVERING, target, _facts(target)))

    def test_fail_or_cancel_without_decisions_or_reconciliation(self):
        for current, target in product(
            (S.APPROVAL_REQUIRED, S.REVIEW_REQUIRED, S.RECOVERING),
            (S.FAILED, S.CANCELLED),
        ):
            with self.subTest(current=current, target=target):
                facts = _facts(target, approved=False, reviewed=False)
                self.assertIsNone(validate_transition(current, target, facts))

    def test_preparing_after_verification_or_review_needs_either_grant(self):
        target = S.PREPARING
        for current in (S.VERIFYING, S.REVIEW_REQUIRED):
            facts = _facts(target, reconciled=True)
            self.assert_denied(current, target, facts)
            for key in ("retry_authorized", "next_stage_ready"):
                with self.subTest(current=current, key=key):
                    self.assertIsNone(validate_transition(current, target, {**facts, key: True}))
                    for value in (False, 1, "yes", [True], None):
                        self.assert_denied(current, target, {**facts, key: value})
        for current in (S.PLANNING, S.APPROVAL_REQUIRED):
            self.assertIsNone(validate_transition(current, target, _facts(target)))

    def test_recovery_paths_keep_verification_origin_and_require_retry_grant(self):
        # Paths model consecutive journal states. Integration must derive the
        # provenance from actual stored events, not from caller-provided facts.
        for intermediate in (
            (S.RECOVERING,),
            (S.PAUSED, S.RECOVERING),
            (S.NEEDS_INPUT, S.RECOVERING),
            (S.RECOVERING, S.PAUSED, S.RECOVERING, S.NEEDS_INPUT, S.RECOVERING),
        ):
            path = (S.VERIFYING, *intermediate)
            for source, target in zip(path, path[1:]):
                self.assertIsNone(validate_transition(source, target, _facts(target)))
            target = S.PREPARING
            facts = _facts(target, reconciled=True, recovery_origin=path[0])
            with self.subTest(path=path):
                self.assert_denied(path[-1], target, facts)
                self.assert_denied(path[-1], target, dict(facts, resume_existing_attempt=True))
                for flag in ("retry_authorized", "next_stage_ready"):
                    for invalid in (False, 1, "yes", None, [True]):
                        self.assert_denied(path[-1], target, {**facts, flag: invalid})
                    self.assertIsNone(validate_transition(path[-1], target, {**facts, flag: True}))

    def test_recovery_replays_decisions_and_cannot_rewind_to_planning(self):
        for target in (S.ANALYZING, S.PLANNING, S.APPROVAL_REQUIRED):
            self.assert_denied(
                S.RECOVERING, target,
                _facts(target, reconciled=True, recovery_origin=S.VERIFYING),
            )
        # Resuming verification does not itself take the retry edge.
        self.assertIsNone(validate_transition(
            S.RECOVERING, S.VERIFYING,
            _facts(S.VERIFYING, reconciled=True, recovery_origin=S.VERIFYING),
        ))
        target = S.PREPARING
        for origin, flag in ((S.APPROVAL_REQUIRED, "approved"), (S.REVIEW_REQUIRED, "reviewed")):
            facts = _facts(
                target, reconciled=True, recovery_origin=origin, retry_authorized=True,
                approval_required=False, review_required=False,
            )
            self.assert_denied(S.RECOVERING, target, {**facts, flag: False})
            self.assertIsNone(validate_transition(S.RECOVERING, target, facts))

    def test_recovery_distinguishes_existing_preparation_from_new_attempt(self):
        target = S.PREPARING
        facts = _facts(target, reconciled=True, recovery_origin=S.PREPARING)
        self.assert_denied(S.RECOVERING, target, facts)
        self.assert_denied(S.RECOVERING, target, dict(facts, retry_authorized=True))
        self.assert_denied(S.RECOVERING, target, dict(facts, resume_existing_attempt=1))
        self.assert_denied(
            S.RECOVERING, target, dict(facts, resume_existing_attempt=True, approved=False)
        )
        self.assertIsNone(validate_transition(
            S.RECOVERING, target, dict(facts, resume_existing_attempt=True),
        ))
        # Initial preparation is still reachable logically from planning.
        self.assertIsNone(validate_transition(
            S.RECOVERING, target, _facts(target, reconciled=True, recovery_origin=S.PLANNING),
        ))

    def test_grants_do_not_bypass_a010_invariants(self):
        for current, target, changes in (
            (S.PLANNING, S.PREPARING, {"approved": False}),
            (S.VERIFYING, S.PREPARING, {"approved": False}),
            (S.PREPARING, S.RUNNING, {"approved": False}),
            (S.RUNNING, S.VERIFYING, {"writers_stopped": False}),
            (S.RECOVERING, S.VERIFYING, {"frozen": False}),
            (S.RECOVERING, S.PREPARING, {"approved": False}),
            (S.VERIFYING, S.COMPLETED, {"cancelled": True}),
            (S.VERIFYING, S.COMPLETED, {"reviewed": False}),
            (S.REVIEW_REQUIRED, S.COMPLETED, {"binding_current": False}),
            (S.REVIEW_REQUIRED, S.COMPLETED, {"results": {"unit": CheckStatus.PASSED}}),
        ):
            with self.subTest(current=current, target=target, changes=changes):
                facts = _facts(target, retry_authorized=True, **changes)
                if current is S.RECOVERING:
                    facts.update(reconciled=True, recovery_origin=_VALID_ORIGINS[target])
                self.assert_denied(current, target, facts)

    def test_read_only_mapping_and_no_mutation(self):
        facts = _facts(
            S.PREPARING, reconciled=True, retry_authorized=True, recovery_origin=S.VERIFYING,
        )
        before = deepcopy(facts)
        self.assertIsNone(validate_transition(S.RECOVERING, S.PREPARING, MappingProxyType(facts)))
        self.assertEqual(facts, before)

    def test_reject_raw_strings_and_malformed_mappings(self):
        self.assert_denied(S.RECOVERING.value, S.PLANNING, _facts(S.PLANNING))
        self.assert_denied(S.VERIFYING, S.PREPARING.value, _facts(S.PREPARING))
        for malformed in (None, [], "facts", {1: True}):
            self.assert_denied(S.CREATED, S.ANALYZING, malformed)

    def test_conflicting_context_cannot_supply_a_missing_proof(self):
        class DuplicateFacts(dict):
            def items(self):
                return (*super().items(), ("retry_authorized", True))

        facts = DuplicateFacts(_facts(
            S.PREPARING, reconciled=True, recovery_origin=S.VERIFYING, retry_authorized=False,
        ))
        self.assert_denied(S.RECOVERING, S.PREPARING, facts)

    def test_items_cannot_invent_missing_decision_or_recovery_facts(self):
        recovery = dict(reconciled=True, recovery_origin=S.VERIFYING, retry_authorized=True)
        cases = (
            (S.APPROVAL_REQUIRED, S.PREPARING, "approved", {}),
            (S.REVIEW_REQUIRED, S.COMPLETED, "reviewed", {}),
            (S.RECOVERING, S.PREPARING, "reconciled", recovery),
            (S.RECOVERING, S.PREPARING, "retry_authorized", recovery),
            (S.RECOVERING, S.PREPARING, "recovery_origin", recovery),
            (
                S.RECOVERING, S.PREPARING, "resume_existing_attempt",
                dict(reconciled=True, recovery_origin=S.PREPARING, resume_existing_attempt=True),
            ),
        )
        for current, target, omitted, extra in cases:
            with self.subTest(current=current, target=target, omitted=omitted):
                honest = _facts(target, **extra)
                self.assertIsNone(validate_transition(current, target, honest))
                listed = dict(honest)
                del listed[omitted]
                with self.assertRaisesRegex(ContractError, "unlisted key"):
                    validate_transition(current, target, _ItemView(listed, honest.items()))

    def test_items_cannot_invent_missing_completion_evidence(self):
        honest = _facts(S.COMPLETED)
        self.assertIsNone(validate_transition(S.VERIFYING, S.COMPLETED, honest))
        for omitted in honest:
            with self.subTest(omitted=omitted):
                listed = dict(honest)
                del listed[omitted]
                with self.assertRaisesRegex(ContractError, "unlisted key"):
                    validate_transition(
                        S.VERIFYING, S.COMPLETED, _ItemView(listed, honest.items())
                    )

    def test_items_omitting_a_listed_key_are_rejected(self):
        honest = _facts(
            S.PREPARING, reconciled=True, recovery_origin=S.VERIFYING,
            retry_authorized=True, next_stage_ready=True,
        )
        items = [(key, value) for key, value in honest.items() if key != "retry_authorized"]
        with self.assertRaisesRegex(ContractError, "omits a listed key"):
            validate_transition(S.RECOVERING, S.PREPARING, _ItemView(honest, items))

    def test_duplicate_transition_fields_are_rejected_by_exact_text(self):
        honest = _facts(
            S.PREPARING, reconciled=True, recovery_origin=S.VERIFYING,
            resume_existing_attempt=False, retry_authorized=True, next_stage_ready=True,
        )
        for name in (
            "reconciled", "recovery_origin", "resume_existing_attempt",
            "retry_authorized", "next_stage_ready",
        ):
            for twin in (name, _TextKey(name, 12345, "not the stored text")):
                for reverse in (False, True):
                    with self.subTest(name=name, alias=type(twin), reverse=reverse):
                        items = [*honest.items(), (twin, honest[name])]
                        if reverse:
                            items.reverse()
                        with self.assertRaisesRegex(ContractError, "duplicate fact key"):
                            validate_transition(
                                S.RECOVERING, S.PREPARING, _ItemView(honest, items)
                            )

    def test_duplicate_iterator_keys_rejected_even_with_distinct_hashes(self):
        honest = _facts(S.PREPARING)
        for reverse in (False, True):
            keys = [
                _TextKey("approved", 11, "first"),
                _TextKey("approved", 22, "second"),
            ]
            if reverse:
                keys.reverse()
            facts = {name: value for name, value in honest.items() if name != "approved"}
            facts.update(zip(keys, (False, True)))
            self.assertEqual(len(facts), len(honest) + 1)
            with self.assertRaisesRegex(ContractError, "duplicate fact key in mapping iteration"):
                validate_transition(S.APPROVAL_REQUIRED, S.PREPARING, facts)

    def test_honest_mapping_views_agree_on_unmodified_key_text(self):
        honest = _facts(
            S.PREPARING, reconciled=True, recovery_origin=S.VERIFYING, retry_authorized=True,
        )
        entries = [
            (_TextKey(key, index, "unrelated representation"), value)
            for index, (key, value) in enumerate(honest.items())
        ]
        for facts in (UserDict(entries), MappingProxyType(dict(entries))):
            self.assertIsNone(validate_transition(S.RECOVERING, S.PREPARING, facts))

        disguised = [
            (_TextKey("approveｄ", 999, "approved"), value) if key == "approved" else (key, value)
            for key, value in honest.items()
        ]
        self.assert_denied(S.RECOVERING, S.PREPARING, UserDict(disguised))

    def test_inconsistent_items_cannot_change_indexed_evidence(self):
        honest = _facts(S.PREPARING)
        for indexed in (True, False):
            base = dict(honest, approved=indexed)
            items = dict(honest, approved=not indexed).items()
            with self.assertRaisesRegex(ContractError, "inconsistent boolean or state proof"):
                validate_transition(S.APPROVAL_REQUIRED, S.PREPARING, _ItemView(base, items))

        completion = _facts(S.COMPLETED)
        base = dict(completion, results={"unit": CheckStatus.PASSED, "replay": CheckStatus.FAILED})
        self.assert_denied(S.VERIFYING, S.COMPLETED, _ItemView(base, completion.items()))

    def test_keys_and_length_must_agree_at_both_mapping_levels(self):
        honest = _facts(S.COMPLETED)
        for field in ("facts", "results"):
            table = honest if field == "facts" else honest["results"]
            keys = tuple(table)
            cases = (
                (keys[1:], len(keys)),
                (keys + ("unlisted",), len(keys)),
                (keys + (keys[0],), len(keys)),
                (keys, len(keys) + 1),
            )
            for declared, measured in cases:
                with self.subTest(field=field, names=declared, measured=measured):
                    value = _KeyView(table, declared, measured)
                    facts = value if field == "facts" else dict(honest, results=value)
                    self.assert_denied(S.VERIFYING, S.COMPLETED, facts)

    def test_required_sequences_must_agree_on_exact_order_and_members(self):
        plain = _facts(S.COMPLETED)
        for competing in (["unit"], ["replay", "unit"], ["unit", "other"]):
            full = dict(plain, results={**plain["results"], "other": CheckStatus.PASSED})
            different = dict(full, required_checks=competing)
            for base, listed in ((full, different), (different, full)):
                with self.subTest(competing=competing, indexed=base["required_checks"]):
                    self.assertIsNone(validate_transition(S.VERIFYING, S.COMPLETED, base))
                    self.assert_denied(
                        S.VERIFYING, S.COMPLETED, _ItemView(base, listed.items()),
                    )

    def test_empty_missing_or_disguised_checks_cannot_complete(self):
        full = _facts(S.COMPLETED)
        for invalid in (
            (), ["unit", " "], ["unit", "unit"],
            [_TextKey("unit", 11, "other"), _TextKey("unit", 42, "third")],
            ["unit", "not_run"], "unit", _ShortIteration(),
        ):
            with self.subTest(invalid=invalid):
                self.assert_denied(
                    S.VERIFYING, S.COMPLETED, dict(full, required_checks=invalid),
                )
        for listed in ({}, {"unit": CheckStatus.PASSED}):
            self.assert_denied(S.VERIFYING, S.COMPLETED, dict(full, results=listed))

    def test_complete_rejects_conflicting_statuses_in_nested_and_outer_views(self):
        full = _facts(S.COMPLETED)
        passed = full["results"]
        for conflicting in (
            dict(passed, replay=CheckStatus.FAILED),
            dict(passed, replay=CheckStatus.PASSED.value),
            dict(passed, additional=CheckStatus.PASSED),
        ):
            for base, listed in ((passed, conflicting), (conflicting, passed)):
                with self.subTest(base=base, listed=listed):
                    nested = _ItemView(base, listed.items())
                    self.assert_denied(S.VERIFYING, S.COMPLETED, dict(full, results=nested))
                    outer = _ItemView(
                        dict(full, results=base), dict(full, results=listed).items(),
                    )
                    self.assert_denied(S.VERIFYING, S.COMPLETED, outer)

    def test_results_reject_duplicate_exact_text_id_in_items(self):
        full = _facts(S.COMPLETED)
        passed = full["results"]
        alias = _TextKey("replay", 55, "unrelated")
        for reverse in (False, True):
            entries = [*passed.items(), (alias, CheckStatus.FAILED)]
            if reverse:
                entries.reverse()
            facts = dict(full, results=_ItemView(passed, entries))
            self.assert_denied(S.VERIFYING, S.COMPLETED, facts)

    def test_conflicting_decision_authorization_and_origin_views_are_rejected(self):
        recovery = dict(reconciled=True, recovery_origin=S.VERIFYING, retry_authorized=True)
        for current, target, key, competing, extra in (
            (S.APPROVAL_REQUIRED, S.PREPARING, "approved", False, {}),
            (S.REVIEW_REQUIRED, S.COMPLETED, "reviewed", False, {}),
            (S.RECOVERING, S.PREPARING, "reconciled", False, recovery),
            (S.RECOVERING, S.PREPARING, "retry_authorized", False, recovery),
            (S.RECOVERING, S.PREPARING, "recovery_origin", S.PLANNING, recovery),
            (S.RECOVERING, S.PREPARING, "recovery_origin", S.VERIFYING.value, recovery),
        ):
            honest = _facts(target, **extra)
            other = {**honest, key: competing}
            for base, listed in ((honest, other), (other, honest)):
                with self.subTest(current=current, key=key, competing=competing):
                    self.assert_denied(current, target, _ItemView(base, listed.items()))

    def test_consistent_independent_compound_views_can_complete(self):
        full = _facts(S.COMPLETED)
        # One optional failed check must not replace mandatory passed checks.
        expected = dict(full["results"], optional=CheckStatus.FAILED)
        stable = _KeyView(expected, reversed(expected), len(expected))
        indexed = dict(full, required_checks=["unit", "replay"], results=stable)
        reordered = {
            _TextKey(name, score, "unused display"): status
            for score, (name, status) in enumerate(reversed(tuple(expected.items())))
        }
        listed = dict(full, required_checks=("unit", "replay"), results=UserDict(reordered))
        facts = _ItemView(indexed, reversed(tuple(listed.items())))
        self.assertIsNone(validate_transition(S.VERIFYING, S.COMPLETED, facts))
        self.assertIsNone(validate_transition(
            S.VERIFYING, S.COMPLETED,
            MappingProxyType(dict(full, results=MappingProxyType(expected))),
        ))
        self.assertEqual(full["required_checks"], ["unit", "replay"])
        self.assertEqual(stable.data, expected)

    def test_malformed_direct_reads_are_reported_as_contract_errors(self):
        class BrokenRead(_ItemView):
            def __getitem__(self, key):
                raise RuntimeError("read error")

        full = _facts(S.COMPLETED)
        statuses = full["results"]
        for facts in (
            BrokenRead(full, full.items()),
            dict(full, results=BrokenRead(statuses, statuses.items())),
        ):
            with self.assertRaisesRegex(ContractError, "could not be read consistently"):
                validate_transition(S.VERIFYING, S.COMPLETED, facts)

    def assert_context_completion_denied(self, facts):
        with self.assertRaises(ContractError):
            validate_context(S.COMPLETED, facts)
        self.assertFalse(completion_allowed(facts))

    def test_all_three_original_keys_are_checked_for_each_conflicting_read(self):
        for field, positive, alternative in (
            ("approved", True, False),
            ("required_checks", ("unit", "replay"), ("replay", "unit")),
            ("results.replay", CheckStatus.PASSED, CheckStatus.FAILED),
        ):
            for paired, differs in ((positive, alternative), (alternative, positive)):
                for pos in range(3):
                    with self.subTest(field=field, paired=paired, projection=pos):
                        values = [paired, paired, paired]
                        values[pos] = differs
                        facts, views = _projection_facts(field, paired, tuple(values))
                        self.assert_denied(S.VERIFYING, S.COMPLETED, facts)
                        self.assertEqual(views.reads[pos], 1)
                        self.assert_context_completion_denied(facts)

    def test_any_unreadable_original_key_rejects_the_same_evidence_in_both_paths(self):
        for field, value in (
            ("approved", True),
            ("required_checks", ("unit", "replay")),
            ("results.replay", CheckStatus.PASSED),
        ):
            for pos in range(3):
                with self.subTest(field=field, projection=pos):
                    values = [value, value, value]
                    values[pos] = _UNREADABLE
                    facts, views = _projection_facts(field, value, tuple(values))
                    self.assert_denied(S.VERIFYING, S.COMPLETED, facts)
                    self.assertEqual(views.reads[pos], 1)
                    self.assert_context_completion_denied(facts)

    def test_different_readable_keys_and_independent_structures_are_equivalent(self):
        statuses = {
            "unit": CheckStatus.PASSED, "replay": CheckStatus.PASSED,
            "optional": CheckStatus.FAILED,
        }
        nested, _ = _projection_facts(
            "results.replay", CheckStatus.PASSED, (CheckStatus.PASSED,) * 3,
        )
        # The whole table also has distinct but equivalent representations.
        nested_views = nested["results"]
        for field, pair, index_views in (
            ("approved", True, (True, True, True)),
            ("required_checks", ["unit", "replay"],
             (("unit", "replay"), ["unit", "replay"], UserList(["unit", "replay"]))),
            ("results", UserDict(statuses), (
                MappingProxyType(statuses),
                UserDict(dict(reversed(tuple(statuses.items())))),
                nested_views,
            )),
        ):
            with self.subTest(field=field):
                facts, projection = _projection_facts(field, pair, index_views)
                raw_keys = tuple(projection.projections)
                self.assertEqual(len({id(key) for key in raw_keys}), 3)
                self.assertIsNone(validate_transition(S.VERIFYING, S.COMPLETED, facts))
                self.assertEqual(projection.reads, [1, 1, 1])
                self.assertIsNone(validate_context(S.COMPLETED, facts))
                self.assertTrue(completion_allowed(facts))
        self.assertEqual(statuses["optional"], CheckStatus.FAILED)

    def test_pair_key_unavailable_by_its_original_identity_is_not_a_valid_copy(self):
        full = _facts(S.COMPLETED)
        keys = [
            (_TextKey(key, score, "equivalent text only"), value)
            for score, (key, value) in enumerate(full.items())
        ]
        facts = _ItemView(full, keys)
        self.assert_denied(S.VERIFYING, S.COMPLETED, facts)
        self.assert_context_completion_denied(facts)

    def test_pair_value_is_detached_before_items_can_advance(self):
        class MutatesPreviousPair(UserDict):
            def items(self):
                for key, value in self.data.items():
                    if key == "required_checks":
                        transient = ["replay", "unit"]
                        yield key, transient
                        transient[:] = ["unit", "replay"]
                    else:
                        yield key, value

        facts = MutatesPreviousPair(_facts(S.COMPLETED))
        self.assert_denied(S.VERIFYING, S.COMPLETED, facts)
        self.assertEqual(facts["required_checks"], ["unit", "replay"])

    def test_recovery_proofs_cannot_be_substituted_on_any_original_key(self):
        facts = _facts(
            S.PREPARING, reconciled=True, recovery_origin=S.VERIFYING,
            resume_existing_attempt=False, retry_authorized=True, next_stage_ready=True,
        )
        self.assertIsNone(validate_transition(S.RECOVERING, S.PREPARING, facts))
        for name, alternative in (
            ("reconciled", False), ("recovery_origin", S.PLANNING),
            ("resume_existing_attempt", True), ("retry_authorized", False),
            ("next_stage_ready", False),
        ):
            for pos in range(3):
                with self.subTest(field=name, projection=pos):
                    paired = facts[name]
                    values = [paired, paired, paired]
                    values[pos] = alternative
                    split = _ProjectionMapping(facts, name, paired, tuple(values))
                    with self.assertRaisesRegex(ContractError, "inconsistent boolean or state proof"):
                        validate_transition(S.RECOVERING, S.PREPARING, split)
                    self.assertEqual(split.reads[pos], 1)

    def test_resume_existing_is_exclusive_to_same_preparing_during_recovery(self):
        for target, origin in (*_VALID_ORIGINS.items(), (S.VERIFYING, S.VERIFYING)):
            with self.subTest(target=target, origin=origin):
                facts = _facts(
                    target, reconciled=True, recovery_origin=origin, retry_authorized=True,
                )
                self.assertIsNone(validate_transition(S.RECOVERING, target, facts))
                self.assertIsNone(validate_transition(
                    S.RECOVERING, target, dict(facts, resume_existing_attempt=False),
                ))
                self.assert_denied(
                    S.RECOVERING, target, dict(facts, resume_existing_attempt=True),
                )
        prep = _facts(S.PREPARING, reconciled=True, recovery_origin=S.PREPARING)
        self.assert_denied(S.RECOVERING, S.PREPARING, prep)
        self.assert_denied(S.RECOVERING, S.PREPARING, dict(prep, resume_existing_attempt=False))
        self.assertIsNone(validate_transition(
            S.RECOVERING, S.PREPARING, dict(prep, resume_existing_attempt=True),
        ))
        for target in (S.FAILED, S.CANCELLED):
            self.assertIsNone(validate_transition(
                S.RECOVERING, target, _facts(target, approved=False, reviewed=False),
            ))

    def test_required_check_list_may_be_absent_but_not_empty_before_completion(self):
        for current, target, sufficient in (
            (S.PLANNING, S.PREPARING, {"approval_required": False}),
            (S.PREPARING, S.RUNNING, {"approval_required": False}),
            (S.RUNNING, S.VERIFYING, {"writers_stopped": True, "frozen": True}),
        ):
            # Neither a list nor results are required at these boundaries.
            for permitted in (sufficient, dict(sufficient, required_checks=["unit", "replay"])):
                with self.subTest(target=target, list_present="required_checks" in permitted):
                    facts = MappingProxyType(permitted)
                    self.assertNotIn("results", facts)
                    self.assertIsNone(validate_context(target, facts))
                    self.assertIsNone(validate_transition(current, target, facts))
            for empty in ([], ()):
                with self.subTest(target=target, representation=type(empty)):
                    facts = MappingProxyType(dict(sufficient, required_checks=empty))
                    with self.assertRaises(ContractError):
                        validate_context(target, facts)
                    self.assert_denied(current, target, facts)

    def test_both_entry_points_require_a_nonempty_passed_suite_at_completion(self):
        target = S.COMPLETED
        full = _facts(target)
        self.assertIsNone(validate_context(target, MappingProxyType(full)))
        self.assertTrue(completion_allowed(MappingProxyType(full)))
        self.assertIsNone(validate_transition(S.VERIFYING, target, MappingProxyType(full)))

        missing_list = {key: value for key, value in full.items() if key != "required_checks"}
        missing_results = {key: value for key, value in full.items() if key != "results"}
        empty_list = dict(full, required_checks=[])
        missing_check = dict(full, results={"unit": CheckStatus.PASSED})
        cases = [
            ("list omitted", missing_list),
            ("results omitted", missing_results),
            ("list empty", empty_list),
            ("required ID absent", missing_check),
        ]
        for status in CheckStatus:
            if status is not CheckStatus.PASSED:
                cases.append((
                    status.name,
                    dict(full, results={"unit": CheckStatus.PASSED, "replay": status}),
                ))
        for name, case in cases:
            with self.subTest(case=name):
                facts = MappingProxyType(case)
                self.assert_context_completion_denied(facts)
                self.assert_denied(S.VERIFYING, target, facts)

    def test_stopping_or_cancelling_never_needs_completion_evidence(self):
        terminal = {S.CANCELLED, S.COMPLETED, S.FAILED}
        for source, target in product(set(S) - terminal, (S.FAILED, S.CANCELLED)):
            with self.subTest(source=source, target=target):
                facts = MappingProxyType({})
                self.assertFalse(completion_allowed(facts))
                self.assertIsNone(validate_context(target, facts))
                self.assertIsNone(validate_transition(source, target, facts))

    def test_published_dict_cannot_grant_a_shortcut(self):
        with patch.dict(ALLOWED, {S.RUNNING: frozenset({S.COMPLETED})}):
            self.assert_denied(S.RUNNING, S.COMPLETED, _facts(S.COMPLETED))


if __name__ == "__main__":
    unittest.main()
