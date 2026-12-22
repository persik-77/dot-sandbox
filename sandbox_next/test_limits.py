"""Synthetic host observations only; no processes, sockets or package installation."""
import unittest
from dataclasses import replace

from sandbox_next import limits as L


class Owner:
    def __init__(self, budget, manifest):
        self.budget = budget
        self.manifest = manifest
        self.now = 12
        self.calls = 0
        self.change = lambda n, a: a
        self.allowed = None

    def utc(self):
        return self.now

    def current(self, scope_bytes):
        self.calls += 1
        if scope_bytes != self.allowed:
            raise L.Denied("not-granted")
        a = L.Approval(L.sha(scope_bytes), L.sha(L.SOURCE), L.sha(L.TEST),
                       self.manifest, self.budget)
        return self.change(self.calls, a)


class Synthetic:
    """Independent ledgers for two fixture groups; receipt mutations are test data."""
    def __init__(self):
        self.busy = {501: "unrelated-fixture"}
        self.serial = 9
        self.run_count = 0
        self.reaps = []
        self.quarantined = []
        self.mutate = lambda sample: sample
        self.end = lambda e: e
        self.result = (L.sha(L.FIXTURE) + "\n").encode()
        self.claimed = None
        self.generation = 21
        self.exit_change = lambda r: r

    def claim(self, binding, bundle):
        lease = L.Lease(binding, 502, 710, 902)
        self.busy[lease.group] = binding.nonce
        self.claimed = lease
        self.manifest = L.sha(L.canonical({n: {"sha256": L.sha(v), "size": len(v)}
                                          for n, v in bundle.artifacts}))
        return lease

    def observe(self, lease):
        assert self.busy[lease.group] == lease.binding.nonce
        ran = self.run_count > 0
        self.serial += 1
        values = (18, 4096, 48, 1, 3, 65) if ran else (0,) * 6
        meters = tuple(L.Meter(k, m, lease.group, lease.volume if k == "disk_bytes" else lease.group,
                               cap, value, 0)
                       for k, m, cap, value in zip(L.AXES, L.METERS, lease.binding.budget, values))
        net = L.Network(901, 902, (), (), (), (), 0, 0, 0)
        return self.mutate(L.Observation(lease, "finished" if ran else "ready",
                      self.generation, self.serial, 55 + (3 if ran else 0), lease.group, lease.volume,
                      (lease.group,) if ran else (), 0, 0, 0,
                      (L.sha(L.SOURCE), L.sha(L.TEST), self.manifest), net, meters))

    def run_fixed(self, lease, generation):
        if self.busy[lease.group] != lease.binding.nonce or generation != self.generation:
            raise L.Denied("generation")
        self.run_count += 1
        return self.exit_change(L.FixtureExit(lease, generation, 0, 0, 1, self.result))

    def reap(self, lease):
        if self.busy.get(lease.group) != lease.binding.nonce:
            raise ValueError("foreign lease")
        del self.busy[lease.group]
        self.reaps.append(lease.group)
        return self.end(L.End(lease, 0, 0, 0))

    def quarantine(self, binding):
        self.quarantined.append(binding.nonce)


class TestLimits(unittest.TestCase):
    def setUp(self):
        identity = dict(owner="o", actor="a", project="p", task="t", revision="570b157")
        self.grant = dict(identity, expires=40, operations=[L.OP], paths=[L.PATH])
        self.request = dict(identity, operation=L.OP, path=L.PATH)
        self.budget = dict(zip(L.AXES, (10_000, 65536, 32768, 4, 800, 1024)))
        self.raw = b"synthetic inert locally supplied blob"
        self.name = "example-1-py3-none-any.whl"
        self.blobs = {self.name: self.raw}
        self.pins = {self.name: {"sha256": L.sha(self.raw), "size": len(self.raw)}}
        self.manifest = L.sha(L.canonical(self.pins))
        self.bundle = L.prepare_offline(self.pins, self.blobs, manifest_sha256=self.manifest)
        self.owner = Owner(tuple(self.budget.values()), self.manifest)
        self.owner.allowed = L.scope(self.grant, self.request)
        self.w = Synthetic()

    def invoke(self):
        return L.run_fixture(self.grant, self.request, authority=self.owner,
                             worker=self.w, bundle=self.bundle, budget=self.budget)

    def rejected(self):
        with self.assertRaises(L.Denied):
            self.invoke()
        self.assertEqual(self.w.busy.get(501), "unrelated-fixture")
        self.assertNotIn(501, self.w.reaps)

    def test_exact_result_and_cleanup_no_neighbor_effect(self):
        self.assertEqual(self.invoke(), L.sha(L.FIXTURE))
        self.assertEqual(self.w.busy, {501: "unrelated-fixture"})
        self.assertEqual(self.w.run_count, 1)
        self.assertEqual(self.w.reaps, [502])
        self.assertEqual(self.owner.calls, 3)

    def test_empty_offline_bundle(self):
        self.owner.manifest = L.sha(L.canonical({}))
        self.bundle = L.prepare_offline({}, {}, manifest_sha256=self.owner.manifest)
        self.assertEqual(self.invoke(), L.sha(L.FIXTURE))

    def test_cpu_ram_disk_pids_wall_output_individually(self):
        for i, axis in enumerate(L.AXES):
            for field in ("peak_or_total", "violations", "hard", "target", "mechanism"):
                with self.subTest(axis=axis, field=field):
                    self.w = Synthetic()
                    def mutate(s):
                        if s.phase != "finished":
                            return s
                        meters = list(s.meters)
                        m = meters[i]
                        bad = {"peak_or_total": m.hard + 1, "violations": 1,
                               "hard": m.hard + 1, "target": 501, "mechanism": "per-process-only"}
                        meters[i] = replace(m, **{field: bad[field]})
                        return replace(s, meters=tuple(meters))
                    self.w.mutate = mutate
                    self.rejected()
                    self.assertEqual((self.w.run_count, self.w.reaps), (1, [502]))

    def test_missing_controller_or_flags_never_launch(self):
        for bad in (lambda s: replace(s, meters=s.meters[:-1]),
                    lambda s: {"network": False, "limits": True},
                    lambda s: replace(s, meters=tuple(reversed(s.meters))),
                    lambda s: replace(s, meters=(replace(s.meters[0], violations=False),) + s.meters[1:])):
            self.w = Synthetic()
            self.w.mutate = bad
            self.rejected()
            self.assertEqual(self.w.run_count, 0)

    def test_network_default_deny_including_dns_local_metadata(self):
        cases = dict(up_interfaces=("lo",), routes=("metadata",),
                     resolvers_and_proxies=("dns",), usable_families=("unix",),
                     open_socket_count=1, broker_count=1, attempts=1,
                     worker_namespace=901, host_namespace=902)
        for field, value in cases.items():
            for phase in ("ready", "finished"):
                with self.subTest(field=field, phase=phase):
                    self.w = Synthetic()
                    self.w.mutate = lambda s: (replace(s, network=replace(s.network, **{field: value}))
                                               if s.phase == phase else s)
                    self.rejected()
                    self.assertEqual(self.w.run_count, int(phase == "finished"))

    def test_cross_group_gaps_migration_live_children(self):
        for field, value in dict(group=501, volume=999, observed_groups=(501, 502),
                                 migrations=1, active_tasks=1, enforcement_gaps=1).items():
            self.w = Synthetic()
            self.w.mutate = lambda s: replace(s, **{field: value}) if s.phase == "finished" else s
            self.rejected()

    def test_wrong_lease_generation_sequence_and_clock(self):
        for bad in (lambda s: replace(s, generation=s.generation+1),
                    lambda s: replace(s, lease=replace(s.lease, volume=999)),
                    lambda s: replace(s, serial=10),
                    lambda s: replace(s, monotonic_ms=45),
                    lambda s: replace(s, monotonic_ms=2000)):
            self.w = Synthetic()
            self.w.mutate = lambda s: bad(s) if s.phase == "finished" else s
            self.rejected()

    def test_regressing_meter_and_incomplete_output(self):
        for i, value, phase in ((1, 8192, "ready"), (3, 0, "finished"), (5, 64, "finished")):
            self.w = Synthetic()
            def mutate(s):
                if s.phase != phase:
                    return s
                meters = list(s.meters)
                meters[i] = replace(meters[i], peak_or_total=value)
                return replace(s, meters=tuple(meters))
            self.w.mutate = mutate
            self.rejected()

    def test_immutable_source_tests_and_dependencies_measured(self):
        for i in range(3):
            for phase in ("ready", "finished"):
                self.w = Synthetic()
                def mutate(s):
                    pins = list(s.image_readback)
                    pins[i] = "0"*64
                    return replace(s, image_readback=tuple(pins)) if s.phase == phase else s
                self.w.mutate = mutate
                self.rejected()
                self.assertEqual(self.w.run_count, int(phase == "finished"))

    def test_actual_fixture_and_test_exits(self):
        for field, value in dict(program_exit=1, test_exit=1, completed_test_count=0,
                                 generation=50).items():
            self.w = Synthetic()
            self.w.exit_change = lambda r: replace(r, **{field: value})
            self.rejected()

    def test_wrong_output_does_not_escape(self):
        self.w.result = b"untrusted-payload"
        with self.assertRaisesRegex(L.Denied, "^fixture-result$"):
            self.invoke()
        self.assertEqual(self.w.busy, {501: "unrelated-fixture"})

    def test_budget_constraints(self):
        for bad in (False, 0, 1.5, 2**64, "123"):
            self.budget["wall_ms"] = bad
            self.rejected()
        self.budget.pop("wall_ms")
        self.rejected()
        self.assertEqual(self.w.run_count, 0)

    def test_owner_pins_and_limits_required(self):
        for field, value in dict(source_sha256="0"*64, tests_sha256="1"*64,
                                 manifest_sha256="2"*64, scope_sha256="3"*64,
                                 budget=(1,)*6).items():
            self.owner.change = lambda n, a: replace(a, **{field: value})
            self.rejected()
        self.assertIsNone(self.w.claimed)

    def test_revoke_before_and_after_run(self):
        original = self.owner
        for fail in (2, 3):
            self.w = Synthetic()
            original.calls = 0
            def reject(n, a):
                if n == fail:
                    raise L.Denied("revoked")
                return a
            self.owner.change = reject
            self.rejected()
            self.assertEqual(self.w.run_count, fail - 2)
            self.assertEqual(self.w.reaps, [502])

    def test_no_expired_grant_or_missing_adapter(self):
        self.owner.now = 40
        self.rejected()
        self.owner.now = True
        self.rejected()
        self.owner = None
        self.rejected()
        self.assertIsNone(self.w.claimed)

    def test_only_exact_scope(self):
        for key, value in dict(operation="other", path="fixtures/other", task="u", owner="q").items():
            saved = self.request
            self.request = dict(saved, **{key: value})
            self.rejected()
            self.request = saved
        self.request["argv"] = ["no"]
        self.rejected()
        self.assertIsNone(self.w.claimed)

    def test_untrusted_grant_not_owner_authority(self):
        self.grant["task"] = self.request["task"] = "elsewhere"
        self.rejected()
        self.assertIsNone(self.w.claimed)

    def test_reap_failures_quarantine_own_binding(self):
        for field in ("remaining_tasks", "remaining_namespaces", "remaining_writable_volumes"):
            self.w = Synthetic()
            self.w.end = lambda e: replace(e, **{field: 1})
            self.rejected()
            self.assertEqual(self.w.quarantined, [self.w.claimed.binding.nonce])

    def test_foreign_returned_handle_not_reaped(self):
        self.w.claim = lambda b, bundle: L.Lease(replace(b, nonce="other"), 501, 999, 998)
        self.rejected()
        self.assertEqual(self.w.reaps, [])
        self.assertEqual(len(self.w.quarantined), 1)

    def test_broken_observation_fails_closed(self):
        def broken(_):
            raise OSError("private diagnostic")
        self.w.observe = broken
        with self.assertRaisesRegex(L.Denied, "^trusted-control-unavailable$"):
            self.invoke()
        self.assertEqual(self.w.busy, {501: "unrelated-fixture"})

    def test_local_inventory_must_match_owner_manifest(self):
        def deny(pins, blobs, digest=None):
            with self.assertRaises(L.Denied):
                L.prepare_offline(pins, blobs, manifest_sha256=digest or self.manifest)
        deny(self.pins, {})
        deny({}, self.blobs)
        deny(self.pins, {self.name: self.raw[::-1]})
        deny(self.pins, {self.name: bytearray(self.raw)})
        deny(self.pins, self.blobs, "0"*64)
        for bad in ("parent/child.whl", "..whl", "wheel.tar", "wheel.whl?x"):
            deny({bad: self.pins[self.name]}, {bad: self.raw})
        for bad in (True, len(self.raw)+1):
            deny({self.name: dict(self.pins[self.name], size=bad)}, self.blobs)
        p = {n: self.pins[self.name] for n in ("A.whl", "a.whl")}
        deny(p, {n: self.raw for n in p}, L.sha(L.canonical(p)))

    def test_prepared_bundle_revalidated_even_if_manually_constructed(self):
        for bad in (L.Bundle(((self.name, b"wrong"),)), L.Bundle(((self.name, self.raw),)*2),
                    L.Bundle(()), {"prepared": True}):
            self.bundle = bad
            self.rejected()
            self.assertIsNone(self.w.claimed)


if __name__ == "__main__":
    unittest.main()
