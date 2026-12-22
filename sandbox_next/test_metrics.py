"""Offline synthetic contract tests: no probes, processes, files or live adapters."""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import unittest

from sandbox_next.metrics import MetricsDenied, Monitor, Observation, Snapshot, main


def canon(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def grant(task="task-private", expires=1000):
    return dict(owner="owner-private", actor="actor-private", project="project-private",
                task=task, revision=4, expires=expires,
                operations=["metrics.record", "metrics.read"], paths=["metrics/task"])


def req(g, op):
    return dict(((k, g[k]) for k in ("owner", "actor", "project", "task", "revision")),
                operation=op, path="metrics/task")


def sample(serial=1, **change):
    return replace(Snapshot(serial, 100, 50, 80, 90, 2, 20, 7,
                            "running", 1, 4, None), **change)


class Fake:
    """Synthetic authority, not an integration or authentication implementation."""
    def __init__(self):
        self.approved = set()
        self.now = 100
        self.end = None
        self.serial_clock = 0
        self.row = sample()
        self.observed = 0
        self.wrong_task = False
        self.wrong_observation = False
        self.fail_exit = False
        self.revoked = False
        self.during_read = None

    @contextmanager
    def hold(self, wire):
        data = json.loads(wire)
        if self.revoked or canon(data["grant"]) not in self.approved:
            raise RuntimeError("PRIVATE_DIAGNOSTIC")
        self.scope_sha256 = "0"*64 if self.wrong_task else sha256(wire).hexdigest()
        self.serial_clock = 0
        yield self
        if self.fail_exit:
            raise RuntimeError("PRIVATE_DIAGNOSTIC")

    def utc(self):
        self.serial_clock += 1
        return self.now if self.serial_clock == 1 or self.end is None else self.end

    def observe(self):
        self.observed += 1
        if self.during_read is not None:
            self.during_read()
        return Observation("0"*64 if self.wrong_observation else self.scope_sha256, self.row)


class TestMetrics(unittest.TestCase):
    def setUp(self):
        self.g = grant()
        self.a = Fake()
        self.a.approved.add(canon(self.g))
        self.m = Monitor(enabled=True, authority=self.a, samples=2, tasks=2,
                         retention_s=20, max_age_s=3)

    def put(self, g=None):
        g = self.g if g is None else g
        return self.m.record(g, req(g, "metrics.record"))

    def get(self, g=None):
        g = self.g if g is None else g
        return self.m.history(g, req(g, "metrics.read"))

    def register(self, **kw):
        g = grant(**kw)
        self.a.approved.add(canon(g))
        return g

    def test_default_and_configuration_bounds(self):
        with self.assertRaises(MetricsDenied):
            Monitor().history(self.g, req(self.g, "metrics.read"))
        for kw in (dict(enabled=1), dict(enabled=True), dict(tasks=True), dict(tasks=129),
                   dict(samples=0), dict(samples=129), dict(retention_s=86401),
                   dict(max_age_s=-1), dict(retention_s=3, max_age_s=3)):
            with self.subTest(kw=kw), self.assertRaises(MetricsDenied):
                Monitor(**kw)

    def test_typed_resource_snapshot_and_empty_vs_zero(self):
        self.assertEqual(self.get(), ())
        self.assertEqual(self.a.observed, 0)
        self.a.row = replace(sample(), phase="queued", steps_done=0, steps_total=None,
                             ahead=0, pids=0, output_bytes=0)
        self.assertIsNone(self.put())
        self.assertEqual(self.get(), (self.a.row,))
        self.assertEqual(self.a.observed, 1)
        self.assertIsNone(self.get()[0].steps_total)

    def test_task_partition_and_read_requires_own_authority(self):
        self.put()
        other = self.register(task="second")
        self.assertEqual(self.get(other), ())
        self.a.revoked = True
        with self.assertRaises(MetricsDenied):
            self.get()
        self.assertEqual(self.a.observed, 1)

    def test_structural_scope_is_not_authorization(self):
        forged = dict(self.g, task="different")
        with self.assertRaisesRegex(MetricsDenied, "^metrics unavailable$"):
            self.put(forged)
        self.assertEqual(self.a.observed, 0)

    def test_malformed_scope_cannot_collect(self):
        r = req(self.g, "metrics.record")
        for g, q in ((dict(self.g, expires=True), r), (dict(self.g, revision=True), r),
                     (dict(self.g, paths=["metrics/../task"]), r),
                     (dict(self.g, paths=["metrics/task"]*65), r),
                     (dict(self.g, operations=["metrics.record"]*2), r),
                     (dict(self.g, paths="metrics/task"), r), (dict(self.g, unknown=3), r),
                     (self.g, dict(r, actor="someone")), (self.g, dict(r, operation="metrics.read")),
                     (self.g, dict(r, path="../metrics/task")), (self.g, dict(r, task="x"*97)),
                     (self.g, {k:v for k,v in r.items() if k != "actor"})):
            with self.subTest(), self.assertRaises(MetricsDenied):
                self.m.record(g, q)
        self.assertEqual(self.a.observed, 0)

    def test_operation_not_in_grant(self):
        g = dict(self.g, operations=["metrics.record"])
        self.a.approved.add(canon(g))
        self.put(g)
        with self.assertRaises(MetricsDenied):
            self.get(g)

    def test_wrong_lease_and_wrong_observation_cannot_record(self):
        self.a.wrong_task = True
        with self.assertRaises(MetricsDenied):
            self.put()
        self.assertEqual(self.a.observed, 0)
        self.a.wrong_task = False
        self.a.wrong_observation = True
        with self.assertRaises(MetricsDenied):
            self.put()
        self.assertEqual(self.get(), ())

    def test_expiry_before_and_during_collection(self):
        g = self.register(expires=100)
        with self.assertRaises(MetricsDenied):
            self.put(g)
        self.assertEqual(self.a.observed, 0)
        g = self.register(expires=101)
        self.a.end = 101
        with self.assertRaises(MetricsDenied):
            self.put(g)
        self.a.end = None
        self.assertEqual(self.get(g), ())

    def test_clock_rollback_and_invalid_clock(self):
        self.put()
        self.a.now = 99
        with self.assertRaises(MetricsDenied):
            self.get()
        self.a.now, self.a.end = 101, 100
        with self.assertRaises(MetricsDenied):
            self.get()
        self.a.now, self.a.end = True, None
        with self.assertRaises(MetricsDenied):
            self.get()

    def test_freshness_uses_time_after_measurement(self):
        self.a.end = 104
        with self.assertRaises(MetricsDenied):
            self.put()
        self.a.end = 103
        self.put()
        self.a.now = 103
        self.a.row = sample(2, utc=104)
        with self.assertRaises(MetricsDenied):
            self.put()

    def test_refuses_untyped_and_unbounded_values(self):
        for bad in ({"cpu_us": 4}, replace(sample(), ram_bytes=True), replace(sample(), cpu_us=-1),
                    replace(sample(), wall_ms=2**63), replace(sample(), disk_bytes=1.5),
                    replace(sample(), pids=-1), replace(sample(), output_bytes=b"private"),
                    replace(sample(), serial=0), replace(sample(), phase="PRIVATE_DIAGNOSTIC"),
                    replace(sample(), steps_total=0), replace(sample(), steps_done=False),
                    replace(sample(), ahead=1), replace(sample(), phase="queued"),
                    replace(sample(), phase="finished")):
            self.a.row = bad
            with self.subTest(), self.assertRaisesRegex(MetricsDenied, "^metrics unavailable$"):
                self.put()
        self.assertEqual(self.get(), ())

    def test_gauge_declines_and_ring_eviction(self):
        for n in (1, 2, 3):
            self.a.row = sample(n, ram_bytes=4-n, disk_bytes=5-n, pids=3-n)
            self.put()
        self.assertEqual(tuple(r.serial for r in self.get()), (2,3))

    def test_monotonic_counters_and_state(self):
        self.put()
        for bad in (sample(), sample(2, cpu_us=49), sample(2, output_bytes=6),
                    sample(2, wall_ms=19), sample(2, steps_done=0),
                    sample(2, phase="queued", steps_done=0), sample(2, steps_total=None),
                    sample(2, utc=99)):
            self.a.row = bad
            with self.subTest(), self.assertRaises(MetricsDenied):
                self.put()
        self.assertEqual(len(self.get()), 1)
        self.a.row = sample(2, steps_done=4, phase="finished")
        self.put()
        self.a.row = sample(3, phase="stopped", steps_done=4)
        with self.assertRaises(MetricsDenied):
            self.put()

    def test_capacity_ttl_and_expiry_reclaim(self):
        self.put()
        two = self.register(task="two", expires=105)
        three = self.register(task="three")
        self.put(two)
        with self.assertRaises(MetricsDenied):
            self.put(three)
        self.assertEqual(len(self.get()), 1)
        self.a.now, self.a.row = 105, sample(1, utc=105)
        self.put(three)
        self.a.now = 119
        self.assertEqual(len(self.get()), 1)
        self.a.now = 120
        self.assertEqual(self.get(), ())
        self.assertEqual(len(self.get(three)), 1)

    def test_context_exit_failure_does_not_publish(self):
        self.a.fail_exit = True
        with self.assertRaisesRegex(MetricsDenied, "^metrics unavailable$"):
            self.put()
        self.a.fail_exit = False
        self.assertEqual(self.get(), ())

    def test_suppressed_context_exception_does_not_publish(self):
        class Suppress(Fake):
            @contextmanager
            def hold(self, wire):
                try:
                    with super().hold(wire) as held:
                        yield held
                except MetricsDenied:
                    return
        a = Suppress()
        a.approved.add(canon(self.g))
        a.wrong_observation = True
        m = Monitor(enabled=True, authority=a)
        with self.assertRaises(MetricsDenied):
            m.record(self.g, req(self.g, "metrics.record"))
        self.assertEqual(m.history(self.g, req(self.g, "metrics.read")), ())

    def test_rows_detached_from_input_and_reader(self):
        self.put()
        object.__setattr__(self.a.row, "pids", 77)
        object.__setattr__(self.get()[0], "pids", 88)
        self.assertEqual(self.get()[0].pids, 2)

    def test_revocation_remains_authoritative_after_new_monitor(self):
        self.put()
        self.a.revoked = True
        m = Monitor(enabled=True, authority=self.a)
        with self.assertRaises(MetricsDenied):
            m.record(self.g, req(self.g, "metrics.record"))
        self.assertEqual(self.a.observed, 1)

    def test_cli_no_task_selection_or_raw_identifiers(self):
        class View:
            def context(inner):
                return self.m, self.g, req(self.g, "metrics.read")
        def run(args, v=View()):
            out, err = StringIO(), StringIO()
            status = main(args, view=v, stdout=out, stderr=err)
            return status, out.getvalue(), err.getvalue()
        self.assertEqual(run(["latest"]), (0, "null\n", ""))
        self.put()
        for args in (["latest"], ["history"]):
            code, out, err = run(args)
            self.assertEqual((code,err), (0,""))
            value = json.loads(out)
            row = value[0] if isinstance(value, list) else value
            self.assertEqual(row["cpu_us"], 50)
            self.assertNotIn("private", out)
            self.assertNotIn("scope_sha256", out)
        for args in (["latest", "owner-private"], ["record"], ["history"]):
            self.assertEqual(run(args, None), (2, "", "metrics unavailable\n"))
        self.a.revoked = True
        self.assertEqual(run(["latest"]), (2, "", "metrics unavailable\n"))
        self.assertIn("fields", json.loads(run(["schema"], None)[1]))

    def test_store_has_no_raw_grant_or_scope_digest(self):
        self.put()
        self.assertTrue(all(type(k) is bytes and len(k) == 32 for k in self.m._streams))
        self.assertNotIn("private", repr(self.m._streams))
        # Neither the raw grant nor a dictionary-guessable public digest is the key.
        self.assertNotIn(sha256(canon(self.g)).digest(), self.m._streams)

    def test_queued_running_terminal_trace(self):
        for r in (sample(1, phase="queued", steps_done=0, steps_total=None, ahead=8),
                  sample(2), sample(3, phase="stopped", steps_done=2)):
            self.a.row = r
            self.put()
        self.assertEqual(self.get()[-1].phase, "stopped")


if __name__ == "__main__":
    unittest.main()
