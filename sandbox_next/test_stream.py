"""Offline receiver, policy and wire tests; no transport, browser, or model is contacted."""
import asyncio
import hashlib
import json
import unittest
from dataclasses import replace

from sandbox_next.stream import Arrival, Binding, Frame, Rejected, Relay


class FixturePort:
    def __init__(self):
        self.now = 10
        self.allowed = True
        self.records = []
        self.arrival = None
        self.before_write = None

    def current(self, binding):
        return self.allowed

    def monotonic_ns(self):
        return self.now

    async def write(self, binding, serial, data):
        if self.before_write:
            await self.before_write(binding, serial, data)
        if self.allowed is not True:
            raise Rejected("withdrawn")
        self.records.append(data)

    def first_arrival(self, binding, serial, wire_sha256):
        return self.arrival


def parse(records):
    all_events = []
    for event in b"".join(records).split(b"\n\n"):
        if event:
            assert event.startswith(b"data: ")
            raw = event[6:]
            all_events.append("[DONE]" if raw == b"[DONE]" else json.loads(raw))
    return all_events


def deltas(records):
    return [e["choices"][0]["delta"]["content"] for e in parse(records)
            if isinstance(e, dict) and "content" in e["choices"][0]["delta"]]


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Binding("owner", "actor", "project", "task", "rev", "relay", "output",
                             "req-1", "turn-1", "tab-7", "parent-dom")
        self.p = FixturePort()
        self.r = Relay(self.scope, self.p, model_alias="requested-alias", created=12)

    def frame(self, i, t, text, final=False):
        return Frame(self.scope, i, t, final, text)

    def receipt(self, at):
        return Arrival(self.scope, 1, hashlib.sha256(self.p.records[0]).hexdigest(), at)

    async def test_real_consumer_before_terminal_observed_in_fixture(self):
        # The producer cannot generate the terminal until a different coroutine has
        # received and parsed the first SSE record. A writer timestamp is not used.
        channel = asyncio.Queue()
        saw = asyncio.Event()
        async def publish(b, i, data):
            await channel.put((b, i, data))
        async def receiver():
            b, i, data = await channel.get()
            self.assertEqual(deltas([data]), ["α"])
            self.p.arrival = Arrival(b, i, hashlib.sha256(data).hexdigest(), self.p.now)
            saw.set()
        self.p.before_write = publish
        task = asyncio.create_task(receiver())
        await self.r.ingest(self.frame(1, 9, "α"))
        await asyncio.wait_for(saw.wait(), timeout=1)
        await task
        self.p.now = 20
        e = await self.r.ingest(self.frame(2, 20, "αβ", True))
        self.assertEqual(e.source_mode, "observed-growth")
        self.assertIs(e.receiver_before_terminal, True)
        self.assertIs(e.write_ack_before_terminal, True)
        self.assertEqual(e.direct_helper_stream, "unverified")
        self.assertEqual(deltas(self.p.records), ["α", "β"])
        self.assertEqual(parse(self.p.records)[-1], "[DONE]")

    async def test_final_only_one_unsplit_delta(self):
        result = await self.r.ingest(self.frame(1, 10, "line 1\nline 2🎈", True))
        self.assertEqual(deltas(self.p.records), ["line 1\nline 2🎈"])
        self.assertEqual(result.content_events, 1)
        self.assertEqual(result.source_mode, "final-only")
        self.assertIsNone(result.receiver_before_terminal)
        self.assertIsNone(result.first_prefix_ns)
        self.assertFalse(result.write_ack_before_terminal)
        e = parse(self.p.records)
        self.assertEqual(e[0]["id"], "chatcmpl-req-1")
        self.assertEqual(e[0]["choices"][0]["delta"]["role"], "assistant")
        self.assertEqual(e[-2]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(self.r.state, "complete")

    async def test_unicode_exact_without_normalizing_or_trimming(self):
        parts = [" ", "e", "\u0301", "\x00\n", "\u2028", "🧑\u200d💻"]
        for i in range(len(parts)):
            self.p.now += 1
            joined = "".join(parts[:i + 1])
            e = await self.r.ingest(self.frame(i + 1, self.p.now, joined, i == 5))
        self.assertEqual(deltas(self.p.records), parts)
        self.assertEqual(e.final_utf8_sha256, hashlib.sha256("".join(parts).encode()).hexdigest())

    async def test_duplicates_and_empty_prefix_no_content(self):
        await self.r.ingest(self.frame(1, 1, ""))
        self.assertEqual(self.p.records, [])
        await self.r.ingest(self.frame(2, 2, "yes"))
        await self.r.ingest(self.frame(3, 3, "yes"))
        e = await self.r.ingest(self.frame(4, 4, "yes", True))
        self.assertEqual(deltas(self.p.records), ["yes"])
        self.assertEqual(e.source_mode, "full-text-before-terminal")
        self.assertIsNone(e.receiver_before_terminal)

    async def test_slow_consumer_never_promoted_to_early_arrival(self):
        self.p.now = 60
        await self.r.ingest(self.frame(1, 2, "a"))
        self.p.arrival = self.receipt(60)
        e = await self.r.ingest(self.frame(2, 5, "abc", True))
        self.assertEqual(e.source_mode, "observed-growth")
        self.assertFalse(e.write_ack_before_terminal)
        self.assertIs(e.receiver_before_terminal, False)

    async def test_timestamp_tie_not_strictly_early(self):
        await self.r.ingest(self.frame(1, 10, "x"))
        self.p.arrival = self.receipt(10)
        e = await self.r.ingest(self.frame(2, 10, "xy", True))
        self.assertEqual(e.source_mode, "prefix-time-unresolved")
        self.assertIs(e.receiver_before_terminal, False)

    async def test_controlled_host_without_receive_witness(self):
        await self.r.ingest(self.frame(1, 2, "x"))
        self.p.now = 20
        e = await self.r.ingest(self.frame(2, 20, "xy", True))
        self.assertIs(e.receiver_before_terminal, None)
        self.assertIs(e.write_ack_before_terminal, True)

    async def test_stale_frame_identity_all_fields(self):
        for field in self.scope.__dataclass_fields__:
            r = Relay(self.scope, self.p, model_alias="model", created=1)
            bad = replace(self.frame(1, 1, "secret"), binding=replace(self.scope, **{field:"different"}))
            with self.subTest(field=field), self.assertRaises(Rejected):
                await r.ingest(bad)
            self.assertEqual(r.state, "aborted")
        self.assertFalse(self.p.records)

    async def test_repeat_and_skipped_sequence(self):
        for next_index in (1, 3, True, 2.0):
            r = Relay(self.scope, self.p, model_alias="model", created=1)
            await r.ingest(self.frame(1, 1, "a"))
            with self.subTest(next_index=next_index), self.assertRaises(Rejected):
                await r.ingest(self.frame(next_index, 2, "ab", True))

    async def test_invalid_unicode_in_terminal_never_finishes(self):
        await self.r.ingest(self.frame(1, 1, "a"))
        with self.assertRaisesRegex(Rejected, "unicode"):
            await self.r.ingest(self.frame(2, 2, "a\ud800", True))
        self.assertEqual(deltas(self.p.records), ["a"])
        self.assertNotIn("[DONE]", parse(self.p.records))

    async def test_rewritten_prefix_never_finishes(self):
        await self.r.ingest(self.frame(1, 2, "apple"))
        with self.assertRaisesRegex(Rejected, "non-monotonic"):
            await self.r.ingest(self.frame(2, 3, "apricot", True))
        self.assertEqual(self.r.state, "aborted")
        self.assertNotIn("[DONE]", parse(self.p.records))

    async def test_no_terminal_after_abort(self):
        await self.r.ingest(self.frame(1, 1, "a"))
        self.r.abort()
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(2, 2, "ab", True))
        self.assertNotIn("[DONE]", parse(self.p.records))

    async def test_revocation_prevents_exposure(self):
        self.p.allowed = False
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(1, 2, "not sent", True))
        self.assertFalse(self.p.records)

    async def test_cancelled_io_not_resubmitted(self):
        async def cancel(*args):
            raise asyncio.CancelledError
        self.p.before_write = cancel
        with self.assertRaises(asyncio.CancelledError):
            await self.r.ingest(self.frame(1, 2, "ab", True))
        self.p.before_write = None
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(1, 2, "ab", True))
        self.assertEqual(self.r.state, "aborted")

    async def test_ambiguous_partial_sink_failure(self):
        async def broken(b, i, data):
            self.p.records.append(data)
            raise OSError("fixture: outcome unknown")
        self.p.before_write = broken
        with self.assertRaises(OSError):
            await self.r.ingest(self.frame(1, 1, "x", True))
        self.p.before_write = None
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(1, 1, "x", True))
        self.assertEqual(deltas(self.p.records), ["x"])
        self.assertNotIn("[DONE]", parse(self.p.records))

    async def test_malformed_receive_witness_aborts_without_stop(self):
        for field, value in (("binding", replace(self.scope, turn="old")),
                             ("serial", 3), ("serial", True), ("received_ns", 1),
                             ("received_ns", 999), ("wire_sha256", "0"*64)):
            self.p.now = 10
            self.p.records.clear()
            r = Relay(self.scope, self.p, model_alias="m", created=0)
            await r.ingest(self.frame(1, 1, "x"))
            self.p.arrival = replace(self.receipt(10), **{field:value})
            with self.subTest(field=field, value=value), self.assertRaises(Rejected):
                await r.ingest(self.frame(2, 10, "x", True))
            self.assertNotIn("[DONE]", parse(self.p.records))

    async def test_empty_terminal_is_not_valid_completion(self):
        with self.assertRaisesRegex(Rejected, "empty-final"):
            await self.r.ingest(self.frame(1, 0, "", True))
        self.assertFalse(self.p.records)

    async def test_terminal_is_irreversible(self):
        await self.r.ingest(self.frame(1, 4, "x", True))
        before = list(self.p.records)
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(2, 5, "xx", True))
        self.assertEqual(self.p.records, before)
        self.assertEqual(self.r.state, "complete")

    async def test_invalid_snapshot_shapes_and_times(self):
        for bad in (self.frame(1, 11, "a"), self.frame(1, -1, "a"),
                    self.frame(1, False, "a"), self.frame(1, 0, b"a"),
                    self.frame(1, 0, "a", 1), self.frame(1, 0, "🎈" * 262145)):
            r = Relay(self.scope, self.p, model_alias="m", created=1)
            with self.assertRaises(Rejected):
                await r.ingest(bad)
        self.assertFalse(self.p.records)

    async def test_regressing_clock_or_capture_aborts(self):
        await self.r.ingest(self.frame(1, 5, "a"))
        with self.assertRaises(Rejected):
            await self.r.ingest(self.frame(2, 4, "ab", True))
        r = Relay(self.scope, self.p, model_alias="m", created=0)
        await r.ingest(self.frame(1, 2, "a"))
        self.p.now = 9
        with self.assertRaises(Rejected):
            await r.ingest(self.frame(2, 3, "ab", True))

    def test_bad_metadata_denied(self):
        for b, alias, timestamp in ((replace(self.scope, request="bad\nid"), "m", 1),
                                    (self.scope, "m\n", 1), (self.scope, "m", True),
                                    (replace(self.scope, path=""), "m", 1)):
            with self.assertRaises(Rejected):
                Relay(b, self.p, model_alias=alias, created=timestamp)

    async def test_concurrent_reader_fails_closed(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def wait(*args):
            entered.set()
            await release.wait()
        self.p.before_write = wait
        first = asyncio.create_task(self.r.ingest(self.frame(1, 1, "a")))
        await asyncio.wait_for(entered.wait(), timeout=1)
        try:
            with self.assertRaisesRegex(Rejected, "concurrent-feed"):
                await self.r.ingest(self.frame(2, 2, "ab", True))
        finally:
            release.set()
        with self.assertRaises(Rejected):
            await first
        self.assertNotIn("[DONE]", parse(self.p.records))


if __name__ == "__main__":
    unittest.main()
