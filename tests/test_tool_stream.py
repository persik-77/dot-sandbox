"""A050: in-memory envelopes only. No transport, tool registry or credentials."""

from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, patch

from autopilot.tool_stream import (
    StreamError, StreamFrame, StreamRefused, StreamTimeout, assemble_tool_calls,
)


RESPONSE = "chatcmpl-demo"
DONE = "[DONE]"


def start(index=0, call_id="call_A", name="echo", text="{}"):
    return {"index": index, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": text}}


def part(index, text):
    return {"index": index, "function": {"arguments": text}}


def chunk(*rows, finish=None, **extra):
    delta = {"tool_calls": list(rows)} if rows else {}
    delta.update(extra)
    return json.dumps({"id": RESPONSE, "object": "chat.completion.chunk",
                       "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


END = chunk(finish="tool_calls")
USAGE = json.dumps({"id": RESPONSE, "choices": [], "usage": {"total_tokens": 17}})
NORMAL = (chunk(start()), END, DONE)


class FakeAdapter:
    """An allowlisted fixture transcript stands in for host proof verification."""

    def __init__(self, *payloads):
        self.approved = tuple(StreamFrame(i, s, f"fixture-{i}".encode())
                              for i, s in enumerate(payloads))
        self.frames = list(self.approved)
        self.draft_owner = "ours"
        self.reads = 0
        self.verifications = []

    def read(self):
        self.reads += 1
        return self.frames.pop(0) if self.frames else None

    def verify(self, response_id, frame):
        self.verifications.append(frame.sequence)
        return (self.draft_owner == "ours" and response_id == RESPONSE
                and frame == self.approved[frame.sequence])


def assemble(adapter, **options):
    return assemble_tool_calls(adapter, **({"response_id": RESPONSE} | options))


def collect(*payloads, **options):
    return assemble(FakeAdapter(*payloads), **options)


class AssemblyTests(unittest.TestCase):
    def rejected(self, *payloads, **options):
        with self.assertRaises(StreamError):
            collect(*payloads, **options)

    def test_interleaved_sorted_calls_and_exact_text(self):
        adapter = FakeAdapter(
            chunk(role="assistant", content=None),
            chunk(start(1, "call_B", "second", '{"x":'), start(text='  {"s":"')),
            chunk(part(0, "а"), part(1, "1.25e+2}")),
            chunk(part(0, 'а"}\n'), finish="tool_calls"), USAGE, DONE)
        self.assertEqual(assemble(adapter), (
            {"id": "call_A", "type": "function",
             "function": {"name": "echo", "arguments": '  {"s":"аа"}\n'}},
            {"id": "call_B", "type": "function",
             "function": {"name": "second", "arguments": '{"x":1.25e+2}'}},
        ))
        self.assertEqual(adapter.verifications, list(range(6)))
        self.assertEqual(adapter.reads, 7)

    def test_every_split_inside_unicode_escapes_numbers_and_quotes(self):
        raw = r'{"s":"\\ \" \ud83c\udf89 你好","more":[false,-5.01e-2,null,{}]}'
        for point in range(len(raw) + 1):
            with self.subTest(point=point):
                row = part(0, raw[point:]) | {"id": None, "type": None}
                row["function"]["name"] = None
                calls = collect(chunk(start(text=raw[:point])), chunk(row), END, DONE)
                self.assertEqual(calls[0]["function"]["arguments"], raw)

    def test_metadata_can_precede_argument_fragments(self):
        first = start()
        del first["function"]["arguments"]
        last = start(text="}")
        self.assertEqual(collect(chunk(first), chunk(part(0, "{")), chunk(last), END, DONE),
                         collect(*NORMAL))

    def test_no_evaluation_or_text_to_call_conversion(self):
        raw = json.dumps({"text": "echo('hello')", "tool_calls": [start()]})
        with patch("builtins.eval", side_effect=AssertionError), \
                patch("builtins.exec", side_effect=AssertionError):
            calls = collect(chunk(start(text=raw)), END, DONE)
            self.assertEqual(calls[0]["function"]["arguments"], raw)
            self.rejected(chunk(content=raw), END, DONE)
            self.rejected(chunk(start(), content=raw), END, DONE)

    def test_every_truncated_prefix_fails_even_after_complete_json(self):
        data = (chunk(start(text="{")), chunk(part(0, "}")), END, USAGE, DONE)
        for end in range(len(data)):
            with self.subTest(end=end):
                self.rejected(*data[:end])

    def test_wrong_finish_empty_response_duplicate_and_trailing(self):
        for bad in ((END, DONE), (DONE,), (chunk(start()), DONE), (*NORMAL, DONE),
                    (*NORMAL, chunk(start())), (chunk(start()), END, END, DONE),
                    (chunk(start()), END, USAGE, USAGE, DONE),
                    (chunk(start()), END, chunk(part(0, " ")), DONE),
                    (chunk(start()), END, "[DONE]\n"), (USAGE, *NORMAL)):
            with self.subTest(bad=bad):
                self.rejected(*bad)
        for reason in ("stop", "length", "content_filter", "function_call", False, {}):
            with self.subTest(reason=reason):
                self.rejected(chunk(start(), finish=reason), END, DONE)

    def test_bad_arguments_in_one_call_reject_the_whole_batch(self):
        for raw in ("", " ", "{", '{"n":', "[]", "true", "42", "null", '"{}"', "{}{}",
                    "{} trailing", '{"a":1,"a":2}', r'{"a":{"x":1,"\u0078":2}}',
                    '{"n":NaN}', '{"n":Infinity}', '{"n":-Infinity}', '{"n":1e9999}',
                    r'{"bad":"\ud800"}', r'{"\udfff":1}', '{"n":' + "9"*257 + "}",
                    '{"a":' + "["*65 + "]"*65 + "}",
                    '{"a":' + "["*1800 + "]"*1800 + "}"):
            with self.subTest(raw=raw):
                self.rejected(chunk(start(), start(1, "call_B", text=raw)), END, DONE)

    def test_missing_or_changed_identity(self):
        for field in ("index", "id", "type", "function"):
            row = start()
            del row[field]
            with self.subTest(missing=field):
                self.rejected(chunk(row), END, DONE)
        for row in (part(0, "{}"), start(call_id=""), start(call_id=2),
                    start(call_id="has space"), start(call_id="a"*129), start(name=""),
                    start(name="bad.name"), start(name="a"*65), start(name=5),
                    start() | {"type": "custom"}, start() | {"other": True}):
            with self.subTest(row=row):
                self.rejected(chunk(row), END, DONE)
        for row in (start(call_id="call_B", text="}"), start(name="other", text="}"),
                    part(0, "}") | {"type": "custom"}, part(0, None),
                    {"index": 0, "function": {"arguments": "}", "extra": 0}}):
            with self.subTest(continuation=row):
                self.rejected(chunk(start(text="{")), chunk(row), END, DONE)

    def test_gaps_duplicates_index_types_and_cross_call_reuse(self):
        for index in (-1, 0.0, False, None, "0", 1, 32):
            with self.subTest(index=index):
                self.rejected(chunk(start(index)), END, DONE)
        self.rejected(chunk(start(), start(1)), END, DONE)
        self.rejected(chunk(start(text="{"), part(0, "}")), END, DONE)
        self.rejected(chunk(start()), chunk(start(1)), END, DONE)
        self.rejected(chunk(start()), chunk(start()), END, DONE)

    def test_interleaving_does_not_change_results_or_share_call_state(self):
        from itertools import combinations

        left = [start(text='{"n":'), part(0, "4"), part(0, "2}")]
        right = [start(1, "call_B", text='{"n":'), part(1, "3"), part(1, "1}")]
        for positions in combinations(range(6), 3):
            streams = (iter(left), iter(right))
            events = [chunk(next(streams[int(i not in positions)])) for i in range(6)]
            with self.subTest(left_positions=positions):
                calls = collect(*events, END, DONE)
                self.assertEqual([x["function"]["arguments"] for x in calls],
                                 ['{"n":42}', '{"n":31}'])
                calls[0]["function"]["name"] = "modified"
                self.assertEqual(collect(*events, END, DONE)[0]["function"]["name"], "echo")

    def test_sequence_gap_or_replay_even_when_joined_json_would_be_valid(self):
        frames = (chunk(start(text='{"n":1')), chunk(part(0, "2")), chunk(part(0, "3}")),
                  END, DONE)
        self.assertEqual(collect(*frames)[0]["function"]["arguments"], '{"n":123}')
        for order in ((0, 2, 3, 4), (0, 1, 1, 2, 3, 4)):
            with self.subTest(order=order):
                adapter = FakeAdapter(*frames)
                adapter.frames = [adapter.frames[i] for i in order]
                with self.assertRaises(StreamError):
                    assemble(adapter)

    def test_prior_reservation_blocks_replay_across_streams(self):
        prior = tuple(row["id"] for row in collect(*NORMAL))
        self.rejected(*NORMAL, previous_ids=prior)
        self.assertEqual(collect(*NORMAL, previous_ids=("call_B",)), collect(*NORMAL))

    def test_malformed_envelopes_do_not_become_success(self):
        ok = json.loads(NORMAL[0])
        choice = ok["choices"][0]
        for data in ("{}", "[]", "{", "\ud800", r'{"id":1,"id":2}',
                     NORMAL[0].replace('"index": 0', '"index": 1, "index": 0'),
                     json.dumps(ok | {"id": "foreign"}), json.dumps(ok | {"error": {}}),
                     json.dumps(ok | {"object": "other"}), json.dumps(ok | {"choices": None}),
                     json.dumps(ok | {"choices": [choice, choice]})):
            with self.subTest(data=data):
                self.rejected(data, END, DONE)
        for override in ({"index": True}, {"index": 1}, {"delta": None}, {"delta": {}},
                         {"delta": {"role": "user"}}, {"delta": {"function_call": {}}},
                         {"delta": {"tool_calls": {}}}, {"delta": {"tool_calls": [None]}}):
            self.rejected(json.dumps(ok | {"choices": [choice | override]}), END, DONE)
        for value in (1, True, {}, []):
            self.rejected(chunk(start(text=value)), END, DONE)

    def test_byte_budget_is_utf8_and_shared_across_calls(self):
        raw = '{"x":"🎉"}'
        rows = (chunk(start(text=raw), start(1, "call_B")), END, DONE)
        size = len(raw.encode()) + 2
        self.assertEqual(len(collect(*rows, max_argument_bytes=size)), 2)
        self.rejected(*rows, max_argument_bytes=size - 1)
        self.rejected(*rows, max_calls=1)
        self.rejected(chunk(start(text="{")), chunk(part(0, "}")), END, DONE,
                      max_argument_bytes=1)

    def test_frame_and_wire_bounds(self):
        self.assertTrue(collect(*NORMAL, max_frames=3))
        self.rejected(*NORMAL, max_frames=2)
        self.rejected(" " * (8 * 1024 * 1024) + NORMAL[0], END, DONE)

    def test_bad_coordinator_inputs_fail_before_reading(self):
        for options in ({"response_id": None}, {"response_id": "/other"},
                        {"max_calls": True}, {"max_frames": 0}, {"max_argument_bytes": -1},
                        {"max_calls": 129}, {"max_frames": 16385},
                        {"max_argument_bytes": 1048577}, {"previous_ids": ["call_A"]},
                        {"previous_ids": ("a", "a")}, {"previous_ids": ("",)}):
            with self.subTest(options=options):
                adapter = FakeAdapter(*NORMAL)
                with self.assertRaises(StreamError):
                    assemble(adapter, **options)
                self.assertEqual(adapter.reads, 0)


class AdapterControls(unittest.TestCase):
    def test_explicit_refusal_midstream_discards_calls(self):
        with self.assertRaises(StreamRefused):
            collect(chunk(start()), chunk(refusal="not allowed"), END, DONE)

    def test_timeout_and_host_error_never_retry_or_leak_details(self):
        for exc, expected in ((TimeoutError, StreamTimeout), (PermissionError, StreamRefused),
                              (OSError, StreamError)):
            with self.subTest(exc=exc):
                adapter = FakeAdapter(*NORMAL)
                adapter.read = Mock(side_effect=[adapter.frames[0], exc("/private/fake")])
                with self.assertRaises(expected) as result:
                    assemble(adapter)
                self.assertIs(type(result.exception), expected)
                self.assertIsNone(result.exception.__context__)
                self.assertNotIn("/private", str(result.exception))
                self.assertEqual(adapter.read.call_count, 2)

    def test_verifier_timeout_at_terminal_is_not_a_success(self):
        adapter = FakeAdapter(*NORMAL)
        adapter.verify = Mock(side_effect=[True, True, TimeoutError("private")])
        with self.assertRaises(StreamTimeout):
            assemble(adapter)
        self.assertEqual(adapter.reads, 3)

    def test_wrong_signature_and_signed_payload_substitution(self):
        for index, change in ((0, {"proof": b"wrong"}), (2, {"proof": b"wrong"}),
                              (0, {"data": chunk(start(name="other"))})):
            with self.subTest(index=index, change=change):
                adapter = FakeAdapter(*NORMAL)
                adapter.frames[index] = replace(adapter.frames[index], **change)
                with self.assertRaises(StreamRefused):
                    assemble(adapter)
                self.assertEqual(adapter.reads, index + 1)

    def test_foreign_draft_and_non_boolean_acceptance(self):
        adapter = FakeAdapter(*NORMAL)
        adapter.draft_owner = "theirs"
        with self.assertRaises(StreamRefused):
            assemble(adapter)
        self.assertEqual(adapter.reads, 1)
        for value in (1, "yes", None, False):
            adapter = FakeAdapter(*NORMAL)
            adapter.verify = Mock(return_value=value)
            with self.assertRaises(StreamRefused):
                assemble(adapter)

    def test_missing_repeated_or_malformed_frame(self):
        for sequence in ((0, 0, 1, 2), (0, 2), (1, 0, 2)):
            adapter = FakeAdapter(*NORMAL)
            adapter.frames = [adapter.frames[i] for i in sequence]
            with self.assertRaises(StreamError):
                assemble(adapter)
        for change in ({"sequence": False}, {"data": b"{}"}, {"proof": b""},
                       {"proof": b"x"*4097}, {"proof": "x"}):
            adapter = FakeAdapter(*NORMAL)
            adapter.frames[0] = replace(adapter.frames[0], **change)
            with self.assertRaises(StreamError):
                assemble(adapter)
            self.assertEqual(adapter.verifications, [])

    def test_sensitive_data_not_exposed_in_errors_or_frame_repr(self):
        frame = StreamFrame(0, "/private/arguments", b"secret-fixture")
        self.assertNotIn("private", repr(frame))
        self.assertNotIn("secret", repr(frame))
        for payload in (chunk(start(text="/private/arguments")), "/private/raw",
                        "/private/raw\ud800"):
            with self.assertRaises(StreamError) as error:
                collect(payload, END, DONE)
            self.assertNotIn("private", str(error.exception))
            self.assertIsNone(error.exception.__context__)


if __name__ == "__main__":
    unittest.main()
