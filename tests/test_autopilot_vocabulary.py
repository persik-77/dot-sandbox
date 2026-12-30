"""Independent offline contract tests; run discovery with the repository importable."""

from collections import UserDict
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, asdict, fields, replace
from enum import StrEnum
import hashlib
import json
from types import MappingProxyType
import unittest
from unittest.mock import patch
from uuid import RFC_4122, UUID

from autopilot.contracts import (
    Binding, CheckStatus, ConflictError, ContractError, Event, Fence,
    PolicyError, State, canonical_json, digest, new_id,
)


class _PairsMapping(Mapping):
    """Expose exactly the pairs returned by items(), including malformed input."""

    def __init__(self, pairs):
        self._pairs = tuple(pairs)

    def __iter__(self):
        return (key for key, _ in self._pairs)

    def __len__(self):
        return len(self._pairs)

    def __getitem__(self, key):
        for candidate, value in self._pairs:
            if key == candidate:
                return value
        raise KeyError(key)

    def items(self):
        return iter(self._pairs)


class _DifferentHashKey(str):
    def __hash__(self):
        return ~str.__hash__(self)


class _IdentityKey(str):
    def __eq__(self, other):
        return self is other

    def __hash__(self):
        return 101

    def __str__(self):
        return "first-rendered"


class _TypeBoundKey(str):
    def __eq__(self, other):
        return type(other) is type(self) and str.__eq__(self, other)

    def __hash__(self):
        return 202

    def __str__(self):
        return "second-rendered"


class _SplitMapping(Mapping):
    """Provide separately controllable enumeration and direct lookup views."""

    def __init__(self, index, *, iteration=None, keys=None, pairs=None, length=None):
        self._index = index
        self._iteration = tuple(index) if iteration is None else iteration
        self._keys = tuple(index) if keys is None else keys
        self._pairs = tuple(index.items()) if pairs is None else pairs
        self._length = len(index) if length is None else length

    def __iter__(self):
        return iter(self._iteration)

    def keys(self):
        return iter(self._keys)

    def items(self):
        return iter(self._pairs)

    def __len__(self):
        return self._length

    def __getitem__(self, key):
        return self._index[key]


class _UnreadableMapping(_SplitMapping):
    def __getitem__(self, key):
        raise RuntimeError("fixture lookup failed")


class _RewrittenPayload(dict):
    def items(self):
        return (("ready", 1),)


class _MisleadingInteger(int):
    def __eq__(self, other):
        return True

    def __int__(self):
        return 2


class _ReverseList(list):
    def __iter__(self):
        return reversed(self)


class _ReverseTuple(tuple):
    def __iter__(self):
        return reversed(self)


class _MutatesWhileYielding(_SplitMapping):
    def __init__(self):
        self.shared = [True]
        super().__init__({"ready": self.shared, "count": 2})

    def items(self):
        yield "ready", self.shared
        self.shared[0] = 1
        yield "count", 2


class _MutatesOnLookup(_SplitMapping):
    def __init__(self):
        super().__init__({"ready": [True]})

    def __getitem__(self, key):
        value = super().__getitem__(key)
        value[0] = 1
        return value


class _MutatesNeighbor(_SplitMapping):
    def __init__(self, neighbor):
        self.neighbor = neighbor
        super().__init__({"enabled": True})

    def items(self):
        self.neighbor[0] = 1
        return super().items()


class _TooManyPairs(_SplitMapping):
    def __init__(self):
        super().__init__({"ready": True})
        self.read_count = 0

    def items(self):
        for pair in (("ready", True), ("extra", True), ("never read", True)):
            self.read_count += 1
            yield pair


class _NestedReadFailure(_SplitMapping):
    def __getitem__(self, key):
        raise OSError("private fixture text")


def _event_for(value):
    return Event("t", 1, "CHECK", 0, {"nested": value})


_COUNTED_READS = ("length", "iteration", "keys", "items", "index")


class _CountedMapping(Mapping):
    def __init__(self, child, reads):
        self._key = "child"
        self._child = child
        self._reads = reads

    def __len__(self):
        self._reads["length"] += 1
        return 1

    def __iter__(self):
        self._reads["iteration"] += 1
        return iter((self._key,))

    def keys(self):
        self._reads["keys"] += 1
        return (self._key,)

    def items(self):
        self._reads["items"] += 1
        return ((self._key, self._child),)

    def __getitem__(self, key):
        self._reads["index"] += 1
        if key is not self._key:
            raise KeyError(key)
        return self._child


def _counted_chain(depth, leaf=True):
    reads = [dict.fromkeys(_COUNTED_READS, 0) for _ in range(depth)]
    wrapped = plain = leaf
    for level in reversed(reads):
        wrapped = _CountedMapping(wrapped, level)
        plain = {"child": plain}
    return wrapped, plain, reads


class _CountedWideMapping(_SplitMapping):
    def __init__(self):
        super().__init__({str(n): True for n in range(256)})
        self.yielded = 0

    def __iter__(self):
        for key in super().__iter__():
            self.yielded += 1
            yield key


class VocabularyTests(unittest.TestCase):
    def test_exact_wire_names(self):
        for enum, names in (
            (State, "CREATED ANALYZING PLANNING APPROVAL_REQUIRED PREPARING RUNNING "
                    "VERIFYING REVIEW_REQUIRED COMPLETED PAUSED NEEDS_INPUT RECOVERING "
                    "FAILED CANCELLED"),
            (CheckStatus, "PASSED FAILED UNAVAILABLE INCONCLUSIVE NOT_RUN"),
        ):
            with self.subTest(enum=enum):
                self.assertTrue(issubclass(enum, StrEnum))
                self.assertEqual(list(enum.__members__), names.split())
                for name in names.split():
                    member = enum[name]
                    self.assertEqual(member.value, name)
                    self.assertIs(enum(name), member)
                    self.assertEqual(str(member), name)
                    self.assertEqual(json.dumps(member), '"' + name + '"')
                    self.assertEqual(canonical_json(member), '"' + name + '"')
                with self.assertRaises(ValueError):
                    enum("unknown")

    def test_specific_errors(self):
        self.assertTrue(issubclass(ContractError, ValueError))
        self.assertTrue(issubclass(ConflictError, ContractError))
        self.assertTrue(issubclass(PolicyError, ContractError))
        self.assertIsNot(ConflictError, PolicyError)

    def test_fresh_internal_ids(self):
        ids = [new_id() for _ in range(64)]
        self.assertEqual(len(set(ids)), len(ids))
        for value in ids:
            self.assertRegex(value, r"^[0-9a-f]{32}\Z")
            parsed = UUID(hex=value)
            self.assertEqual(parsed.version, 4)
            self.assertEqual(parsed.variant, RFC_4122)
            self.assertEqual(parsed.hex, value)


class EncodingTests(unittest.TestCase):
    def test_known_wire_bytes_and_hash(self):
        data = {"я": [True, False, None, -7, "🟢"], "a": {"b": "é", "a": "\n"}}
        expected = r'{"a":{"a":"\n","b":"é"},"я":[true,false,null,-7,"🟢"]}'
        self.assertEqual(canonical_json(data), expected)
        self.assertEqual(digest(data), hashlib.sha256(expected.encode("utf-8")).hexdigest())
        self.assertEqual(digest({}),
                         "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a")

    def test_mapping_order_and_aliases_do_not_change_digest(self):
        shared = {"z": CheckStatus.PASSED, "a": State.RUNNING}
        first = MappingProxyType({"b": shared, "a": [shared]})
        second = {"a": [{"a": "RUNNING", "z": "PASSED"}], "b": dict(shared)}
        self.assertEqual(canonical_json(first), canonical_json(second))
        self.assertEqual(digest(first), digest(second))
        self.assertNotEqual(digest([1, 2]), digest([2, 1]))
        self.assertNotEqual(digest(True), digest(1))
        self.assertNotEqual(digest(None), digest(0))
        self.assertNotEqual(digest("é"), digest("e\u0301"))

    def test_no_floats_at_any_depth(self):
        for value in (0.0, -0.0, 1.5, float("nan"), float("inf"), float("-inf")):
            for data in (value, {"a": [("x", value)]}):
                for encode in (canonical_json, digest):
                    with self.subTest(value=value, encode=encode.__name__):
                        with self.assertRaises(ContractError):
                            encode(data)

    def test_no_coerced_keys_or_non_json_values(self):
        for data in ({1: "x", "1": "y"}, {"a": [{False: 0}]}, {None: 0},
                     {"x": b"data"}, {"a", "b"}, object(), "\ud800", {"\udfff": 2}):
            for encode in (canonical_json, digest):
                with self.subTest(data=data, encode=encode.__name__):
                    with self.assertRaises(ContractError):
                        encode(data)

    def test_duplicate_mapping_keys_rejected_at_every_depth(self):
        for values in ((1, 2), (2, 1), (1, 1)):
            pairs = _PairsMapping([("same", values[0]), ("same", values[1])])
            for data in (pairs, {"outer": [pairs]}):
                for encode in (canonical_json, digest):
                    with self.subTest(values=values, data=data, encode=encode.__name__):
                        with self.assertRaisesRegex(ContractError, "duplicate string mapping key"):
                            encode(data)

    def test_duplicate_is_based_on_json_key_text_not_custom_hash(self):
        other = _DifferentHashKey("same")
        self.assertNotEqual(hash(other), hash("same"))
        pairs = _PairsMapping([("same", 1), (other, 2)])
        for encode in (canonical_json, digest):
            with self.subTest(encode=encode.__name__):
                with self.assertRaisesRegex(ContractError, "duplicate string mapping key"):
                    encode(pairs)

    def test_equal_key_text_rejected_in_both_orders_despite_custom_comparison(self):
        first, second = _IdentityKey("same"), _TypeBoundKey("same")
        self.assertEqual(str.__str__(first), str.__str__(second))
        self.assertFalse(first == second)
        self.assertFalse(second == first)
        self.assertNotEqual(hash(first), hash(second))
        self.assertNotEqual(str(first), str(second))
        entries = ((first, 1), (second, 2))
        for order in (entries, entries[::-1]):
            pairs = _PairsMapping(order)
            for data in (pairs, {"outer": [pairs]}):
                for encode in (canonical_json, digest):
                    with self.subTest(order=order, nested=data is not pairs, encode=encode):
                        with self.assertRaisesRegex(ContractError, "duplicate string mapping key"):
                            encode(data)

    def test_distinct_subclass_key_text_has_the_same_wire_form_as_plain_keys(self):
        entries = ((_IdentityKey("ключ"), 1), (_TypeBoundKey("é"), 2))
        plain = {"ключ": 1, "é": 2}
        for order in (entries, entries[::-1]):
            pairs = _PairsMapping(order)
            with self.subTest(order=order):
                self.assertEqual(canonical_json(pairs), canonical_json(plain))
                self.assertEqual(digest(pairs), digest(plain))

    def test_unique_mapping_keys_preserve_text_and_object_boundaries(self):
        pairs = _PairsMapping([("same", 0), ("é", 2), ("e\u0301", 1)])
        plain = {"same": 0, "é": 2, "e\u0301": 1}
        # Repetition across objects is not a duplicate within an object.
        self.assertEqual(canonical_json([pairs, pairs]), canonical_json([plain, plain]))
        self.assertEqual(digest([pairs, pairs]), digest([plain, plain]))

    def _assert_mapping_rejected(self, value):
        for encode in (canonical_json, digest):
            with self.subTest(encode=encode.__name__):
                with self.assertRaises(ContractError):
                    encode(value)

    def test_incomplete_mapping_views_disagree_with_keys_or_length(self):
        raw = {"mode": "safe", "limit": 1}
        for kwargs in (
            {"iteration": ("mode",), "pairs": (("mode", "safe"),)},
            {"iteration": ("mode",), "keys": ("mode",), "pairs": (("mode", "safe"),)},
            {"keys": ("mode",), "length": 2},
            {"length": 1},
            {"length": 3},
        ):
            with self.subTest(kwargs=kwargs):
                self._assert_mapping_rejected(_SplitMapping(raw, **kwargs))

    def test_same_size_mapping_views_cannot_add_or_hide_keys(self):
        raw = {"mode": "safe", "limit": 1}
        for kwargs in (
            {"iteration": ("mode", "extra")},
            {"keys": ("mode", "extra")},
            {"pairs": (("mode", "safe"), ("extra", 10))},
        ):
            with self.subTest(kwargs=kwargs):
                self._assert_mapping_rejected(_SplitMapping(raw, **kwargs))

    def test_duplicates_in_each_mapping_view_are_rejected_before_collapse(self):
        raw = {"mode": "safe", "limit": 1}
        for kwargs in (
            {"iteration": ("mode", "mode")},
            {"keys": ("mode", "mode")},
            {"pairs": (("mode", "safe"), ("mode", "unsafe"))},
        ):
            with self.subTest(kwargs=kwargs):
                self._assert_mapping_rejected(_SplitMapping(raw, **kwargs))

    def test_nested_lookup_conflicts_preserve_scalar_types_and_array_order(self):
        for first, second in (
            (True, 1),
            (False, 0),
            ([1, 2], [2, 1]),
            ({"detail": [True]}, {"detail": [1]}),
            (_MisleadingInteger(1), 2),
            (_IdentityKey("underlying"), "first-rendered"),
        ):
            for indexed, paired in ((first, second), (second, first)):
                invalid = _SplitMapping({"proof": indexed}, pairs=(("proof", paired),))
                with self.subTest(indexed=indexed, paired=paired):
                    self._assert_mapping_rejected(invalid)
                    self._assert_mapping_rejected({"outer": [invalid]})

    def test_lookup_uses_original_keys_from_every_view(self):
        first, second = _IdentityKey("limit"), _TypeBoundKey("limit")
        raw = {first: 1, second: 2}
        for kwargs in (
            {"iteration": (first,), "keys": (second,), "pairs": ((first, 1),)},
            {"iteration": (second,), "keys": (first,), "pairs": ((first, 1),)},
            {"iteration": (first,), "keys": (first,), "pairs": ((second, 1),)},
        ):
            with self.subTest(kwargs=kwargs):
                self._assert_mapping_rejected(_SplitMapping(raw, length=1, **kwargs))

    def test_mapping_lookup_failure_becomes_contract_error(self):
        missing = _SplitMapping({}, iteration=("field",), keys=("field",),
                                pairs=(("field", True),), length=1)
        for data in (missing, _UnreadableMapping({"field": True})):
            with self.subTest(data=data):
                self._assert_mapping_rejected(data)

    def test_independent_mapping_views_with_equal_json_are_accepted(self):
        nested = {"enabled": [True, None, "é"], "value": 1}
        indexed = UserDict({"β": MappingProxyType(nested), "a": 0})
        paired = (("a", 0), ("β", {"value": _MisleadingInteger(1),
                                "enabled": (True, None, "é")}))
        source = _SplitMapping(indexed, iteration=("β", "a"),
                               keys=("a", "β"), pairs=paired)
        expected = {"a": 0, "β": nested}
        self.assertEqual(canonical_json(source), canonical_json(expected))
        self.assertEqual(digest(source), digest(expected))
        self.assertEqual(canonical_json(indexed), canonical_json(expected))

    def _assert_fresh_json_boundaries_reject(self, make):
        for consume in (canonical_json, digest, _event_for):
            with self.subTest(consume=consume.__name__):
                document = make()
                with self.assertRaises(ContractError) as error:
                    consume(document)
                self.assertNotIn("private fixture text", str(error.exception))

    def test_nested_sequence_subclasses_preserve_builtin_order(self):
        shared = {"проверки": [True, "🟢"]}
        raw = {"list": _ReverseList([shared, 7]),
               "tuple": _ReverseTuple((7, shared))}
        plain = {"list": [{"проверки": [True, "🟢"]}, 7],
                 "tuple": [7, {"проверки": [True, "🟢"]}]}
        self.assertEqual(list(raw["list"]), [7, shared])
        self.assertEqual(list(raw["tuple"]), [shared, 7])
        expected = json.dumps({"data": plain}, sort_keys=True,
                              separators=(",", ":"), ensure_ascii=False)
        for document in (
            {"data": raw},
            _SplitMapping({"data": raw}, pairs=(("data", plain),)),
            _SplitMapping({"data": plain}, pairs=(("data", raw),)),
        ):
            with self.subTest(document=document):
                self.assertEqual(canonical_json(document), expected)
                self.assertEqual(digest(document),
                                 hashlib.sha256(expected.encode("utf-8")).hexdigest())
                self.assertEqual(_event_for(document).payload, {"nested": {"data": plain}})

    def test_pair_value_is_detached_before_items_advances(self):
        self._assert_fresh_json_boundaries_reject(_MutatesWhileYielding)

    def test_same_reference_changed_during_lookup_is_rejected(self):
        self._assert_fresh_json_boundaries_reject(_MutatesOnLookup)

    def test_plain_parent_compares_a_value_changed_by_another_pair(self):
        def make():
            shared = [True]
            return {"first": shared, "later": _MutatesNeighbor(shared)}

        self._assert_fresh_json_boundaries_reject(make)

    def test_missing_pair_and_nested_read_failure_are_rejected(self):
        for make in (
            lambda: _SplitMapping({"ready": True}, pairs=()),
            lambda: {"inside": _NestedReadFailure({"ready": True})},
            lambda: {"inside": _SplitMapping({"ready": 1}, pairs=(("ready", True),))},
        ):
            self._assert_fresh_json_boundaries_reject(make)

    def test_items_reads_at_most_the_declared_count_plus_one(self):
        for consume in (canonical_json, digest, _event_for):
            with self.subTest(consume=consume.__name__):
                document = _TooManyPairs()
                with self.assertRaises(ContractError):
                    consume(document)
                self.assertEqual(document.read_count, len(document) + 1)

    def test_json_integers_are_not_limited_to_sqlite_range(self):
        outside = 1 << 63
        document = {"large": outside, "small": -outside - 1}
        expected = '{"large":9223372036854775808,"small":-9223372036854775809}'
        self.assertEqual(canonical_json(document), expected)
        self.assertEqual(digest(document),
                         hashlib.sha256(expected.encode("utf-8")).hexdigest())
        self.assertEqual(_event_for(document).payload, {"nested": document})

    def test_counted_nested_mapping_profile_matches_builtin_documents(self):
        for depth, per_view in ((4, 15), (8, 255), (12, 4095)):
            with self.subTest(depth=depth):
                wrapped, plain, reads = _counted_chain(depth)
                baseline = canonical_json(plain)
                self.assertEqual(canonical_json(wrapped), baseline)
                self.assertEqual(reads, [
                    dict.fromkeys(_COUNTED_READS, 1 << level)
                    for level in range(depth)
                ])
                for view in _COUNTED_READS:
                    self.assertEqual(sum(layer[view] for layer in reads), per_view)

    def test_shared_budget_stops_excessive_nested_observations(self):
        for encode in (canonical_json, digest, _event_for):
            with self.subTest(encode=encode.__name__):
                wrapped, plain, reads = _counted_chain(14)
                with self.assertRaisesRegex(ContractError, "JSON snapshot work limit exceeded"):
                    encode(wrapped)
                observed = sum(sum(level.values()) for level in reads)
                self.assertGreater(observed, 0)
                self.assertLess(observed, 1 << 16)
                # The corresponding ordinary document remains valid; a failed
                # encoding must not consume the next call's work budget.
                expected = json.dumps(plain, sort_keys=True, separators=(",", ":"))
                self.assertEqual(canonical_json(plain), expected)

    def test_work_budget_charges_each_element_of_a_mapping_view(self):
        document = _CountedWideMapping()
        with patch("autopilot.contracts._SNAPSHOT_STEP_LIMIT", 40):
            with self.assertRaisesRegex(ContractError, "JSON snapshot work limit exceeded"):
                canonical_json(document)
        self.assertGreater(document.yielded, 0)
        self.assertLess(document.yielded, 40)
        self.assertEqual(canonical_json({"item": 1}), '{"item":1}')

    def test_nested_budget_does_not_skip_mutations_of_the_same_reference(self):
        for mutable in (_MutatesWhileYielding, _MutatesOnLookup):
            for consume in (canonical_json, digest, _event_for):
                with self.subTest(mutable=mutable.__name__, consume=consume.__name__):
                    wrapped, _, _ = _counted_chain(4, mutable())
                    with self.assertRaisesRegex(ContractError, "inconsistent JSON mapping value"):
                        consume(wrapped)

    def test_cycles_are_not_shared_values(self):
        loop = []
        loop.append({"cycle": loop})
        with self.assertRaises(ContractError):
            canonical_json(loop)
        with self.assertRaises(ContractError):
            digest(loop)


class RecordTests(unittest.TestCase):
    def test_frozen_records_and_exact_field_order(self):
        opaque = " Owner/Ж:e\u0301 "
        fence = Fence("t", opaque, 4)
        binding = Binding("t", "s", "a", "c" * 40, "b" * 40, "image:v1",
                          *(digest(n) for n in range(6)))
        event = Event("t", 1, "CREATED", 0, {"observed": None})
        for record, names in (
            (fence, "task_id owner_id generation"),
            (binding, "task_id stage_id attempt_id source_commit baseline image_id "
                      "plan_digest policy_digest checks_digest verifier_digest "
                      "candidate_digest patch_digest"),
            (event, "task_id seq kind at_ms payload"),
        ):
            self.assertEqual([f.name for f in fields(record)], names.split())
            for name in names.split():
                with self.subTest(record=type(record).__name__, field=name):
                    with self.assertRaises(FrozenInstanceError):
                        setattr(record, name, None)
            self.assertEqual(type(record)(**asdict(record)), record)
        self.assertEqual(fence.owner_id, opaque)
        self.assertNotEqual(digest(asdict(binding)),
                            digest(asdict(replace(binding, attempt_id="a2"))))

    def test_payload_is_a_detached_json_snapshot(self):
        original = {"nested": [{"check": CheckStatus.NOT_RUN}]}
        event = Event("t", 1, "CHECK", 0, original)
        original["nested"][0]["check"] = "PASSED"
        self.assertIsInstance(event.payload, dict)
        self.assertEqual(event.payload, {"nested": [{"check": "NOT_RUN"}]})
        with self.assertRaises(TypeError):
            event.payload["other"] = 1
        with self.assertRaises(TypeError):
            event.payload["nested"].append(True)
        with self.assertRaises(TypeError):
            event.payload["nested"][0].update(check="PASSED")
        self.assertEqual(json.loads(canonical_json(asdict(event)))["payload"],
                         {"nested": [{"check": "NOT_RUN"}]})

    def test_event_rejects_split_view_payloads_and_detaches_valid_payloads(self):
        nested_bad = _SplitMapping({"ready": True}, pairs=(("ready", 1),))
        for payload in (_RewrittenPayload(ready=True), {"outer": nested_bad}):
            with self.subTest(payload=payload):
                with self.assertRaises(ContractError):
                    Event("t", 1, "CHECK", 0, payload)

        source = {"ready": [True]}
        pairs = (("ready", (True,)),)
        event = Event("t", 1, "CHECK", 0, {"outer": _SplitMapping(source, pairs=pairs)})
        source["ready"].append(False)
        self.assertEqual(event.payload, {"outer": {"ready": [True]}})
        self.assertEqual(canonical_json(event.payload), '{"outer":{"ready":[true]}}')

    def test_sqlite_bounds_for_event_and_fence_metadata(self):
        maximum = (1 << 63) - 1
        for field, make, zero_allowed in (
            ("generation", lambda n: Fence("t", "owner", n), False),
            ("seq", lambda n: Event("t", n, "CHECK", 0, {}), False),
            ("at_ms", lambda n: Event("t", 1, "CHECK", n, {}), True),
        ):
            with self.subTest(field=field):
                self.assertEqual(getattr(make(maximum), field), maximum)
                for bad in (maximum + 1, True, False, -1):
                    with self.subTest(bad=bad):
                        with self.assertRaises(ContractError):
                            make(bad)
                if zero_allowed:
                    self.assertEqual(getattr(make(0), field), 0)
                else:
                    with self.assertRaises(ContractError):
                        make(0)

    def test_counter_and_payload_negative_controls(self):
        for bad in (True, False, 1.0, -1, "1", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ContractError):
                    Fence("t", "owner", bad)
                with self.assertRaises(ContractError):
                    Event("t", bad, "START", 0, {})
                with self.assertRaises(ContractError):
                    Event("t", 1, "START", bad, {})
        with self.assertRaises(ContractError):
            Fence("t", "owner", 0)
        with self.assertRaises(ContractError):
            Event("t", 0, "START", 1, {})
        for bad in ([], None, {"count": [1.0]}, {0: "bad"}):
            with self.assertRaises(ContractError):
                Event("t", 1, "START", 0, bad)


class LegacyBuiltinSnapshotTests(unittest.TestCase):
    @staticmethod
    def _samples_wire(count):
        return '{"samples":[' + "0," * (count - 1) + "0]}"

    def test_legacy_builtin_sample_document_keeps_bytes_digest_and_event(self):
        samples = [0] * 44_000
        document = {"samples": samples}
        expected = self._samples_wire(len(samples))
        self.assertEqual(canonical_json(document), expected)
        self.assertEqual(digest(document),
                         hashlib.sha256(expected.encode("utf-8")).hexdigest())
        event = Event("t", 1, "CHECKPOINT", 0, document)
        samples[0] = 1
        self.assertEqual(event.payload["samples"][0], 0)
        self.assertEqual(canonical_json(event.payload), expected)

    def test_linear_snapshot_has_a_finite_exact_boundary(self):
        # Root, its one key, the list, and one step per sample.
        maximum = 131_069
        document = {"samples": [0] * maximum}
        self.assertEqual(canonical_json(document), self._samples_wire(maximum))
        document["samples"].append(0)
        for consume in (canonical_json, digest, lambda payload: Event(
                "t", 1, "CHECKPOINT", 0, payload)):
            with self.subTest(consume=consume):
                with self.assertRaisesRegex(
                        ContractError, "JSON linear snapshot work limit exceeded"):
                    consume(document)
        self.assertEqual(canonical_json({"ok": True}), '{"ok":true}')

    def test_dynamic_snapshot_exact_limit_is_independent_of_linear_work(self):
        for limit in (17, 16):
            with self.subTest(limit=limit):
                wrapped, _, reads = _counted_chain(1)
                with patch("autopilot.contracts._SNAPSHOT_STEP_LIMIT", limit):
                    self.assertEqual(canonical_json({"samples": [0] * 24}),
                                     self._samples_wire(24))
                    if limit == 17:
                        self.assertEqual(canonical_json(wrapped), '{"child":true}')
                    else:
                        with self.assertRaisesRegex(ContractError,
                                                    "JSON snapshot work limit exceeded"):
                            canonical_json(wrapped)
                self.assertEqual(reads[0], dict.fromkeys(_COUNTED_READS, 1))

    def test_ordinary_prefix_does_not_skip_later_user_mapping_observation(self):
        for consume in (canonical_json, digest, _event_for):
            with self.subTest(consume=consume.__name__):
                document = {"samples": [0] * 44_000, "later": _MutatesOnLookup()}
                with self.assertRaisesRegex(ContractError, "inconsistent JSON mapping value"):
                    consume(document)


class FenceIdentifierTests(unittest.TestCase):
    class PlainId(str):
        """A string subclass with ordinary rendering."""

    class RenderedId(str):
        rendered = False

        def __str__(self):
            self.rendered = True
            return "different display"

        def __bool__(self):
            raise AssertionError("tested subclass truth instead of source text")

        def encode(self, *args, **kwargs):
            raise AssertionError("called subclass encoder")

    def _assert_identity(self, kind):
        original = {"task_id": " TaSk/e\u0301 🟢 ", "owner_id": "\tВладелец/É "}
        for field in original:
            with self.subTest(field=field):
                value = kind(original[field])
                fence = Fence(**{**original, field: value}, generation=7)
                for name, text in original.items():
                    self.assertIs(type(getattr(fence, name)), str)
                    self.assertEqual(getattr(fence, name), text)
                self.assertEqual(fence.generation, 7)
                self.assertEqual(Fence(**asdict(fence)), fence)
                self.assertEqual(replace(fence), fence)
                with self.assertRaises(FrozenInstanceError):
                    setattr(fence, field, "other")
                if kind is self.RenderedId:
                    self.assertFalse(value.rendered)

    def test_plain_subclass_detaches_each_identifier(self):
        self._assert_identity(self.PlainId)

    def test_rendered_subclass_preserves_source_without_conversion(self):
        self._assert_identity(self.RenderedId)

    def test_builtin_unicode_remains_opaque(self):
        self._assert_identity(str)
        self.assertNotEqual(Fence("é", " ", 1), Fence("e\u0301", " ", 1))
        self.assertEqual(Fence("\t", " ", 1).owner_id, " ")

    def _assert_rejected(self, *values):
        for field in ("task_id", "owner_id"):
            for value in values:
                with self.subTest(field=field, value=value):
                    inputs = {"task_id": "task", "owner_id": "owner", field: value}
                    with self.assertRaises(ContractError):
                        Fence(**inputs, generation=7)
                    if type(value) is self.RenderedId:
                        self.assertFalse(value.rendered)

    def test_empty_source_rejected_even_with_nonempty_display(self):
        self._assert_rejected("", self.PlainId(""), self.RenderedId(""))

    def test_non_strings_rejected_without_coercion(self):
        class PretendId:
            @property
            def __class__(self):
                return str

            def __str__(self):
                raise AssertionError("converted non-string")

        self._assert_rejected(b"text", 1, None, PretendId())

    def test_invalid_utf8_rejected_even_with_valid_display(self):
        for text in ("\ud800", "prefix\udfff"):
            self._assert_rejected(text, self.PlainId(text), self.RenderedId(text))


if __name__ == "__main__":
    unittest.main()
