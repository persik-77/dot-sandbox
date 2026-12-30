"""Positive and negative controls for the W2 pure access boundary."""

import unittest
from collections import UserDict
from collections.abc import Mapping
from copy import deepcopy
from types import MappingProxyType

from autopilot.contracts import PolicyError
from autopilot.access_rules import authorize


def policy(**overrides):
    rules = {
        "mode": "Standard",
        "readable": ["docs/readme.md"],
        "editable": ["src/main.py"],
        "creatable": ["tests/test_new.py"],
        "protected": [],
        "readonly_verified": False,
    }
    rules.update(overrides)
    return rules


class PolicyViews(Mapping):
    """Fixture for separately supplied key, item and indexed-value views."""

    def __init__(self, values, *, listed=None, keys=None, pairs=None):
        self._values = dict(values)
        self._listed = tuple(values if listed is None else listed)
        self._keys = self._listed if keys is None else tuple(keys)
        self._pairs = tuple(values.items() if pairs is None else pairs)

    def __iter__(self):
        return iter(self._listed)

    def __len__(self):
        return len(self._listed)

    def __getitem__(self, key):
        return self._values[key]

    def keys(self):
        return self._keys

    def items(self):
        return self._pairs


class AccessPolicyTests(unittest.TestCase):
    def test_exact_grants_are_independent_in_every_writable_mode(self):
        for mode in ("Quick", "Standard", "Deep", "Continuous", "Custom"):
            rules = policy(mode=mode)
            for granted, key in (("read", "readable"), ("edit", "editable"),
                                 ("create", "creatable")):
                path = rules[key][0]
                for requested in ("read", "edit", "create"):
                    with self.subTest(mode=mode, path=path, op=requested):
                        if requested == granted:
                            self.assertIsNone(authorize(requested, path, rules))
                        else:
                            with self.assertRaises(PolicyError):
                                authorize(requested, path, rules)

    def test_protection_beats_both_write_grants_not_an_explicit_read(self):
        path = ".ci/check.py"
        for mode in ("Quick", "Standard", "Deep", "Continuous", "Custom"):
            with self.subTest(mode=mode):
                rules = policy(mode=mode, protected=[path], readable=[path],
                               editable=[path], creatable=[path])
                self.assertIsNone(authorize("read", path, rules))
                for op in ("edit", "create"):
                    with self.assertRaises(PolicyError):
                        authorize(op, path, rules)
                with self.assertRaises(PolicyError):
                    authorize("read", path, policy(protected=[path]))

    def test_research_requires_positive_proof_and_never_grants_writes(self):
        path = "docs/readme.md"
        rules = policy(mode="Research", editable=[path], creatable=[path])
        del rules["readonly_verified"]
        with self.assertRaises(PolicyError):
            authorize("read", path, rules)
        for proof in (False, 1, 0, "true", None, [], {}):
            with self.subTest(proof=proof), self.assertRaises(PolicyError):
                authorize("read", path, dict(rules, readonly_verified=proof))
        rules["readonly_verified"] = True
        self.assertIsNone(authorize("read", path, rules))
        for op in ("edit", "create"):
            with self.subTest(op=op), self.assertRaises(PolicyError):
                authorize(op, path, rules)
        with self.assertRaises(PolicyError):
            authorize("read", "other.md", rules)

    def test_spelling_is_exact_without_prefix_glob_or_unicode_expansion(self):
        grants = ("src", "tests/*.py", "café.txt", ".ci/a..b", "папка/a b.txt")
        rules = policy(readable=grants)
        for path in ("src", "café.txt", ".ci/a..b", "папка/a b.txt"):
            with self.subTest(path=path):
                self.assertIsNone(authorize("read", path, rules))
        for path in ("src/a", "src2", "tests/x.py", "cafe\u0301.txt", "Café.txt"):
            with self.subTest(path=path), self.assertRaises(PolicyError):
                authorize("read", path, rules)

    def test_invalid_targets_even_when_explicitly_listed(self):
        for path in (None, False, 1, b"x", [], "", ".", "..", "/", "//server/file",
                     "/abs", "a/", "a//b", "./file", "a/./file", "a/..", "../outside",
                     "a/../b", "a\\b", "C:/file", "c:file", "a/D:foo", "a/\x00b",
                     "a/b\n", "a/\tb", "a/\x7fb", "\ud800", "a/\u202eb", " ",
                     " a", "a /b", "a/ b", "a/b "):
            with self.subTest(path=path), self.assertRaises(PolicyError):
                authorize("read", path, policy(readable=[path]))

    def test_no_normalization_into_an_existing_grant(self):
        rules = policy(editable=["a/b"])
        for path in ("a//b", "./a/b", "a/c/../b", "a\\b", "a/./b", "a/b/"):
            with self.subTest(path=path), self.assertRaises(PolicyError):
                authorize("edit", path, rules)

    def test_no_unknown_operation_or_mode(self):
        for op in ("", "Read", "read ", "write", "delete", "rename", "exec", None, []):
            with self.subTest(op=op), self.assertRaises(PolicyError):
                authorize(op, "docs/readme.md", policy())
        for mode in ("research", "Research ", "Unsafe", "", None, 1, []):
            with self.subTest(mode=mode), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", policy(mode=mode))

    def test_structure_is_checked_before_permissions(self):
        for rules in (None, True, [], "policy", {}, policy(extra=True),
                      policy(readonly_verified=1), {**policy(), 42: "unknown"}):
            with self.subTest(rules=rules), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", rules)
        for key in ("mode", "readable", "editable", "creatable", "protected"):
            rules = policy()
            del rules[key]
            with self.subTest(omitted=key), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", rules)

    def test_malformed_scope_denies_even_if_a_grant_would_match(self):
        target = "src/main.py"
        for key in ("readable", "editable", "creatable", "protected"):
            for bad in (None, target, b"file", 1, {target: True}, iter([target]),
                        [target, "../bad"], [target, 3], [target, []]):
                with self.subTest(key=key, bad=bad), self.assertRaises(PolicyError):
                    authorize("edit", target, policy(**{key: bad}))

    def test_no_mutation_or_stale_authorization(self):
        rules = policy(readable=("x",), editable={"x"}, creatable=frozenset({"z"}))
        original = deepcopy(rules)
        proxy = MappingProxyType(rules)
        for op, path in (("read", "x"), ("edit", "x"), ("create", "z")):
            self.assertIsNone(authorize(op, path, proxy))
        self.assertEqual(original, rules)
        rules["protected"].append("x")
        with self.assertRaises(PolicyError):
            authorize("edit", "x", proxy)
        self.assertEqual(rules["protected"], ["x"])

    def test_duplicate_protected_entries_rejected_in_both_orders(self):
        target = "src/main.py"
        # Both the explicit edit and create grants must lose to protection.
        rules = policy(creatable=[target])
        pairs = [(k, v) for k, v in rules.items() if k != "protected"]
        for first, second in (([target], []), ([], [target])):
            view = PolicyViews(rules, pairs=pairs + [
                ("protected", first), ("protected", second),
            ])
            for op in ("edit", "create"):
                with self.subTest(first=first, op=op), self.assertRaises(PolicyError):
                    authorize(op, target, view)

    def test_duplicate_modes_rejected_in_both_orders(self):
        rules = policy()
        pairs = [(k, v) for k, v in rules.items() if k != "mode"]
        for first, second in (("Research", "Standard"), ("Standard", "Research")):
            view = PolicyViews(rules, pairs=pairs + [("mode", first), ("mode", second)])
            with self.subTest(first=first), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", view)

    def test_readonly_verification_must_not_be_synthesized(self):
        rules = policy(mode="Research", readonly_verified=True)
        listed = [key for key in rules if key != "readonly_verified"]
        # Even matching items() and indexed lookups cannot add an unlisted key.
        with self.assertRaises(PolicyError):
            authorize("read", "docs/readme.md", PolicyViews(rules, listed=listed))

    def test_hidden_editable_or_creatable_is_inconsistent(self):
        rules = policy()
        for key in ("editable", "creatable"):
            pairs = [(k, v) for k, v in rules.items() if k != key]
            with self.subTest(key=key), self.assertRaises(PolicyError):
                authorize("read", "docs/readme.md", PolicyViews(rules, pairs=pairs))

    def test_duplicate_or_disagreeing_enumerated_keys_are_rejected(self):
        rules = policy()
        for views in (
            {"listed": [*rules, "mode"]},
            {"keys": [*rules, "mode"]},
            {"keys": [key for key in rules if key != "protected"]},
            {"listed": [key for key in rules if key != "readonly_verified"],
             "keys": list(rules)},
        ):
            with self.subTest(views=views), self.assertRaises(PolicyError):
                authorize("read", "docs/readme.md", PolicyViews(rules, **views))

    def test_indexed_policy_values_cannot_disagree_with_items(self):
        target = "src/main.py"
        for op, path, indexed, items in (
            ("edit", target, policy(protected=[target]), policy()),
            ("edit", target, policy(), policy(protected=[target])),
            ("edit", target, policy(mode="Research"), policy()),
            ("read", "docs/readme.md", policy(mode="Research"),
             policy(mode="Research", readonly_verified=True)),
        ):
            with self.subTest(indexed=indexed, items=items), self.assertRaises(PolicyError):
                authorize(op, path, PolicyViews(indexed, pairs=items.items()))

    def test_item_pairs_must_be_well_formed(self):
        rules = policy()
        pairs = list(rules.items())
        for invalid in ("mode", ("mode",), ("mode", "Standard", "extra")):
            with self.subTest(invalid=invalid), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", PolicyViews(rules, pairs=[invalid, *pairs]))

    def test_string_subclass_is_not_a_builtin_policy_key(self):
        class Label(str):
            pass

        rules = policy()
        names = [Label(k) if k == "mode" else k for k in rules]
        pairs = [(Label(k) if k == "mode" else k, v) for k, v in rules.items()]
        for views in ({"listed": names}, {"keys": names}, {"pairs": pairs}):
            with self.subTest(views=views), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", PolicyViews(rules, **views))

    def test_consistent_mapping_views_keep_all_four_collection_types(self):
        rules = policy(readable=("x",), editable={"x"}, creatable=frozenset({"z"}),
                       protected=["y"])
        for wrap in (dict, MappingProxyType, UserDict, PolicyViews):
            with self.subTest(wrapper=wrap):
                valid = wrap(rules)
                self.assertIsNone(authorize("read", "x", valid))
                self.assertIsNone(authorize("edit", "x", valid))
                self.assertIsNone(authorize("create", "z", valid))
                self.assertIsNone(authorize(
                    "read", "x", wrap(dict(rules, mode="Research", readonly_verified=True))
                ))


    def test_equal_independent_values_and_different_key_orders_are_allowed(self):
        rules = policy(
            readable=["data/a"], editable={"data/b"},
            creatable=frozenset({"data/c"}), protected=["data/guard"],
        )
        copied_values = [
            ("protected", list(rules["protected"])),
            ("editable", set(rules["editable"])),
            ("creatable", frozenset(list(rules["creatable"]))),
            ("readonly_verified", rules["readonly_verified"]),
            ("readable", list(rules["readable"])),
            ("mode", rules["mode"]),
        ]
        for key, copy in copied_values:
            if key not in {"mode", "readonly_verified"}:
                self.assertIsNot(copy, rules[key])
        separate = PolicyViews(rules, keys=reversed(rules), pairs=copied_values)
        for op, path in (("read", "data/a"), ("edit", "data/b"), ("create", "data/c")):
            with self.subTest(op=op):
                self.assertIsNone(authorize(op, path, separate))

    def test_disagreeing_length_is_rejected_with_otherwise_consistent_views(self):
        rules = policy()

        class IncorrectSize(PolicyViews):
            def __init__(self, values, adjustment):
                super().__init__(values)
                self._adjustment = adjustment

            def __len__(self):
                return super().__len__() + self._adjustment

        for adjustment in (-1, 1):
            with self.subTest(adjustment=adjustment), self.assertRaises(PolicyError):
                authorize("edit", "src/main.py", IncorrectSize(rules, adjustment))


class IdentityPolicyViews(Mapping):
    """Three views of equal text, with direct reads tracked by original object."""

    projections = ("iteration", "keys", "items")

    def __init__(self, values, *, different=None, unavailable=None, shared=False):
        names = tuple(values)
        orders = (names, names[::-1], names[1:] + names[:1])
        self._originals = {}
        self._lookups = {}
        self.reads = []
        for view, order in zip(self.projections, orders):
            originals = {}
            for name in order:
                key = name if shared else (" " + name)[1:]
                originals[name] = key
                self._lookups[id(key)] = deepcopy(values[name])
            self._originals[view] = originals

        self._pairs = tuple(
            (key, deepcopy(values[name]))
            for name, key in self._originals["items"].items()
        )
        self._unavailable_id = None
        if different is not None:
            view, name, value = different
            self._lookups[id(self.original(view, name))] = deepcopy(value)
        if unavailable is not None:
            self._unavailable_id = id(self.original(*unavailable))

    def original(self, view, name):
        return self._originals[view][name]

    def __iter__(self):
        return iter(self._originals["iteration"].values())

    def __len__(self):
        return len(self._originals["iteration"])

    def keys(self):
        return tuple(self._originals["keys"].values())

    def items(self):
        return self._pairs

    def __getitem__(self, key):
        identity = id(key)
        self.reads.append(identity)
        if identity == self._unavailable_id:
            raise OSError("private diagnostic from policy fixture")
        return deepcopy(self._lookups[identity])


class OriginalPolicyKeyTests(unittest.TestCase):
    def test_conflicting_value_for_any_one_original_key_is_rejected(self):
        cases = (
            ("edit", "src/main.py", policy(), "mode", "Research"),
            ("edit", "src/main.py", policy(), "protected", ["src/main.py"]),
            ("edit", "src/main.py", policy(), "editable", []),
            ("create", "tests/test_new.py", policy(), "creatable", []),
            ("read", "docs/readme.md", policy(), "readable", []),
            ("read", "docs/readme.md", policy(mode="Research", readonly_verified=True),
             "readonly_verified", False),
        )
        for op, path, values, field, alternate in cases:
            self.assertIsNone(authorize(op, path, values))
            for view in IdentityPolicyViews.projections:
                data = IdentityPolicyViews(values, different=(view, field, alternate))
                keys = [data.original(p, field) for p in data.projections]
                self.assertEqual(len({id(key) for key in keys}), 3)
                self.assertTrue(all(type(key) is str and key == field for key in keys))
                with self.subTest(field=field, view=view), self.assertRaises(PolicyError):
                    authorize(op, path, data)

    def test_unavailable_direct_read_in_any_projection_fails_closed(self):
        rules = policy(mode="Research", readonly_verified=True)
        for field in rules:
            for view in IdentityPolicyViews.projections:
                data = IdentityPolicyViews(rules, unavailable=(view, field))
                with self.subTest(field=field, view=view):
                    with self.assertRaises(PolicyError) as failure:
                        authorize("read", "docs/readme.md", data)
                    self.assertNotIn("private diagnostic", str(failure.exception))

    def test_distinct_equal_originals_are_all_read_without_mutating_input(self):
        rules = policy(
            readable=["data/a"], editable={"data/b"},
            creatable=frozenset({"data/c"}), protected=("data/guard",),
        )
        before = deepcopy(rules)
        data = IdentityPolicyViews(rules)
        originals = [id(data.original(view, field))
                     for view in data.projections for field in rules]
        self.assertEqual(len(set(originals)), 3 * len(rules))
        for op, path in (("read", "data/a"), ("edit", "data/b"), ("create", "data/c")):
            with self.subTest(op=op):
                data.reads.clear()
                self.assertIsNone(authorize(op, path, data))
                self.assertCountEqual(data.reads, originals)
        self.assertEqual(rules, before)

    def test_one_original_shared_by_all_projections_is_read_once(self):
        rules = policy(mode="Research", readonly_verified=True)
        data = IdentityPolicyViews(rules, shared=True)
        self.assertIsNone(authorize("read", "docs/readme.md", data))
        self.assertCountEqual(data.reads, [id(key) for key in rules])


if __name__ == "__main__":
    unittest.main()
