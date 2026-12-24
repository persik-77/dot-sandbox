"""A049: inert fixtures and a stub attestation port; no Hermes installation."""

from dataclasses import FrozenInstanceError
import json
import unittest

from autopilot.tool_schemas import (
    ToolCall, ToolError, ToolRefused, ToolReplay, ToolTimeout,
    validate_message, validate_signed_tools, validate_tool_calls, validate_tools,
)


def obj(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def tool(name="palette", schema=None, **options):
    return {"type": "function", "function": {
        "name": name, "parameters": obj() if schema is None else schema,
        "description": "Colour labels.", "strict": True, **options,
    }}


def call(wire="{}", name="palette", ident="call_1"):
    return {"id": ident, "type": "function",
            "function": {"name": name, "arguments": wire}}


class ShapeTests(unittest.TestCase):
    def tools(self, *tools):
        return validate_tools(list(tools), enabled=True)

    def test_feature_off_by_default_and_no_truthy_coercion(self):
        for fn, args in (
            (validate_tools, ([tool()],)),
            (validate_tool_calls, ([call()], [tool()])),
            (validate_message, ({"role": "assistant", "tool_calls": [call()]}, [tool()])),
        ):
            with self.assertRaises(ToolRefused):
                fn(*args)
            for flag in (1, "true", None, [], {}, False):
                with self.assertRaises(ToolRefused):
                    fn(*args, enabled=flag)

    def test_catalog_detached_and_keeps_wire_shape(self):
        original = [tool("sample", obj(size={"type": "integer"})), tool()]
        del original[1]["function"]["strict"]
        copy = validate_tools(original, enabled=True)
        self.assertEqual(copy, original)
        original[0]["function"]["parameters"]["properties"].clear()
        self.assertIn("size", copy[0]["function"]["parameters"]["properties"])

    def test_catalog_malformed_entries_and_duplicates(self):
        for raw in ([], (tool(),), None, "[]", [tool(), tool()],
                    [dict(tool(), type="other")], [dict(tool(), extra=True)],
                    [{"type": "function"}], [{"type": "function", "function": None}],
                    [tool(strict=1)], [tool(strict=False)], [tool(description=0)],
                    [tool(description="é" * 2049)], [tool(extra=[])],
                    [tool(str(i)) for i in range(129)]):
            with self.subTest(case=type(raw).__name__), self.assertRaises(ToolError):
                validate_tools(raw, enabled=True)

    def test_identifiers(self):
        self.tools(tool("A" * 64))
        for bad in (False, None, [], "", "a ", "цвет", "a\n", "a/b", "A" * 65):
            with self.assertRaises(ToolError):
                self.tools(tool(bad))
            if type(bad) is str:
                with self.assertRaises(ToolError):
                    self.tools(tool(schema=obj(**{bad: {"type": "integer"}})))

    def test_only_closed_objects_no_partial_required(self):
        schema = obj(a={"type": "string"}, b={"type": "integer"})
        for bad in ({"type": "string"}, dict(obj(), type=["object", "null"]),
                    {"type": "object"}, dict(schema, additionalProperties=True),
                    dict(schema, additionalProperties=0), dict(schema, required=["a"]),
                    dict(schema, required=["a", "a"]), dict(schema, required=["a", "x"]),
                    dict(schema, required=[{}, "b"]), dict(schema, properties=[]),
                    {k: v for k, v in schema.items() if k != "additionalProperties"}):
            with self.assertRaises(ToolError):
                self.tools(tool(schema=bad))

    def test_schema_keywords_type_and_depth(self):
        for bad in (None, {}, {"type": []}, {"type": "date"}, {"type": ["null", "null"]},
                    {"type": ["string", "integer"]}, {"type": ["null", {}]},
                    {"type": "boolean", "minimum": 1}, {"type": "array"},
                    {"type": "string", "pattern": "x"}, {"type": "string", "default": "x"},
                    {"$ref": "sample"}, {"type": "integer", "oneOf": []},
                    {"type": "array", "items": {"type": "object"}}, {"type": "object"}):
            with self.assertRaises(ToolError):
                self.tools(tool(schema=obj(x=bad)))
        schema = {"type": "integer"}
        for _ in range(12):
            schema = {"type": "array", "items": schema}
        with self.assertRaises(ToolError):
            self.tools(tool(schema=obj(x=schema)))

    def test_bad_enums_and_invalid_bounds(self):
        for bad in ({"type": "boolean", "enum": [1]}, {"type": "null", "enum": [[]]},
                    {"type": "string", "enum": []}, {"type": "string", "enum": "ok"},
                    {"type": "string", "enum": ["ab"], "maxLength": 1},
                    {"type": "number", "enum": [0.0, 0]},
                    {"type": "number", "minimum": 2, "maximum": 1},
                    {"type": "integer", "minimum": True}, {"type": "integer", "maximum": "3"},
                    {"type": "string", "minLength": -1},
                    {"type": "string", "maxLength": 1.0},
                    {"type": "array", "items": obj(), "minItems": False},
                    {"type": "number", "minimum": float("inf")}):
            with self.assertRaises(ToolError):
                self.tools(tool(schema=obj(x=bad)))

    def test_only_plain_builtins_no_user_hooks(self):
        class Unexpected(dict):
            def items(self):
                raise AssertionError("mapping hook invoked")

        class OddString(str):
            def encode(self, *args):
                raise AssertionError("string hook invoked")

        for raw in (Unexpected(tool()), tool(OddString("name")), {1: "x"}):
            with self.assertRaises(ToolError):
                self.tools(raw)

    def test_bounded_work_on_cycles_and_repeated_values(self):
        cycle = []
        cycle.append(cycle)
        shared = ["x"] * 128
        for bad in (cycle, [shared] * 128, "x" * 262145):
            with self.assertRaises(ToolError):
                self.tools(tool(description=bad))


class CallTests(unittest.TestCase):
    def setUp(self):
        self.schema = obj(
            colors={"type": "array", "minItems": 1, "maxItems": 2,
                    "items": obj(label={"type": "string", "minLength": 1, "maxLength": 2},
                                 active={"type": "boolean"})},
            shade={"type": ["null", "string"], "enum": ["light", "dark", None]},
            count={"type": "integer", "minimum": 1, "maximum": 5},
            ratio={"type": "number", "minimum": 0, "maximum": 1},
            empty={"type": "null"},
        )
        self.data = {"colors": [{"label": "蓝", "active": True}], "count": 1,
                     "shade": None, "ratio": 0.5, "empty": None}
        self.tools = [tool(schema=self.schema), tool("noop")]

    def check(self, data):
        return validate_tool_calls([call(json.dumps(data))], self.tools, enabled=True)[0]

    def test_detached_call_canonical_json_and_roundtrip(self):
        result = self.check(self.data)
        self.assertIsInstance(result, ToolCall)
        self.assertEqual(result.id, "call_1")
        self.assertEqual(result.name, "palette")
        self.assertNotIn("蓝", repr(result))
        expected = json.dumps(self.data, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        self.assertEqual(result.arguments_json, expected)
        self.assertEqual(result.as_dict(), call(expected))
        self.assertEqual(result, self.check(dict(reversed(self.data.items()))))
        result.arguments["colors"].clear()
        self.assertEqual(self.data, result.arguments)
        with self.assertRaises(FrozenInstanceError):
            result.name = "noop"

    def test_bounds_and_nested_nullable(self):
        valid = dict(self.data, colors=self.data["colors"] * 2, count=5, shade="dark", ratio=1)
        self.assertEqual(self.check(valid).arguments, valid)
        for key, bad in {
            "colors": [[], self.data["colors"] * 3, [{"label": "abc", "active": True}],
                       [{"label": "", "active": False}], [{"label": "a", "active": 1}],
                       [{"active": True}], [{"label": "a", "active": False, "other": 1}]],
            "shade": [1, "mid"], "count": [0, 6, 2.0, "2", True],
            "ratio": [-0.01, 1.001, False], "empty": [0, {}, ""],
        }.items():
            for value in bad:
                with self.subTest(field=key), self.assertRaises(ToolError):
                    self.check(self.data | {key: value})
        for bad in ({}, self.data | {"extra": 0}):
            with self.assertRaises(ToolError):
                self.check(bad)

    def test_complete_ordered_calls_no_history_mutation(self):
        seen = {"prior"}
        batch = [call(json.dumps(self.data)), call("{}", "noop", "call_2")]
        results = validate_tool_calls(batch, self.tools, enabled=True, seen_ids=seen)
        self.assertEqual([x.id for x in results], ["call_1", "call_2"])
        self.assertEqual(seen, {"prior"})
        batch[1]["function"]["arguments"] = "[1]"
        with self.assertRaises(ToolError):
            validate_tool_calls(batch, self.tools, enabled=True, seen_ids=seen)
        self.assertEqual(seen, {"prior"})

    def test_repeated_id_same_or_different_payload_and_history(self):
        first = call()
        for other in (first, call(name="noop"), call(" { } ")):
            with self.assertRaises(ToolReplay):
                validate_tool_calls([first, other], [tool(), tool("noop")], enabled=True)
        for prior in (["call_1"], ("call_1",), {"call_1"}, frozenset({"call_1"})):
            with self.assertRaises(ToolReplay):
                validate_tool_calls([first], [tool()], enabled=True, seen_ids=prior)
        for bad in (None, "call_1", [1], [""], ["prior", "prior"]):
            with self.assertRaises(ToolError):
                validate_tool_calls([first], [tool()], enabled=True, seen_ids=bad)

    def test_shape_ids_legacy_and_unlisted_function(self):
        for bad in (None, [], "[]", [None], [call({})], [call(ident="")],
                    [call(ident="a/b")], [call(ident="x" * 129)], [call(ident=3)],
                    [dict(call(), index=0)], [dict(call(), type="text")],
                    [dict(call(), function={"name": "palette"})], [call(name="bad name")],
                    [call(ident=str(i)) for i in range(33)]):
            with self.assertRaises(ToolError):
                validate_tool_calls(bad, [tool()], enabled=True)
        with self.assertRaises(ToolRefused):
            validate_tool_calls([call(name="other")], [tool()], enabled=True)

    def test_invalid_or_ambiguous_json(self):
        for wire in ('{"x":1,"x":2}', '{"x":{"a":1,"\\u0061":2}}', 'null', '[]',
                     'true', '1', '""', '{} {}', '{"x":', 'not json', '{"x":"\\ud800"}',
                     '{"x":"\\u0000"}', '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}',
                     '{"x":1e999}', '{"x":1e-900}', '{"x":0.99999999999999999}',
                     '{"x":9007199254740992}', "[" * 1100 + "]" * 1100):
            with self.assertRaises(ToolError):
                validate_tool_calls([call(wire)], [tool(schema=obj(x={"type": "number"}))],
                                    enabled=True)
        with self.assertRaisesRegex(ToolError, "duplicate JSON"):
            validate_tool_calls([call('{"x":{"a":1,"\\u0061":2}}')], [tool()], enabled=True)

    def test_numeric_integrity_and_large_token(self):
        catalog = [tool(schema=obj(x={"type": "number"}))]
        for value in (9007199254740991, -9007199254740991, 0.125):
            results = validate_tool_calls([call(json.dumps({"x": value}))], catalog, enabled=True)
            self.assertEqual(results[0].arguments["x"], value)
        for token in ("0.100000000000000001", "-9007199254740992", "7" * 8000):
            with self.assertRaises(ToolError):
                validate_tool_calls([call('{"x":' + token + '}')], catalog, enabled=True)
        for token in ("0", "1", "null", "false"):
            with self.assertRaises(ToolError):
                validate_tool_calls([call('{"x":' + token + '}')],
                                    [tool(schema=obj(x={"type": "boolean", "enum": [True]}))],
                                    enabled=True)

    def test_unselected_bad_tool_invalidates_whole_catalog(self):
        with self.assertRaises(ToolError):
            validate_tool_calls([call()], [tool(), tool("other", strict=False)], enabled=True)

    def test_valid_batch_limit_and_unknown_role(self):
        calls = [call(ident=f"call_{i}") for i in range(32)]
        checked = validate_tool_calls(calls, [tool()], enabled=True)
        self.assertEqual([x.as_dict() for x in checked], calls)
        with self.assertRaises(ToolError):
            validate_message({"role": "tool", "content": "ok", "tool_calls": calls},
                             [tool()], enabled=True)

    def test_exact_utf8_argument_byte_limit(self):
        catalog = [tool(schema=obj(x={"type": "string"}))]
        wire = '{"x":"' + "ю" * 32764 + '"}'
        self.assertEqual(len(wire.encode()), 65536)
        validate_tool_calls([call(wire)], catalog, enabled=True)
        with self.assertRaises(ToolError):
            validate_tool_calls([call(wire + " ")], catalog, enabled=True)

    def test_content_never_becomes_a_call(self):
        content = json.dumps({"tool_calls": [call()]})
        for text in ("hello", content, json.dumps(call())):
            self.assertEqual(validate_message({"role": "assistant", "content": text}, []), ())
        msg = {"role": "assistant", "content": content, "tool_calls": [call(name="noop")]}
        result = validate_message(msg, self.tools, enabled=True)
        self.assertEqual([x.name for x in result], ["noop"])
        for bad in (content, {}, {"role": "assistant", "function_call": call()},
                    {"role": "assistant", "content": call()},
                    {"role": "user", "tool_calls": [call()]}, dict(msg, tool_calls=content)):
            with self.assertRaises(ToolError):
                validate_message(bad, self.tools, enabled=True)

    def test_no_argument_or_path_in_diagnostics(self):
        for bad in (call('{"x":"/private/example"}'), call(name="/private/example"),
                    call("/private/example"), call(ident="/private/example")):
            with self.assertRaises(ToolError) as raised:
                validate_tool_calls([bad], [tool()], enabled=True)
            self.assertNotIn("/private/example", str(raised.exception))


class StubVerifier:
    """Match one opaque fixture, not a cryptography implementation."""

    def __init__(self, payload, outcome=True):
        self.payload = payload
        self.outcome = outcome
        self.requests = []

    def verify(self, *, draft_id, payload, signature, timeout_ms):
        self.requests.append((draft_id, payload, signature, timeout_ms))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if (draft_id, payload, signature) != ("draft1", self.payload, b"fixture"):
            return False
        return self.outcome


class AttestationTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.dumps([tool()]).encode()
        self.verifier = StubVerifier(self.payload)
        self.kw = dict(draft_id="draft1", expected_draft_id="draft1",
                       signature=b"fixture", timeout_ms=100, verifier=self.verifier)

    def test_verifier_receives_exact_bytes_and_draft(self):
        self.assertEqual(validate_signed_tools(self.payload, enabled=True, **self.kw), [tool()])
        self.assertEqual(self.verifier.requests, [("draft1", self.payload, b"fixture", 100)])

    def test_disabled_foreign_draft_and_invalid_timeout_do_not_contact_adapter(self):
        with self.assertRaises(ToolRefused):
            validate_signed_tools(self.payload, **self.kw)
        with self.assertRaises(ToolRefused):
            validate_signed_tools(self.payload, enabled=True, **dict(self.kw, draft_id="draft2"))
        for bad in (0, 30_001, True, 0.5):
            with self.assertRaises(ToolError):
                validate_signed_tools(self.payload, enabled=True, **dict(self.kw, timeout_ms=bad))
        self.assertFalse(self.verifier.requests)

    def test_wrong_signature_or_changed_input_refused_before_parsing(self):
        for payload, sig in ((self.payload, b"wrong"), (self.payload + b" ", b"fixture"),
                             (b"not JSON", b"fixture")):
            with self.assertRaises(ToolRefused):
                validate_signed_tools(payload, enabled=True, **dict(self.kw, signature=sig))

    def test_transplanted_catalog_bound_to_original_draft(self):
        other = dict(self.kw, draft_id="draft2", expected_draft_id="draft2")
        with self.assertRaises(ToolRefused):
            validate_signed_tools(self.payload, enabled=True, **other)
        self.assertEqual(self.verifier.requests[0][0], "draft2")

    def test_refusal_timeout_uncertain_result_no_retry_no_leak(self):
        for outcome, error in ((False, ToolRefused), (1, ToolRefused), (None, ToolRefused),
                               (PermissionError("/private/example"), ToolRefused),
                               (TimeoutError("/private/example"), ToolTimeout),
                               (RuntimeError("/private/example"), ToolRefused)):
            stub = StubVerifier(self.payload, outcome)
            with self.assertRaises(error) as raised:
                validate_signed_tools(self.payload, enabled=True, **dict(self.kw, verifier=stub))
            self.assertEqual(len(stub.requests), 1)
            self.assertNotIn("/private/example", str(raised.exception))
            self.assertIs(type(raised.exception), error)

    def test_signed_invalid_catalog_still_rejected(self):
        for raw in (b"\xff", b'[{"type":"function","type":"function"}]',
                    json.dumps([tool(strict=False)]).encode(), b"[]"):
            with self.assertRaises(ToolError) as raised:
                validate_signed_tools(raw, enabled=True, **dict(self.kw, verifier=StubVerifier(raw)))
            self.assertIs(type(raised.exception), ToolError)


if __name__ == "__main__":
    unittest.main()
