"""Offline synthetic recorder tests; these timings are not performance evidence."""
import hashlib
import json
import unittest
from dataclasses import replace

from sandbox_next.benchmark import Case, Evidence, Harness, MAX_BYTES, MODES, PATHS, TEMPS


class Ticks:
    def __init__(self):
        self.now = 700

    def __call__(self):
        return self.now


class Store:
    def __init__(self):
        self.data = {}
        self.offline = False

    def lookup(self, key):
        if self.offline:
            raise OSError("private diagnostic never printed")
        return self.data.get(key)


class BenchTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.db = Ticks(), Store()
        self.case = Case.from_fixture({"v": "test🚲"}, "A雪")
        self.opts = dict(run="a"*32, cases=(self.case,), repeats=1, config_sha256="b"*64,
                         evidence=self.db, clock=self.clock)
        self.h = Harness(**self.opts)

    def start(self):
        t = self.h.next_trial
        self.h.begin(t.key)
        return t

    def ack(self, trial, **overrides):
        cold = trial.key.removesuffix(":warm")+":cold" if trial.temperature == "warm" else None
        e = Evidence(trial.key, trial.case.workload_sha256, trial.config_sha256, trial.path,
                     trial.mode, trial.temperature, cold, 280)
        self.db.data[trial.key] = replace(e, **overrides)

    def one(self, duration=5, **overrides):
        t = self.start()
        self.ack(t, **overrides)
        self.clock.now += duration
        self.h.finish(t.key, terminal_only_answer="A雪")

    def test_schedule_balanced_and_rotated(self):
        h = Harness(**{**self.opts, "repeats": 2})
        self.assertEqual(len(h.plan), 48)
        self.assertEqual(len({t.key for t in h.plan}), 48)
        self.assertNotEqual(h.plan[0].mode, h.plan[24].mode)
        self.assertEqual([(t.path,t.mode,t.temperature) for t in h.plan[:24]],
                         [(p,m,c) for p in PATHS for m in MODES for c in TEMPS])

    def test_fixture_canonical_unicode(self):
        a = Case.from_fixture({"b": 1, "a": "水"}, "ok")
        b = Case.from_fixture({"a": "水", "b": 1}, "ok")
        raw = '{"a":"水","b":1}'.encode()
        self.assertEqual(a,b)
        self.assertEqual((a.workload_sha256,a.logical_bytes),(hashlib.sha256(raw).hexdigest(),len(raw)))

    def test_invalid_fixtures(self):
        for v in ({}, {7: 1}, {"value": float("nan")}, {"bad": (1,)}, {"v":"x"*MAX_BYTES}):
            with self.subTest(v=type(v)), self.assertRaises(ValueError):
                Case.from_fixture(v,"ok")
        with self.assertRaises(ValueError):
            Case.from_fixture({"ok":1},"  ")

    def test_bad_configuration(self):
        for kw in (dict(repeats=True),dict(repeats=0),dict(repeats=342),
                   dict(cases=(self.case,self.case)),dict(config_sha256="B"*64),
                   dict(run="raw name"),dict(evidence=None)):
            with self.subTest(kw=tuple(kw)), self.assertRaises(ValueError):
                Harness(**{**self.opts, **kw})

    def test_measures_queue_first_and_complete(self):
        t = self.start()
        self.clock.now += 1
        self.h.queued(t.key)
        self.clock.now += 4
        self.h.dequeued(t.key)
        self.clock.now += 8
        self.h.content(t.key,"A")
        self.clock.now += 3
        self.h.content(t.key,"雪")
        self.ack(t)
        self.clock.now += 10
        self.h.finish(t.key)
        r = self.h.report()["rows"][0]
        self.assertEqual((r["queue_ns"],r["first_content_ns"],r["complete_ns"]),(4,13,26))
        self.assertEqual((r["response_bytes"],r["wire_request_bytes"],r["first_source"]),
                         (4,280,"observed-content"))

    def test_terminal_only_no_queue_evidence(self):
        self.one(7,wire_request_bytes=None)
        r = self.h.report()
        self.assertEqual(r["rows"][0]["first_source"],"terminal-only")
        self.assertEqual((r["rows"][0]["first_content_ns"],r["rows"][0]["complete_ns"]),(7,7))
        for name in ("queue_ns","wire_request_bytes"):
            self.assertEqual(r["cells"][0][name], {"n":0,"p50":None,"p95":None})

    def test_no_guessing_from_whitespace(self):
        case = Case.from_fixture({"v":"x"}, "   a")
        self.h = Harness(**{**self.opts, "cases":(case,)})
        t = self.start()
        self.clock.now += 1
        self.h.content(t.key,"   ")
        self.clock.now += 20
        self.h.content(t.key,"a")
        self.ack(t)
        self.h.finish(t.key)
        self.assertEqual(self.h.report()["rows"][0]["first_content_ns"], 21)

    def test_no_payload_or_text_logging(self):
        self.one()
        report = json.dumps(self.h.report(), ensure_ascii=False)
        self.assertNotIn("A雪",report)
        self.assertNotIn("test🚲",report)

    def test_duplicate_or_stale_not_next(self):
        a,b = self.h.plan[:2]
        with self.assertRaises(ValueError):
            self.h.begin(b.key)
        self.h.begin(a.key)
        for act in (lambda:self.h.content(b.key,"bad"), lambda:self.h.begin(a.key)):
            with self.assertRaises(ValueError):
                act()
        self.h.fail(a.key,"unknown")
        with self.assertRaises(ValueError):
            self.h.begin(a.key)
        with self.assertRaises(ValueError):
            self.h.finish(a.key)

    def test_incomplete_or_duplicate_queue_events(self):
        t = self.start()
        with self.assertRaises(ValueError):
            self.h.dequeued(t.key)
        self.h.queued(t.key)
        with self.assertRaises(ValueError):
            self.h.queued(t.key)
        with self.assertRaises(ValueError):
            self.h.content(t.key,"A")
        self.h.finish(t.key,terminal_only_answer="A雪")
        self.assertEqual(self.h.report()["rows"][0]["status"],"protocol")

    def test_invalid_clock_rejected(self):
        t = self.start()
        for v in (699, -1, True, 1.5):
            self.clock.now = v
            with self.assertRaises(ValueError):
                self.h.content(t.key,"A")
        self.clock.now = 701
        self.h.fail(t.key,"cancelled")

    def test_route_temperature_and_binding_evidence(self):
        for kw in (dict(trial_key="old"), dict(workload_sha256="8"*64),
                   dict(config_sha256="0"*64),dict(actual_path="full-hermes"),
                   dict(actual_mode="manual-astra"), dict(actual_temperature="warm"),
                   dict(wire_request_bytes=True), dict(paired_cold_key="stray")):
            with self.subTest(kw=tuple(kw)):
                self.h = Harness(**self.opts)
                self.one(**kw)
                r = self.h.report()["rows"][0]
                self.assertEqual((r["status"],r["first_content_ns"],r["complete_ns"]),
                                 ("unverified",None,None))

    def test_missing_evidence(self):
        t = self.start()
        self.h.finish(t.key,terminal_only_answer="A雪")
        self.assertEqual(self.h.report()["rows"][0]["status"], "unverified")

    def test_port_error_is_redacted(self):
        self.db.offline = True
        self.one()
        r = self.h.report()
        self.assertEqual(r["rows"][0]["status"],"unverified")
        self.assertNotIn("private diagnostic", str(r))

    def test_no_early_wrong_answer_credit(self):
        t = self.start()
        self.h.content(t.key,"no")
        self.ack(t)
        self.h.finish(t.key)
        r = self.h.report()["rows"][0]
        self.assertEqual((r["first_content_ns"],r["status"]), (None,"wrong-answer"))

    def test_no_mixed_terminal_and_delta(self):
        t = self.start()
        self.h.content(t.key,"A")
        self.ack(t)
        self.h.finish(t.key,terminal_only_answer="A雪")
        self.assertEqual(self.h.report()["rows"][0]["status"],"protocol")

    def test_bad_outputs(self):
        for answer in (b"bytes","x"*(MAX_BYTES+1),chr(0xd800)):
            self.h = Harness(**self.opts)
            t = self.start()
            self.h.finish(t.key,terminal_only_answer=answer)
            self.assertEqual(self.h.report()["rows"][0]["status"],"protocol")

    def test_warm_requires_verified_cold_and_pair_binding(self):
        t = self.start()
        self.h.fail(t.key,"timeout")
        self.one()
        self.assertEqual(self.h.report()["rows"][1]["status"],"unverified")
        self.h = Harness(**self.opts)
        self.one()
        self.one(paired_cold_key="foreign")
        self.assertEqual(self.h.report()["paired"][0]["complete_pairs"],0)

    def test_error_pending_and_quantile_denominators(self):
        t = self.start()
        with self.assertRaises(ValueError):
            self.h.fail(t.key,"unredacted error")
        self.clock.now += 120
        self.h.fail(t.key,"timeout")
        r = self.h.report()
        self.assertEqual((r["planned"],r["recorded"],r["complete"]), (24,1,False))
        self.assertEqual(r["rows"][0]["elapsed_ns"],120)
        self.assertEqual(r["cells"][0]["errors"],{"timeout":1})
        self.assertEqual(r["cells"][0]["complete_ns"], {"n":0,"p50":None,"p95":None})
        self.assertEqual(r["cells"][1]["pending"],1)

    def test_full_matching_and_result_isolation(self):
        for t in self.h.plan:
            duration = (5 if t.path == "raw-dot" else 8) - (1 if t.temperature == "warm" else 0)
            self.one(duration)
        r = self.h.report()
        self.assertTrue(r["complete"])
        self.assertIsNone(self.h.next_trial)
        self.assertEqual(len(r["cells"]),24)
        self.assertEqual([x["warm_minus_cold_first_ns"]["p95"] for x in r["paired"]],[-1]*12)
        self.assertTrue(all(x["first_ns"]["p50"] == 3 for x in r["path_minus_raw"]))
        r["rows"][0]["status"] = "broken"
        self.assertEqual(self.h.report()["rows"][0]["status"],"ok")

    def test_nearest_rank_per_actual_cell_only(self):
        self.h = Harness(**{**self.opts,"repeats":20})
        for t in self.h.plan:
            self.one(t.repeat)
        self.assertEqual(self.h.report()["cells"][0]["complete_ns"],{"n":20,"p50":10,"p95":19})

    def test_unmatched_raw_not_used(self):
        for t in self.h.plan:
            if t.path == "raw-dot" and t.mode == "auto-direct":
                self.start()
                self.h.fail(t.key,"unsupported")
            else:
                self.one()
        r = self.h.report()
        self.assertTrue(r["complete"])
        for d in r["path_minus_raw"]:
            self.assertEqual(d["complete_pairs"], 0 if d["mode"] == "auto-direct" else 1)


if __name__ == "__main__":
    unittest.main()
