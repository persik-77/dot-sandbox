"""State invariant tests against the shared A009 vocabulary."""

import unittest
from collections import UserDict, defaultdict
from collections.abc import Mapping
from copy import deepcopy
from types import MappingProxyType

from autopilot.contracts import CheckStatus, ContractError, State
from autopilot.state_guards import completion_allowed, validate_context


class _DefaultTrue(UserDict):
    def get(self, key, default=None):
        return self.data.get(key, True)

    def __contains__(self, key):
        return True


class _CustomItems(UserDict):
    def __init__(self, data, entries):
        super().__init__(data)
        self._entries = tuple(entries)

    def items(self):
        return iter(self._entries)


class _CustomViews(_CustomItems):
    def __init__(self, data, entries, *, named_keys=None, reported_size=None):
        super().__init__(data, entries)
        self._named_keys = named_keys
        self._reported_size = reported_size

    def keys(self):
        if self._named_keys is None:
            return super().keys()
        return iter(self._named_keys)

    def __len__(self):
        if self._reported_size is None:
            return super().__len__()
        return self._reported_size


class _Unreadable(_CustomItems):
    def __init__(self, data, key, exception):
        super().__init__(data, data.items())
        self._unreadable_key = key
        self._exception = exception

    def __getitem__(self, key):
        if key == self._unreadable_key:
            raise self._exception("cannot read enumerated key")
        return super().__getitem__(key)


class _NoEqualityList(list):
    def __eq__(self, other):
        raise AssertionError("compare the normalized sequence, not this container")


class _NoEqualityMapping(UserDict):
    def __eq__(self, other):
        raise AssertionError("compare the normalized table, not this container")


class _ReorderedSequence(list):
    def __iter__(self):
        return reversed(self)


class _DistinctHash(str):
    def __new__(cls, value, hash_value):
        instance = super().__new__(cls, value)
        instance._hash_value = hash_value
        return instance

    def __hash__(self):
        return self._hash_value


class _PresentedAs(str):
    def __new__(cls, value, alias):
        instance = super().__new__(cls, value)
        instance._alias = alias
        return instance

    def __hash__(self):
        return hash(self._alias)

    def __eq__(self, other):
        return isinstance(other, str) and self._alias == str.__str__(other)

    def __str__(self):
        return self._alias

    def isspace(self):
        return self._alias.isspace()


_PROJECTION_NAMES = ("iteration", "keys()", "items()")
_UNREADABLE = object()


class _OriginalKey(str):
    """Distinguish source keys by identity without overriding string semantics."""


class _IdentityViews(Mapping):
    """Each representation announces a distinct handle for one text key."""

    def __init__(self, base, key, paired_value, indexed_values):
        self._base = dict(base)
        self._key = key
        self.originals = tuple(_OriginalKey(key) for _ in _PROJECTION_NAMES)
        self._paired_value = paired_value
        self._indexed_values = tuple(indexed_values)
        self.read_count = [0, 0, 0]

    def __len__(self):
        return len(self._base)

    def __iter__(self):
        return (self.originals[0] if key == self._key else key for key in self._base)

    def keys(self):
        return (self.originals[1] if key == self._key else key for key in reversed(self._base))

    def items(self):
        for key, value in reversed(tuple(self._base.items())):
            if key == self._key:
                yield self.originals[2], self._paired_value
            else:
                yield key, value

    def __getitem__(self, key):
        for index, original in enumerate(self.originals):
            if key is original:
                self.read_count[index] += 1
                value = self._indexed_values[index]
                if value is _UNREADABLE:
                    raise OSError("the announced origin cannot be read")
                return value
        if key == self._key:
            raise KeyError(key)
        return self._base[key]


def _projection_facts(field, paired_value, indexed_values):
    facts = ready()
    facts["results"]["advisory"] = CheckStatus.FAILED
    if field == "nested_status":
        views = _IdentityViews(facts["results"], "unit", paired_value, indexed_values)
        facts["results"] = views
        return facts, views
    views = _IdentityViews(facts, field, paired_value, indexed_values)
    return views, views


def _item_override(indexed, key, paired_value):
    return _CustomItems(indexed, (
        (name, paired_value if name == key else value) for name, value in indexed.items()
    ))


def ready():
    return {
        "cancelled": False,
        "approval_required": True,
        "approved": True,
        "review_required": True,
        "reviewed": True,
        "writers_stopped": True,
        "frozen": True,
        "binding_current": True,
        "source_unchanged": True,
        "scope_valid": True,
        "protected_unchanged": True,
        "suite_valid": True,
        "replay_passed": True,
        "artifacts_valid": True,
        "all_stages_done": True,
        "required_checks": ["regression", "unit"],
        "results": {"unit": CheckStatus.PASSED, "regression": CheckStatus.PASSED},
    }


class TargetGuards(unittest.TestCase):
    def test_validate_types_without_coercion(self):
        for target in (None, State.COMPLETED.value, "unknown", []):
            with self.subTest(target=target), self.assertRaises(ContractError):
                validate_context(target, ready())
        for facts in (None, (), 0, "facts", {1: True}):
            with self.subTest(facts=facts), self.assertRaises(ContractError):
                validate_context(State.CREATED, facts)
            self.assertIs(completion_allowed(facts), False)

    def test_no_completion_proofs_needed_for_abort_or_initialization(self):
        for target in (State.CREATED, State.ANALYZING, State.FAILED, State.CANCELLED):
            with self.subTest(target=target):
                self.assertIsNone(validate_context(target, {}))

    def test_preparing_and_running_require_satisfied_approval(self):
        for target in (State.PREPARING, State.RUNNING):
            self.assertIsNone(validate_context(target, {"approval_required": False}))
            self.assertIsNone(validate_context(target, {
                "approval_required": True, "approved": True,
                "reconciled": True, "next_stage_ready": True,
            }))
            for facts in (
                {}, {"approved": True}, {"approval_required": 0},
                {"approval_required": True}, {"approval_required": True, "approved": False},
                {"approval_required": True, "approved": 1},
                {"approval_required": False, "approved": "yes"},
            ):
                with self.subTest(target=target, facts=facts), self.assertRaises(ContractError):
                    validate_context(target, facts)

    def test_verifying_requires_both_independent_proofs(self):
        valid = {"writers_stopped": True, "frozen": True}
        self.assertIsNone(validate_context(State.VERIFYING, valid))
        for name in valid:
            for value in (False, 1, None, "true"):
                with self.subTest(name=name, value=value), self.assertRaises(ContractError):
                    validate_context(State.VERIFYING, {**valid, name: value})
            missing = valid.copy()
            del missing[name]
            with self.assertRaises(ContractError):
                validate_context(State.VERIFYING, missing)

    def test_defaulting_get_does_not_supply_approval_or_verification_facts(self):
        for target, supplied in (
            (State.PREPARING, {"approval_required": True}),
            (State.RUNNING, {"approved": True}),
            (State.VERIFYING, {"frozen": True}),
        ):
            with self.subTest(target=target), self.assertRaises(ContractError):
                validate_context(target, _DefaultTrue(supplied))


    def test_decision_and_verification_conflicts_fail_before_target_checks(self):
        for target, key, supplied in (
            (State.PREPARING, "approved", {"approval_required": True, "approved": True}),
            (State.RUNNING, "approval_required", {"approval_required": False, "approved": False}),
            (State.VERIFYING, "frozen", {"writers_stopped": True, "frozen": True}),
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ContractError, "Conflicting value"):
                validate_context(target, _item_override(supplied, key, not supplied[key]))


    def test_earlier_targets_allow_omitted_but_not_empty_required_checks(self):
        for target, sufficient in (
            (State.PREPARING, {"approval_required": True, "approved": True}),
            (State.RUNNING, {"approval_required": False}),
            (State.VERIFYING, {"writers_stopped": True, "frozen": True}),
        ):
            with self.subTest(target=target, required_checks="omitted"):
                self.assertIsNone(validate_context(target, sufficient))
            with self.subTest(target=target, required_checks="nonempty"):
                self.assertIsNone(validate_context(target, dict(sufficient, required_checks=["unit"])))
            for empty in ([], ()):
                with self.subTest(target=target, empty_type=type(empty)):
                    with self.assertRaisesRegex(ContractError, "nonempty sequence"):
                        validate_context(target, dict(sufficient, required_checks=empty))

    def test_earlier_targets_reject_empty_checks_in_either_value_projection(self):
        for target, sufficient in (
            (State.PREPARING, {"approval_required": False}),
            (State.VERIFYING, {"writers_stopped": True, "frozen": True}),
        ):
            for indexed, paired in (([], ["unit"]), (["unit"], [])):
                with self.subTest(target=target, indexed=indexed):
                    data = dict(sufficient, required_checks=indexed)
                    facts = _item_override(data, "required_checks", paired)
                    with self.assertRaisesRegex(ContractError, "nonempty sequence"):
                        validate_context(target, facts)

    def test_terminal_stop_does_not_require_check_ids_or_results(self):
        for target in (State.CANCELLED, State.FAILED):
            with self.subTest(target=target):
                self.assertIsNone(validate_context(target, {}))
                with self.assertRaisesRegex(ContractError, "nonempty sequence"):
                    validate_context(target, {"required_checks": []})


class Completion(unittest.TestCase):
    def assert_rejected(self, facts):
        self.assertIs(completion_allowed(facts), False)
        with self.assertRaises(ContractError):
            validate_context(State.COMPLETED, facts)

    def test_both_entry_points_accept_without_mutating(self):
        facts = ready()
        original = deepcopy(facts)
        self.assertIs(completion_allowed(facts), True)
        self.assertIsNone(validate_context(State.COMPLETED, facts))
        self.assertEqual(facts, original)

    def test_unneeded_decisions_can_be_absent_and_optional_checks_can_fail(self):
        facts = ready()
        facts.update(approval_required=False, review_required=False)
        del facts["approved"], facts["reviewed"]
        facts["required_checks"] = tuple(facts["required_checks"])
        facts["results"]["advisory"] = CheckStatus.FAILED
        facts["results"] = MappingProxyType(facts["results"])
        self.assertIs(completion_allowed(MappingProxyType(facts)), True)

    def test_missing_any_mandatory_fact_fails_closed(self):
        for key in ready():
            with self.subTest(key=key):
                facts = ready()
                del facts[key]
                self.assert_rejected(facts)

    def test_successful_checks_do_not_override_cancellation_or_stale_proofs(self):
        self.assert_rejected(dict(ready(), cancelled=True))
        for key in (
            "binding_current", "source_unchanged", "scope_valid", "protected_unchanged",
            "suite_valid", "replay_passed", "artifacts_valid", "all_stages_done",
            "writers_stopped", "frozen", "approved", "reviewed",
        ):
            with self.subTest(key=key):
                self.assert_rejected({**ready(), key: False})

    def test_truthy_and_falsey_values_are_not_boolean_proof(self):
        for key, value in ready().items():
            if type(value) is bool:
                for bad in (int(value), str(value), None):
                    with self.subTest(key=key, bad=bad):
                        self.assert_rejected({**ready(), key: bad})

    def test_empty_duplicate_or_malformed_suites(self):
        for checks in (
            [], (), {"unit"}, {"unit": True}, "unit", b"unit", bytearray(b"unit"),
            iter(["unit"]), ["unit", "unit"], [""], ["  "], [1], [True], [[]],
        ):
            with self.subTest(checks=checks):
                self.assert_rejected(dict(ready(), required_checks=checks))

    def test_omissions_are_not_filled_by_defaults_or_other_results(self):
        results = defaultdict(lambda: CheckStatus.PASSED,
                              unit=CheckStatus.PASSED, extra=CheckStatus.PASSED)
        self.assert_rejected(dict(ready(), results=results))
        self.assertNotIn("regression", results)
        self.assert_rejected(dict(ready(), results={}))
        self.assert_rejected(dict(ready(), required_checks=["Unit"]))
        self.assert_rejected(dict(ready(), required_checks=["unit "]))

    def test_ids_are_opaque_and_case_sensitive(self):
        checks = ["unit", "Unit", " unit", "тест"]
        results = dict.fromkeys(checks, CheckStatus.PASSED)
        self.assertIs(completion_allowed(dict(ready(), required_checks=checks, results=results)), True)

    def test_every_nonpassing_status_is_insufficient(self):
        for status in (CheckStatus.UNAVAILABLE, CheckStatus.FAILED,
                       CheckStatus.NOT_RUN, CheckStatus.INCONCLUSIVE):
            with self.subTest(status=status):
                facts = ready()
                facts["results"]["regression"] = status
                self.assert_rejected(facts)

    def test_malformed_results_cannot_establish_success(self):
        for malformed in (None, [], ["unit", "regression"], "PASSED"):
            with self.subTest(malformed=malformed):
                self.assert_rejected(dict(ready(), results=malformed))
        for key, value in (
            ("unit", CheckStatus.PASSED.value), ("unit", True), ("unit", None),
            ("advisory", "unknown"), (0, CheckStatus.PASSED), ("", CheckStatus.PASSED),
        ):
            with self.subTest(key=key, value=value):
                facts = ready()
                facts["results"][key] = value
                self.assert_rejected(facts)

    def test_duplicate_check_results_are_rejected_in_both_orders(self):
        passed, failed = CheckStatus.PASSED, CheckStatus.FAILED
        for first, last in ((passed, failed), (failed, passed), (passed, passed)):
            with self.subTest(first=first, last=last):
                facts = ready()
                results = facts["results"]
                facts["results"] = _CustomItems(results, (
                    ("unit", passed), ("regression", first), ("regression", last),
                ))
                self.assert_rejected(facts)

    def test_default_true_is_not_evidence_of_a_missing_fact(self):
        facts = _DefaultTrue(ready())
        self.assertIs(completion_allowed(facts), True)
        del facts["binding_current"]
        # The supplied views disagree by design; only iteration defines presence.
        self.assertIs(facts.get("binding_current"), True)
        self.assertIn("binding_current", facts)
        self.assertNotIn("binding_current", list(facts))
        self.assert_rejected(facts)

    def test_item_views_cannot_invent_or_omit_keys(self):
        facts = ready()
        missing_binding = dict(facts)
        del missing_binding["binding_current"]
        self.assert_rejected(_CustomItems(missing_binding, facts.items()))
        self.assert_rejected(_CustomItems(facts, missing_binding.items()))
        results = facts["results"]
        self.assert_rejected(dict(facts, results=_CustomItems(
            {"unit": CheckStatus.PASSED}, results.items(),
        )))
        self.assert_rejected(dict(facts, results=_CustomItems(
            results, [("unit", CheckStatus.PASSED)],
        )))

    def test_snapshots_allow_non_dict_mappings_with_consistent_entries(self):
        facts = ready()
        facts["results"] = UserDict(facts["results"])
        self.assertIs(completion_allowed(UserDict(facts)), True)


    def test_required_ids_use_text_for_uniqueness(self):
        first = _DistinctHash("regression", 100)
        second = _DistinctHash("regression", 101)
        self.assertEqual(first, second)
        self.assertNotEqual(hash(first), hash(second))
        for pair in ((first, second), (second, first)):
            with self.subTest(hashes=tuple(map(hash, pair))):
                facts = dict(ready(), required_checks=["unit", *pair])
                self.assertIs(completion_allowed(facts), False)
                with self.assertRaisesRegex(ContractError, "Duplicate mandatory check ID"):
                    validate_context(State.COMPLETED, facts)

    def test_conflicting_statuses_with_same_text_are_rejected_in_both_orders(self):
        first = _DistinctHash("regression", 100)
        second = _DistinctHash("regression", 101)
        passed, failed = CheckStatus.PASSED, CheckStatus.FAILED
        for pair in (((first, passed), (second, failed)),
                     ((second, failed), (first, passed))):
            entries = (("unit", passed), *pair)
            for results, expected in (
                (UserDict(entries), "Duplicate key"),
                (_CustomItems({"unit": passed, "regression": passed}, entries),
                 "Duplicate entry"),
            ):
                with self.subTest(order=tuple(status for _, status in pair), expected=expected):
                    facts = dict(ready(), required_checks=["unit", first], results=results)
                    self.assertIs(completion_allowed(facts), False)
                    with self.assertRaisesRegex(ContractError, expected):
                        validate_context(State.COMPLETED, facts)

    def test_string_subclass_cannot_fabricate_missing_completion_proof(self):
        for key in ("binding_current", "approved", "writers_stopped"):
            with self.subTest(key=key):
                facts = ready()
                del facts[key]
                impostor = _PresentedAs("unrelated", key)
                self.assertEqual(hash(impostor), hash(key))
                self.assertEqual(impostor, key)
                self.assertEqual(str(impostor), key)
                facts[impostor] = True
                self.assertIs(completion_allowed(facts), False)
                with self.assertRaisesRegex(ContractError, key):
                    validate_context(State.COMPLETED, facts)

    def test_facts_reject_same_text_duplicated_under_different_hashes(self):
        facts = ready()
        key = "binding_current"
        alias = _DistinctHash(key, 100 if hash(key) != 100 else 101)
        facts[alias] = False
        self.assertIs(completion_allowed(facts), False)
        with self.assertRaisesRegex(ContractError, "Duplicate key in state facts"):
            validate_context(State.COMPLETED, facts)

    def test_exact_text_ignores_display_overrides_and_preserves_mapping_types(self):
        facts = UserDict(ready())
        del facts["binding_current"]
        facts[_PresentedAs("binding_current", "display-binding")] = True
        facts["required_checks"] = [_PresentedAs("unit", "display-unit"), "regression"]
        facts["results"] = MappingProxyType({
            _PresentedAs("unit", "different-display-unit"): CheckStatus.PASSED,
            "regression": CheckStatus.PASSED,
        })
        self.assertIs(completion_allowed(facts), True)
        self.assertIsNone(validate_context(State.COMPLETED, facts))

    def test_blank_exact_check_id_is_rejected_despite_subclass_display(self):
        key = _PresentedAs("  ", "appears_nonblank")
        facts = dict(ready(), required_checks=[key], results={key: CheckStatus.PASSED})
        self.assertIs(completion_allowed(facts), False)
        with self.assertRaisesRegex(ContractError, "nonblank check ID"):
            validate_context(State.COMPLETED, facts)


    def test_indexed_and_paired_flags_must_agree_in_both_directions(self):
        for key in ("cancelled", "approved", "reviewed", "binding_current"):
            for indexed in (True, False):
                with self.subTest(key=key, indexed=indexed):
                    data = {**ready(), key: indexed}
                    facts = _item_override(data, key, not indexed)
                    self.assertIs(completion_allowed(facts), False)
                    with self.assertRaisesRegex(ContractError, f"Conflicting value for {key}"):
                        validate_context(State.COMPLETED, facts)

    def test_required_check_views_must_match_text_order_and_membership(self):
        base = ["regression", "unit"]
        for different in (["unit", "regression"], ["unit"], ["regression", "advisory"]):
            for indexed, paired in ((base, different), (different, base)):
                with self.subTest(indexed=indexed, paired=paired):
                    facts = _item_override(dict(ready(), required_checks=indexed),
                                           "required_checks", paired)
                    self.assertIs(completion_allowed(facts), False)
                    with self.assertRaisesRegex(ContractError, "Conflicting value for required_checks"):
                        validate_context(State.COMPLETED, facts)
        self.assert_rejected(dict(ready(), required_checks=_ReorderedSequence(base)))

    def test_outer_result_views_compare_every_detached_status(self):
        passed, failed = CheckStatus.PASSED, CheckStatus.FAILED
        base = {"unit": passed, "regression": passed, "advisory": failed}
        for different in ({**base, "regression": failed}, {**base, "advisory": passed},
                          {"unit": passed, "regression": passed}):
            for indexed, paired in ((base, different), (different, base)):
                with self.subTest(indexed=indexed, paired=paired):
                    facts = _item_override(dict(ready(), results=UserDict(indexed)),
                                           "results", MappingProxyType(paired))
                    self.assertIs(completion_allowed(facts), False)
                    with self.assertRaisesRegex(ContractError, "Conflicting value for results"):
                        validate_context(State.COMPLETED, facts)

    def test_nested_result_views_reject_conflicting_enums_in_both_directions(self):
        passed, failed = CheckStatus.PASSED, CheckStatus.FAILED
        for indexed, paired in ((failed, passed), (passed, failed)):
            with self.subTest(indexed=indexed, paired=paired):
                results = _item_override({"unit": passed, "regression": indexed},
                                         "regression", paired)
                facts = dict(ready(), results=results)
                self.assertIs(completion_allowed(facts), False)
                with self.assertRaisesRegex(ContractError, "Conflicting value for regression"):
                    validate_context(State.COMPLETED, facts)

    def test_nested_result_views_require_real_enums_on_both_sides(self):
        passed = CheckStatus.PASSED
        for indexed, paired in ((passed, passed.value), (passed.value, passed)):
            with self.subTest(indexed_type=type(indexed), paired_type=type(paired)):
                results = _item_override({"unit": passed, "regression": indexed},
                                         "regression", paired)
                facts = dict(ready(), results=results)
                self.assertIs(completion_allowed(facts), False)
                with self.assertRaisesRegex(ContractError, "Expected a CheckStatus"):
                    validate_context(State.COMPLETED, facts)

    def test_listed_but_unreadable_values_cannot_establish_completion(self):
        for error in (KeyError, OSError):
            with self.subTest(error=error):
                top = _Unreadable(ready(), "binding_current", error)
                nested = dict(ready(), results=_Unreadable(ready()["results"], "unit", error))
                for facts, source in ((top, "state facts"), (nested, "check results")):
                    self.assertIs(completion_allowed(facts), False)
                    with self.assertRaisesRegex(ContractError, f"Invalid {source} mapping"):
                        validate_context(State.COMPLETED, facts)

    def test_all_mapping_key_views_and_reported_length_must_agree(self):
        for nested in (False, True):
            data = ready()["results"] if nested else ready()
            keys = list(data)
            for view in (
                {"named_keys": keys[1:]},
                {"named_keys": ["extra", *keys]},
                {"named_keys": [*keys, keys[0]]},
                {"reported_size": len(keys) + 1},
                {"reported_size": len(keys) - 1},
            ):
                with self.subTest(nested=nested, view=view):
                    mapping = _CustomViews(data, data.items(), **view)
                    self.assert_rejected(dict(ready(), results=mapping) if nested else mapping)

    def test_independent_typed_snapshots_accept_reordered_mapping_views(self):
        data = ready()
        data["required_checks"] = _NoEqualityList(data["required_checks"])
        data["results"] = _NoEqualityMapping({
            **data["results"], "advisory": CheckStatus.FAILED,
        })
        paired = dict(data, required_checks=tuple(data["required_checks"]),
                      results=MappingProxyType(dict(reversed(tuple(data["results"].items())))))
        facts = _CustomViews(data, reversed(tuple(paired.items())),
                             named_keys=tuple(reversed(tuple(data.keys()))))
        self.assertIs(completion_allowed(facts), True)
        self.assertIsNone(validate_context(State.COMPLETED, facts))


    def test_conflict_at_each_original_key_is_rejected_by_both_public_guards(self):
        cases = (
            ("approved", True, False, "approved"),
            ("required_checks", ["regression", "unit"], ["unit"], "required_checks"),
            ("nested_status", CheckStatus.PASSED, CheckStatus.FAILED, "unit"),
        )
        for field, a, b, text in cases:
            for index, source in enumerate(_PROJECTION_NAMES):
                for pair, different, direction in ((a, b, "a/b"), (b, a, "b/a")):
                    with self.subTest(field=field, source=source, direction=direction):
                        indexed = [pair, pair, pair]
                        indexed[index] = different
                        facts, views = _projection_facts(field, pair, indexed)
                        self.assertIs(completion_allowed(facts), False)
                        reads = views.read_count[index]
                        self.assertGreater(reads, 0)
                        with self.assertRaisesRegex(ContractError, f"Conflicting value for {text}"):
                            validate_context(State.COMPLETED, facts)
                        self.assertGreater(views.read_count[index], reads)

    def test_unreadable_original_at_each_projection_is_rejected_by_both_public_guards(self):
        for field, valid, source_name in (
            ("approved", True, "state facts"),
            ("required_checks", ["regression", "unit"], "state facts"),
            ("nested_status", CheckStatus.PASSED, "check results"),
        ):
            for index, origin in enumerate(_PROJECTION_NAMES):
                with self.subTest(field=field, origin=origin):
                    indexed = [valid, valid, valid]
                    indexed[index] = _UNREADABLE
                    facts, views = _projection_facts(field, valid, indexed)
                    self.assertIs(completion_allowed(facts), False)
                    reads = views.read_count[index]
                    self.assertGreater(reads, 0)
                    with self.assertRaisesRegex(ContractError, f"Invalid {source_name} mapping"):
                        validate_context(State.COMPLETED, facts)
                    self.assertGreater(views.read_count[index], reads)

    def test_agreeing_originals_accept_separate_copies_and_preserve_inputs(self):
        first = ["regression", "unit"]
        second = tuple(first)
        third = _NoEqualityList(first)
        paired = list(first)
        cases = (
            ("approved", True, (True, True, True), "approved"),
            ("required_checks", paired, (first, second, third), "required_checks"),
            ("nested_status", CheckStatus.PASSED, (CheckStatus.PASSED,) * 3, "unit"),
        )
        for field, value, indexed, text in cases:
            with self.subTest(field=field):
                facts, views = _projection_facts(field, value, indexed)
                self.assertEqual(len({id(key) for key in views.originals}), 3)
                self.assertEqual(tuple(str.__str__(key) for key in views.originals), (text,) * 3)
                self.assertIs(completion_allowed(facts), True)
                previous = tuple(views.read_count)
                self.assertTrue(all(count > 0 for count in previous))
                self.assertIsNone(validate_context(State.COMPLETED, facts))
                self.assertTrue(all(a > b for a, b in zip(views.read_count, previous)))
        self.assertEqual(tuple(tuple(item) for item in (first, second, third, paired)),
                         (("regression", "unit"),) * 4)


    def test_completion_requires_ids_and_passing_results(self):
        without_ids = ready()
        del without_ids["required_checks"]
        without_results = ready()
        del without_results["results"]
        failed = ready()
        failed["results"]["regression"] = CheckStatus.FAILED
        failed["results"]["advisory"] = CheckStatus.PASSED

        for name, facts in (
            ("ids absent", without_ids),
            ("ids empty", dict(ready(), required_checks=[])),
            ("results absent", without_results),
            ("required check failed", failed),
        ):
            with self.subTest(name=name):
                self.assert_rejected(facts)

        facts = ready()
        facts["results"]["advisory"] = CheckStatus.FAILED
        self.assertIs(completion_allowed(facts), True)
        self.assertIsNone(validate_context(State.COMPLETED, facts))


if __name__ == "__main__":
    unittest.main()
