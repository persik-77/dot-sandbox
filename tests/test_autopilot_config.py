"""Independent checks for strict settings and direct-only profile ceilings."""

import unittest
from collections import UserDict
from collections.abc import Mapping
from types import MappingProxyType

from autopilot.contracts import ContractError, PolicyError, canonical_json
from autopilot.direct_config import effective_limits, validate_config


# Byte counts are literal here so a mistake in the implementation's conversion
# (e.g. MB instead of MiB) cannot propagate into the expected results.
EXPECTED = {
    "Conservative": {
        "time_s": 900, "stages": 3, "attempts_per_stage": 1, "tool_calls": 50,
        "transfer_bytes": 8388608, "workspace_bytes": 134217728, "parallelism": 1,
    },
    "Standard": {
        "time_s": 2700, "stages": 8, "attempts_per_stage": 2, "tool_calls": 150,
        "transfer_bytes": 33554432, "workspace_bytes": 268435456, "parallelism": 1,
    },
    "Extended": {
        "time_s": 7200, "stages": 16, "attempts_per_stage": 3, "tool_calls": 300,
        "transfer_bytes": 67108864, "workspace_bytes": 536870912, "parallelism": 1,
    },
}


class ConfigTests(unittest.TestCase):
    def test_defaults_and_stable_serialization(self):
        config = validate_config({})
        self.assertEqual(config, {
            "mode": "Standard", "profile": "Standard", "route": "direct", "limits": {},
        })
        self.assertEqual(canonical_json(config),
                         '{"limits":{},"mode":"Standard","profile":"Standard","route":"direct"}')
        self.assertEqual(validate_config(config), config)
        self.assertEqual(effective_limits(config["profile"], config["limits"]),
                         EXPECTED["Standard"])

    def test_all_modes_are_independent_of_profiles(self):
        for mode in ("Quick", "Standard", "Deep", "Research", "Continuous", "Custom"):
            for profile in EXPECTED:
                with self.subTest(mode=mode, profile=profile):
                    config = validate_config({"mode": mode, "profile": profile})
                    self.assertEqual(config, {
                        "mode": mode, "profile": profile, "route": "direct", "limits": {},
                    })
                    with self.assertRaises(PolicyError):
                        validate_config({"mode": mode, "profile": profile, "route": "auto"})

    def test_read_only_and_non_dict_mappings_are_detached(self):
        limits = UserDict({"stages": 2, "transfer_bytes": 45})
        raw = MappingProxyType({"profile": "Conservative", "limits": limits})
        config = validate_config(raw)
        self.assertIs(type(config), dict)
        self.assertIs(type(config["limits"]), dict)
        self.assertEqual(config["limits"], {"stages": 2, "transfer_bytes": 45})
        config["limits"]["stages"] = 1
        self.assertEqual(limits["stages"], 2)
        limits["transfer_bytes"] = 123
        self.assertEqual(config["limits"]["transfer_bytes"], 45)
        self.assertEqual(set(raw), {"profile", "limits"})

    def test_mappings_required_even_for_empty_values(self):
        for value in (None, 0, False, "", [], [("stages", 1)], ()):
            with self.subTest(value=value):
                with self.assertRaises(ContractError):
                    validate_config(value)
                with self.assertRaises(ContractError):
                    validate_config({"limits": value})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", value)

    def test_unknown_and_non_string_keys_are_not_ignored(self):
        for key in ("extra", "mode ", "StageS", "", 0, True, None, ("stages",)):
            with self.subTest(key=key):
                with self.assertRaises(ContractError):
                    validate_config({key: 1})
                with self.assertRaises(ContractError):
                    validate_config({"limits": {"stages": 1, key: 1}})
                with self.assertRaises(ContractError):
                    effective_limits("Extended", {key: 1})

    def test_no_trimming_coercion_or_case_folding(self):
        for key in ("profile", "mode", "route"):
            for value in (None, False, 1, {}, [], b"direct", "", "standard", "Standard "):
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ContractError):
                        validate_config({key: value})
                    if key == "profile":
                        with self.assertRaises(ContractError):
                            effective_limits(value, {})

    def test_non_direct_routes_and_untrusted_values(self):
        for route in ("Direct", "direct ", "direct\n", "delegated", "work", "codex"):
            with self.subTest(route=route), self.assertRaises(PolicyError):
                validate_config({"route": route})
        marker = "unexpected-private-value"
        for raw in ({marker: 1}, {"route": marker}, {"limits": {"time_s": marker}}):
            with self.assertRaises(ContractError) as error:
                validate_config(raw)
            self.assertNotIn(marker, str(error.exception))


class LimitTests(unittest.TestCase):
    def test_each_profile_in_exact_units(self):
        for profile, expected in EXPECTED.items():
            with self.subTest(profile=profile):
                actual = effective_limits(profile, {})
                self.assertEqual(actual, expected)
                self.assertTrue(all(type(v) is int and v > 0 for v in actual.values()))
                self.assertEqual(effective_limits(profile, expected), expected)

    def test_each_override_changes_only_one_metric(self):
        for profile, caps in EXPECTED.items():
            for metric, maximum in caps.items():
                with self.subTest(profile=profile, metric=metric):
                    narrowed = {metric: max(1, maximum - 1)}
                    config = validate_config({"profile": profile, "limits": narrowed})
                    self.assertEqual(config["limits"], narrowed)
                    self.assertEqual(effective_limits(profile, config["limits"]), caps | narrowed)
            minimum = dict.fromkeys(caps, 1)
            self.assertEqual(effective_limits(profile, minimum), minimum)

    def test_profile_increases_rejected_by_both_entry_points(self):
        for profile, caps in EXPECTED.items():
            for metric, maximum in caps.items():
                with self.subTest(profile=profile, metric=metric):
                    limits = {"time_s": 1, metric: maximum + 1}
                    with self.assertRaises(PolicyError):
                        effective_limits(profile, limits)
                    with self.assertRaises(PolicyError):
                        validate_config({"profile": profile, "limits": limits})

    def test_reject_invalid_quantities_instead_of_coercing_or_clamping(self):
        for value in (True, False, 0, -1, 1.0, float("nan"), float("inf"), "1", None, [], {}):
            with self.subTest(value=value):
                limits = {"stages": value}
                with self.assertRaises(ContractError):
                    effective_limits("Standard", limits)
                with self.assertRaises(ContractError):
                    validate_config({"limits": limits})

    def test_no_shared_defaults_or_returned_caps(self):
        validate_config({})["limits"]["tool_calls"] = 1
        self.assertEqual(validate_config({})["limits"], {})
        raw = {"time_s": 2}
        effective_limits("Standard", raw).clear()
        self.assertEqual(raw, {"time_s": 2})
        self.assertEqual(effective_limits("Standard", {}), EXPECTED["Standard"])


class SplitMapping(Mapping):
    """Fixture with independent iteration, keys, length, items and lookup."""

    def __init__(self, actual, pairs, *, keys=None, key_view=None, size=None):
        self._actual = actual
        self._pairs = pairs
        self._keys = actual if keys is None else keys
        self._key_view = key_view
        self._size = len(actual) if size is None else size

    def __getitem__(self, key):
        return self._actual[key]

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return self._size

    def keys(self):
        return super().keys() if self._key_view is None else iter(self._key_view)

    def items(self):
        return iter(self._pairs)


class MappingConsistencyTests(unittest.TestCase):
    def test_reject_non_direct_route_omitted_from_items(self):
        raw = SplitMapping({"mode": "Quick", "route": "work"}, [("mode", "Quick")])
        self.assertEqual(raw["route"], "work")
        self.assertIn("route", tuple(raw))
        with self.assertRaises(ContractError):
            validate_config(raw)

    def test_reject_hidden_or_invented_limit(self):
        actual = {"time_s": 1, "stages": 2}
        variants = (
            [("stages", 2)],
            [("time_s", 1), ("stages", 2), ("tool_calls", 20)],
        )
        for pairs in variants:
            with self.subTest(pairs=pairs):
                overrides = SplitMapping(actual, pairs)
                with self.assertRaises(ContractError):
                    validate_config({"limits": overrides})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", overrides)
        self.assertEqual(actual, {"time_s": 1, "stages": 2})

    def test_reject_duplicate_profile_and_limits_pairs_in_either_order(self):
        for key, first, second in (
            ("profile", "Conservative", "Extended"),
            ("limits", {"time_s": 1}, {}),
        ):
            for a, b in ((first, second), (second, first)):
                with self.subTest(key=key, first=a, second=b):
                    raw = SplitMapping({key: a}, [(key, a), (key, b)])
                    with self.assertRaises(ContractError):
                        validate_config(raw)

    def test_reject_duplicate_iteration_keys_even_if_items_unique(self):
        for key, value in (("profile", "Standard"), ("limits", {})):
            with self.subTest(key=key):
                raw = SplitMapping({key: value}, [(key, value)], keys=[key, key])
                with self.assertRaises(ContractError):
                    validate_config(raw)

    def test_reject_inconsistent_values_even_with_same_keys(self):
        for raw in (
            SplitMapping({"route": "work"}, [("route", "direct")]),
            SplitMapping({"profile": "Conservative"}, [("profile", "Extended")]),
            SplitMapping({"limits": {"time_s": 1}}, [("limits", {"time_s": 5})]),
        ):
            with self.subTest(keys=tuple(raw)), self.assertRaises(ContractError):
                validate_config(raw)

        for stored, shown in ((1, 2), (True, 1), (1, True)):
            with self.subTest(stored=stored, shown=shown):
                overrides = SplitMapping({"time_s": stored}, [("time_s", shown)])
                with self.assertRaises(ContractError):
                    validate_config({"limits": overrides})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", overrides)

    def test_consistent_distinct_mapping_views_and_order_are_accepted(self):
        lookups = {"time_s": 600, "stages": 2}
        pairs = [("stages", 2), ("time_s", 600)]
        nested = SplitMapping(lookups, pairs)
        raw = SplitMapping(
            {"profile": "Conservative", "limits": nested},
            [("limits", dict(pairs)), ("profile", "Conservative")],
        )
        cfg = validate_config(raw)
        self.assertEqual(cfg, {
            "mode": "Standard", "profile": "Conservative", "route": "direct",
            "limits": {"time_s": 600, "stages": 2},
        })
        self.assertEqual(effective_limits(cfg["profile"], cfg["limits"]),
                         EXPECTED["Conservative"] | lookups)
        self.assertEqual(effective_limits(cfg["profile"], nested),
                         EXPECTED["Conservative"] | lookups)


class ExtendedMappingConsistencyTests(unittest.TestCase):
    def test_reject_hidden_route_or_profile_revealed_by_keys_or_length(self):
        for key, value in (("route", "work"), ("profile", "Conservative")):
            actual = {"mode": "Quick", key: value}
            for announced, size in ((("mode", key), 1), (("mode",), 2)):
                with self.subTest(key=key, announced=announced, size=size):
                    raw = SplitMapping(actual, [("mode", "Quick")], keys=("mode",),
                                       key_view=announced, size=size)
                    self.assertEqual(raw[key], value)
                    with self.assertRaises(ContractError):
                        validate_config(raw)

    def test_reject_hidden_tightening_revealed_by_keys_or_length_in_both_apis(self):
        actual = {"time_s": 1, "stages": 2}
        for announced, size in ((("stages", "time_s"), 1), (("stages",), 2)):
            with self.subTest(announced=announced, size=size):
                limits = SplitMapping(actual, [("stages", 2)], keys=("stages",),
                                      key_view=announced, size=size)
                self.assertEqual(limits["time_s"], 1)
                with self.assertRaises(ContractError):
                    validate_config({"limits": limits})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", limits)
        self.assertEqual(actual, {"time_s": 1, "stages": 2})

    def test_reject_wrong_keys_even_with_correct_size(self):
        profile = {"profile": "Conservative"}
        limits = {"stages": 2}
        for announced in ((), ("mode",), ("profile", "profile"), ("profile", "mode")):
            with self.subTest(announced=announced):
                raw = SplitMapping(profile, tuple(profile.items()), key_view=announced, size=1)
                with self.assertRaises(ContractError):
                    validate_config(raw)
        for announced in ((), ("time_s",), ("stages", "stages")):
            with self.subTest(announced=announced):
                raw = SplitMapping(limits, tuple(limits.items()), key_view=announced, size=1)
                with self.assertRaises(ContractError):
                    validate_config({"limits": raw})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", raw)

    def test_reject_wrong_length_even_when_the_key_views_agree(self):
        for size in (0, 2, -1, "not a size"):
            with self.subTest(size=size):
                raw = SplitMapping({"route": "direct"}, [("route", "direct")], size=size)
                limits = SplitMapping({"stages": 2}, [("stages", 2)], size=size)
                with self.assertRaises(ContractError):
                    validate_config(raw)
                with self.assertRaises(ContractError):
                    validate_config({"limits": limits})
                with self.assertRaises(ContractError):
                    effective_limits("Standard", limits)

    def test_reject_conflicting_structure_in_either_copy_of_limits(self):
        valid = {"stages": 2}
        for announced, size in ((("stages", "time_s"), 1), (("stages",), 2)):
            bad = SplitMapping({"stages": 2, "time_s": 1}, [("stages", 2)], keys=("stages",),
                               key_view=announced, size=size)
            for actual, paired in ((valid, bad), (bad, valid)):
                with self.subTest(announced=announced, size=size, bad_is_actual=actual is bad):
                    raw = SplitMapping({"limits": actual}, [("limits", paired)])
                    with self.assertRaises(ContractError):
                        validate_config(raw)

    def test_lookup_and_view_errors_fail_closed_without_echo(self):
        marker = "private lookup error"

        class UnreadableLookup(SplitMapping):
            def __getitem__(self, key):
                raise RuntimeError(marker)

        class UnreadableKeyView(SplitMapping):
            def keys(self):
                raise RuntimeError(marker)

        def variants(key, value):
            yield SplitMapping({}, [(key, value)], keys=(key,), key_view=(key,), size=1)
            yield UnreadableLookup({key: value}, [(key, value)])
            yield UnreadableKeyView({key: value}, [(key, value)])

        for raw in variants("route", "direct"):
            with self.assertRaises(ContractError) as err:
                validate_config(raw)
            self.assertNotIn(marker, str(err.exception))
        for raw in variants("stages", 2):
            with self.assertRaises(ContractError) as err:
                validate_config({"limits": raw})
            self.assertNotIn(marker, str(err.exception))
            with self.assertRaises(ContractError) as err:
                effective_limits("Standard", raw)
            self.assertNotIn(marker, str(err.exception))

    def test_accept_matching_independent_key_views_in_different_orders(self):
        values = {"time_s": 600, "stages": 2}
        limits = SplitMapping(values, [("stages", 2), ("time_s", 600)],
                              keys=("time_s", "stages"), key_view=("stages", "time_s"))
        raw = SplitMapping(
            {"profile": "Conservative", "mode": "Research", "limits": limits},
            [("mode", "Research"), ("limits", dict(values)), ("profile", "Conservative")],
            key_view=("limits", "profile", "mode"),
        )
        config = validate_config(raw)
        self.assertEqual(config, {
            "mode": "Research", "profile": "Conservative", "route": "direct", "limits": values,
        })
        expected = EXPECTED["Conservative"] | values
        self.assertEqual(effective_limits("Conservative", limits), expected)
        self.assertEqual(effective_limits(config["profile"], config["limits"]), expected)
        self.assertEqual(set(expected), set(EXPECTED["Conservative"]))


class IdentityViews(Mapping):
    """Equal builtin strings in enumeration, keys() and items(), distinct by identity."""

    def __init__(self, values, *, lookups=None, unreadable=(), shared=False):
        self._values = values
        self.lookups = {} if lookups is None else lookups
        self.unreadable = unreadable
        self.reads = []
        self.originals = {}
        for name in values:
            if shared:
                token = name.encode("utf-8").decode("utf-8")
                self.originals[name] = (token, token, token)
            else:
                self.originals[name] = tuple(
                    name.encode("utf-8").decode("utf-8") for _ in range(3)
                )

    def __len__(self):
        return len(self._values)

    def __iter__(self):
        return (originals[0] for originals in self.originals.values())

    def keys(self):
        return (originals[1] for originals in reversed(tuple(self.originals.values())))

    def items(self):
        return ((originals[2], self._values[name])
                for name, originals in reversed(tuple(self.originals.items())))

    def __getitem__(self, key):
        for name, originals in self.originals.items():
            for projection, original in enumerate(originals):
                if key is original:
                    entry = (name, projection)
                    self.reads.append(entry)
                    if entry in self.unreadable:
                        raise OSError("private identity lookup failure")
                    return self.lookups.get(entry, self._values[name])
        raise KeyError("key not obtained from an original view")


class IdentityLookupTests(unittest.TestCase):
    def assert_distinct_originals(self, mapping, name):
        originals = mapping.originals[name]
        self.assertEqual(originals, (name, name, name))
        self.assertTrue(all(type(key) is str for key in originals))
        self.assertEqual(len({id(key) for key in originals}), 3)

    def test_reject_route_when_any_original_lookup_disagrees(self):
        for projection in range(3):
            with self.subTest(projection=projection):
                raw = IdentityViews({"route": "direct"},
                                    lookups={("route", projection): "work"})
                self.assert_distinct_originals(raw, "route")
                with self.assertRaises(ContractError):
                    validate_config(raw)

    def test_reject_route_when_any_original_lookup_is_unreadable(self):
        for projection in range(3):
            with self.subTest(projection=projection):
                raw = IdentityViews({"route": "direct"}, unreadable=(("route", projection),))
                self.assert_distinct_originals(raw, "route")
                with self.assertRaises(ContractError) as caught:
                    validate_config(raw)
                self.assertNotIn("private identity lookup failure", str(caught.exception))

    def test_reject_numeric_conflict_at_any_original_key_in_both_apis(self):
        for projection in range(3):
            for paired, indexed in ((2, 1), (1, 2), (1, True)):
                with self.subTest(projection=projection, paired=paired, indexed=indexed):
                    limits = IdentityViews({"time_s": paired},
                                           lookups={("time_s", projection): indexed})
                    self.assert_distinct_originals(limits, "time_s")
                    with self.assertRaises(ContractError):
                        effective_limits("Standard", limits)
                    with self.assertRaises(ContractError):
                        validate_config({"limits": limits})

    def test_reject_unreadable_numeric_original_key_in_both_apis(self):
        for projection in range(3):
            with self.subTest(projection=projection):
                limits = IdentityViews({"time_s": 1}, unreadable=(("time_s", projection),))
                self.assert_distinct_originals(limits, "time_s")
                with self.assertRaises(ContractError):
                    effective_limits("Standard", limits)
                with self.assertRaises(ContractError):
                    validate_config({"limits": limits})

    def test_reject_missing_or_conflicting_limits_at_any_outer_original_key(self):
        for projection in range(3):
            for kwargs in (
                {"lookups": {("limits", projection): {"time_s": 1}}},
                {"unreadable": (("limits", projection),)},
            ):
                with self.subTest(projection=projection, lookup=bool(kwargs.get("lookups"))):
                    raw = IdentityViews({"limits": {"time_s": 2}}, **kwargs)
                    self.assert_distinct_originals(raw, "limits")
                    with self.assertRaises(ContractError):
                        validate_config(raw)

    def test_reject_disagreement_or_read_error_inside_either_copy_of_limits(self):
        for projection in range(3):
            for kwargs in (
                {"lookups": {("time_s", projection): 2}},
                {"unreadable": (("time_s", projection),)},
            ):
                with self.subTest(projection=projection, lookup=bool(kwargs.get("lookups"))):
                    bad = IdentityViews({"time_s": 1}, **kwargs)
                    self.assert_distinct_originals(bad, "time_s")
                    bad_pair = IdentityViews(
                        {"limits": bad},
                        lookups={("limits", p): {"time_s": 1} for p in range(3)},
                    )
                    bad_index = IdentityViews({"limits": {"time_s": 1}},
                                              lookups={("limits", projection): bad})
                    for raw in (bad_pair, bad_index):
                        with self.assertRaises(ContractError):
                            validate_config(raw)

    def test_freeze_limits_pair_before_direct_lookup(self):
        initial = {"time_s": 1}

        class ChangesLimitsOnLookup(IdentityViews):
            def __getitem__(self, key):
                initial["time_s"] = 2
                return super().__getitem__(key)

        raw = ChangesLimitsOnLookup({"limits": initial})
        with self.assertRaises(ContractError):
            validate_config(raw)
        self.assertEqual(initial["time_s"], 2)

    def test_accept_equal_distinct_originals_and_detached_limit_copies(self):
        original = {"time_s": 600, "stages": 2}
        nested = IdentityViews(original)
        copies = [MappingProxyType(dict(reversed(tuple(original.items())))),
                  UserDict(original), dict(original)]
        raw = IdentityViews(
            {"profile": "Conservative", "limits": nested, "route": "direct"},
            lookups={("limits", p): copy for p, copy in enumerate(copies)},
        )
        for field in ("profile", "limits", "route"):
            self.assert_distinct_originals(raw, field)
        for field in original:
            self.assert_distinct_originals(nested, field)
        config = validate_config(raw)
        self.assertEqual(config, {
            "mode": "Standard", "profile": "Conservative", "route": "direct",
            "limits": original,
        })
        self.assertCountEqual(raw.reads, [(name, p) for name in raw.originals for p in range(3)])
        self.assertCountEqual(nested.reads, [(name, p) for name in original for p in range(3)])
        self.assertEqual(effective_limits("Conservative", nested),
                         EXPECTED["Conservative"] | original)
        config["limits"]["stages"] = 1
        self.assertEqual(original, {"time_s": 600, "stages": 2})
        for copy in copies:
            self.assertEqual(copy, original)

    def test_shared_original_key_is_directly_read_only_once(self):
        raw = IdentityViews({"route": "direct"}, shared=True)
        self.assertEqual(validate_config(raw)["route"], "direct")
        self.assertEqual(raw.reads, [("route", 0)])
        overrides = IdentityViews({"time_s": 1}, shared=True)
        self.assertEqual(effective_limits("Standard", overrides)["time_s"], 1)
        self.assertEqual(overrides.reads, [("time_s", 0)])

if __name__ == "__main__":
    unittest.main()
