"""Offline release-candidate tests. All owner decisions, workers and jobs are fixtures."""
import io
import os
import tempfile
import unittest
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from sandbox_next import audit
from sandbox_next import guard
from sandbox_next import isolation as iso
from sandbox_next import limits as lim
from sandbox_next import preview
from sandbox_next import registry
from sandbox_next import snapshot as snap
from sandbox_next import trusted as t
from sandbox_next import stop


class Fixture:
    """A synthetic owner process. No service, subprocess, socket, or live repository."""
    def __init__(self, base, stack):
        self.base = base
        self.path = "example.py"
        self.old = b"value = 1\n"
        self.new = b"value = 2\n"
        self.tm = 111
        self.live = True
        self.seals = 0
        self.seal_attempts = 0
        self.opened = 0
        self.simulate_commit_failure = False
        for d in ("original", "clean", "changed", "registry", "journal"):
            (base / d).mkdir(mode=0o700)
        for d, content in (("original", self.old), ("clean", self.old), ("changed", self.new)):
            (base / d / self.path).write_bytes(content)
        self.source = {self.path: t.sha(self.old)}
        self.candidate = {self.path: t.sha(self.new)}
        self.sanitizer = lambda path, data: audit.safe_bytes(data)
        self.copy_gate = lambda grant, req, now: self.live
        self.reg = registry.Registry.initialize(str(base / "registry"), "tester",
                                               sanitizer=self.sanitizer, copy_gate=self.copy_gate)
        reg = self.reg.register("demo", str(base / "original"), [self.path], kind="folder")
        self.grant = self.reg.issue(actor="author", task="task1", project="demo",
                                    revision=reg["revision"], expires=200, operations=["read", "write"],
                                    paths=[self.path], now=90)
        self.wire = dict(owner="tester", actor="author", task="task1", project="demo",
                         revision=reg["revision"], operation="write", path=self.path)
        self.req = t.parse(self.wire)
        self.policy = dict(primary=dict(grant=self.grant, excluded_paths=[], instance="instance1",
                                        current_revision=reg["revision"]), external_context=None,
                           limits=dict(wall_seconds=2, cpu_seconds=1, memory_bytes=4096,
                                       max_files=4, max_bytes=4096),
                           commands=[], network=False, workspace="local-disposable-copy",
                           controls_verified=True, sanitized=True, stop="owner-revoke", stopped=False)
        self.pa = NS(current=lambda task, now: t.canon(self.policy),
                     authorize=lambda g, r, now: self.reg.authorize(g, r, now),
                     decision=lambda task: self.decision)
        dg = t.sha(preview.preview(self.pa, "task1", 100))
        self.decision = preview.OwnerDecision("tester", "task1", 100, 105, dg)
        self.job = t.Job("autopilot", self.req, "run1", t.sha(t.canon(self.grant)), dg,
                         t.sha(t.canon(self.candidate)), "a"*64, 3, 1,
                         (100000, 4096, 4096, 3, 1000, 100), "b"*64)
        self.plan = iso.build_policy(self.wire, (iso.Selected(self.path, len(self.old),
                                     self.source[self.path]),), run="run1", original=iso.Node(1, 1),
                                     runtime=iso.Node(2, 1), image_sha256="b"*64, seccomp_sha256="c"*64,
                                     host_uid=1100, host_gid=1200, pipes=(10, 11, 12))
        self.ia = NS(current=lambda plan, now: self.grant)
        self.copied = self.old
        self.start = iso.verify_start(self.plan, self.ia, self, now=self.tm)
        self.copied = self.new
        self.protected = True
        self.snap = NS(lease=self.snapshot_lease,
                       permits=lambda scope, op, path: self.reg.authorize(
                           self.grant, {**self.wire, "operation": op, "path": path}, self.tm),
                       # This test adapter receives only generated test data. The entry
                       # independently screens raw patch text and rejects untrusted extras.
                       safe_bytes=lambda raw: True,
                       tests_passed=lambda scope, source, candidate: self.protected and
                           (scope, source, candidate) ==
                           (self.req.scope, reg["revision"], self.job.candidate_sha256))
        dfd = os.open(base / "journal", os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, dfd)
        self.journal = audit.ActivityLog(dfd)
        self.stop = NS(current=lambda job, tm, nonce: t.StopSample(
            t.StopFence(job, stop.Child(job.run, "handle1", "tree1"), 1),
            nonce, tm, "active", not self.live), seal_once=self.seal)
        self.ev = NS(isolation=self.isolation, measurements=self.metrics,
                     guarded=lambda j, p: t.Guarded(j, p, guard.Receipt("syntax_check",
                         self.candidate[p], "ok")), tested=self.tests,
                     usage=lambda j: dict(wall_ms=4, cpu_ms=1, peak_rss_bytes=64,
                                          read_bytes=24, written_bytes=16))

    def tests(self, j):
        return t.Tested(j, j.request.scope.revision, j.candidate_sha256, j.tests_sha256,
                        j.expected_tests, 0, 0, 0, 0)

    def seal(self, job, dg, expires, fence):
        self.seal_attempts += 1
        if not self.live or self.tm >= expires or self.seals:
            raise RuntimeError("closed")
        if not self.reg.authorize(self.grant, job.request.wire(), self.tm):
            raise RuntimeError("revoked")
        self.seals += 1
        if self.simulate_commit_failure:
            raise OSError("private diagnostic")
        return t.Sealed(job, dg, self.tm, fence)

    @contextmanager
    def open_autopilot(self, req):
        self.opened += 1
        yield t.Session(self.job, self.reg, self.pa, self.ev, self.snap,
                        self.stop, self.journal, NS(utc=lambda: self.tm))

    open_native = open_autopilot

    @contextmanager
    def snapshot_lease(self, scope, op):
        with ExitStack() as stack:
            def fd(d):
                f = os.open(self.base / d, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, f)
                return f
            yield snap.View(fd("clean"), dict(self.source),
                            candidate_fd=fd("changed") if op == "diff" else None,
                            candidate=dict(self.candidate) if op == "diff" else None)

    def isolation(self, j):
        return t.IsolationState(j, self.plan, self.start, self.ia, self)

    def sample(self, run, nonce):
        p = self.plan
        root = iso.Mount(1, 0, "/", p.runtime, "erofs", ("ro", "nosuid", "nodev"), "private")
        work = iso.Mount(2, 1, "/work", iso.Node(3, 1), "tmpfs",
                         ("rw", "nodev", "nosuid", "noexec"), "private")
        names = iso.worker_layout(p).namespaces
        host = tuple((n, i+10) for i, n in enumerate(names))
        child = tuple((n, i+100) for i, n in enumerate(names))
        proc = iso.Proc(7, 9, child, ((1000, 1100, 1),), ((1000, 1200, 1),),
                        (1000,)*4, (1000,)*4, (), (0,)*5, 1, 2, p.filter, (),
                        tuple((i, "pipe", n) for i, n in enumerate(p.pipes)), p.runtime, work.root)
        def entry(dev, body):
            return iso.Entry(self.path, "regular", iso.Node(dev, 2), 1, 0o600, len(body), t.sha(body))
        return iso.Observation(run, nonce, self.tm, 1, (run, work.root), (1100, 1200, 0o700),
                               host, (7, 9), (proc,), (root, work), p.image, p.original,
                               (entry(1, self.old),), (entry(3, self.copied),))

    def metrics(self, j):
        network = dict(self.start.ns)["net"]
        b = lim.Binding(j.run, t.sha(t.canon(self.wire)), j.candidate_sha256, j.tests_sha256,
                        j.image_manifest_sha256, j.budget)
        l = lim.Lease(b, 5, 3, network)
        def observation(ready):
            vals = (0, 64, 16, 0, 0, 0) if ready else (200, 64, 32, 1, 4, 8)
            meters = tuple(lim.Meter(axis, mech, l.group, l.volume if axis == "disk_bytes" else l.group,
                                     cap, val, 0) for axis, mech, cap, val in
                           zip(lim.AXES, lim.METERS, j.budget, vals, strict=True))
            return lim.Observation(l, "ready" if ready else "finished", 2, 1 if ready else 2,
                                   4 if ready else 8, 5, 3, () if ready else (5,), 0, 0, 0,
                                   (b.source_sha256, b.tests_sha256, b.manifest_sha256),
                                   lim.Network(7, network, (), (), (), (), 0, 0, 0), meters)
        return t.Range(j, l, observation(True), observation(False), 4, 1, 0, 0)


@unittest.skipUnless(os.name == "posix", "accepted POSIX snapshot, registry and audit backends")
class TrustedTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.f = Fixture(Path(stack.enter_context(tempfile.TemporaryDirectory())), stack)

    def export(self):
        return t.from_autopilot(self.f.wire, host=self.f)

    def deny(self):
        with self.assertRaisesRegex(t.Denied, "^trusted export denied$"):
            self.export()
        self.assertEqual(self.f.seals, 0)

    def test_autopilot_only_tested_patch_and_original_unchanged(self):
        raw = self.export()
        doc = t.decode(raw)
        self.assertEqual(raw, t.canon(doc))
        self.assertEqual(doc["source"], self.f.req.scope.revision)
        self.assertEqual(doc["candidate"], self.f.job.candidate_sha256)
        self.assertEqual(doc["changes"][0]["after"].encode(), self.f.new)
        self.assertEqual((self.f.base/"original"/self.f.path).read_bytes(), self.f.old)
        self.assertEqual(self.f.seals, 1)
        events = self.f.journal.events(now=self.f.tm)
        self.assertEqual([x["operation"] for x in events], ["permission", "diff"])
        self.assertNotIn(self.f.path.encode(), t.canon(events))

    def test_native_cli_patch_only(self):
        self.f.job = replace(self.f.job, route="native-mcp")
        out = io.BytesIO()
        self.assertEqual(t.main(["trusted", "native-mcp"], native=self.f,
                                stdin=io.BytesIO(t.canon(self.f.wire)), stdout=out), 0)
        self.assertEqual(t.decode(out.getvalue())["candidate"], self.f.job.candidate_sha256)

    def test_sandbox_default_never_opens_host_or_reads_stdin(self):
        for args in ([], ["sandbox"]):
            out = io.BytesIO()
            self.assertEqual(t.main(args, autopilot=self.f, native=self.f, stdin=object(), stdout=out), 0)
            self.assertEqual(out.getvalue(), b"")
        self.assertEqual(self.f.opened, 0)

    def test_duplicate_keys_and_missing_host(self):
        for data in (b'{"task":"task1","task":"other"}', t.canon(self.f.wire), b"x"*8193):
            out, err = io.BytesIO(), io.StringIO()
            self.assertEqual(t.main(["trusted", "autopilot"], stdin=io.BytesIO(data),
                                    stdout=out, stderr=err), 2)
            self.assertEqual(out.getvalue(), b"")
            self.assertEqual(err.getvalue(), "trusted export denied\n")

    def test_foreign_transport(self):
        with self.assertRaises(t.Denied):
            t.from_native_mcp(self.f.wire, host=self.f)
        self.assertEqual(self.f.seals, 0)

    def test_user_cannot_inject_policy_command_or_change_scope(self):
        for delta in ({"grant":self.f.grant}, {"command":"service"}, {"path":"../example.py"},
                      {"path":"other.py"}, {"revision":"0"*64}, {"actor":"other"}, {"operation":"read"}):
            with self.subTest(delta=tuple(delta)), self.assertRaises(t.Denied):
                t.from_autopilot({**self.f.wire, **delta}, host=self.f)
        self.assertEqual(self.f.seals, 0)

    def test_no_owner_decision_and_changed_preview(self):
        orig = self.f.decision
        self.f.decision = None
        self.deny()
        self.f.decision = orig
        self.f.policy["primary"]["instance"] = "changed"
        self.deny()

    def test_secondary_without_separate_read_only_grant(self):
        primary = self.f.policy["primary"]
        self.f.policy["external_context"] = {**primary, "instance":"ctx",
                                              "grant":{**self.f.grant, "project":"other"}}
        self.deny()

    def test_revocation_persists_on_registry_reopen(self):
        f = self.f
        f.reg.revoke("task1")
        f.reg = registry.Registry(str(f.base/"registry"), "tester", sanitizer=f.sanitizer,
                                  copy_gate=f.copy_gate)
        self.deny()

    def test_expired_before_export(self):
        self.f.tm = self.f.grant["expires"]
        self.deny()

    def test_expired_inside_final_cas(self):
        old = self.f.seal
        def expire(j, dg, expires, fence):
            self.f.tm = expires
            return old(j, dg, expires, fence)
        self.f.stop.seal_once = expire
        self.deny()

    def test_no_durable_stop_evidence(self):
        self.f.stop.current = lambda j, n, nonce: None
        self.deny()

    def test_cached_stop_sample_rejected_even_at_same_utc(self):
        f = self.f
        stale = f.stop.current(f.job, f.tm, "stale")
        f.stop.current = lambda j, n, nonce: stale
        self.deny()

    def test_stale_worker_copy(self):
        self.f.copied = b"value = 8\n"
        self.deny()

    def test_isolation_observer_rejects_host_namespace(self):
        orig = self.f.sample
        def compromised(run, nonce):
            obs = orig(run, nonce)
            return replace(obs, host_ns=obs.processes[0].namespaces)
        self.f.sample = compromised
        self.deny()

    def test_missing_and_failed_limits(self):
        f = self.f
        for mode in ("missing", "network", "gap", "file_limit", "serial"):
            def measurements(j):
                r = f.metrics(j)
                if mode == "missing":
                    return None
                if mode == "file_limit":
                    return replace(r, files_peak=r.files_hard+1)
                z = r.finished
                if mode == "network":
                    z = replace(z, network=replace(z.network, attempts=1))
                elif mode == "gap":
                    z = replace(z, enforcement_gaps=1)
                else:
                    z = replace(z, serial=r.ready.serial)
                return replace(r, finished=z)
            f.ev.measurements = measurements
            with self.subTest(mode=mode):
                self.deny()

    def test_wrong_guard_or_unbound_receipt(self):
        f = self.f
        for name in ("source_digest", "wrong-bytes", "unbound"):
            def bad(j, p):
                return t.Guarded(replace(j) if name == "unbound" else j, p,
                    guard.Receipt("source_digest" if name == "source_digest" else "syntax_check",
                                  "f"*64 if name == "wrong-bytes" else f.candidate[p], "ok"))
            f.ev.guarded = bad
            with self.subTest(name=name):
                self.deny()

    def test_wrong_suite_candidate_result_or_incomplete_count(self):
        f = self.f
        for delta in (dict(suite="9"*64), dict(candidate=f.req.scope.revision), dict(failures=1),
                      dict(skips=1), dict(completed=True), dict(completed=2), dict(status=1)):
            f.ev.tested = lambda j: replace(f.tests(j), **delta)
            with self.subTest(delta=delta):
                self.deny()

    def test_snapshot_verifier_independently_denies_tests(self):
        self.f.protected = False
        self.deny()

    def test_changed_original_and_drifted_frozen_candidate(self):
        f = self.f
        path = f.base/"original"/f.path
        path.write_bytes(b"value = 7\n")
        self.deny()
        path.write_bytes(f.old)
        (f.base/"changed"/f.path).write_bytes(b"value = 7\n")
        self.deny()

    def test_audit_error_has_no_output_or_secret(self):
        f = self.f
        with patch.object(f.journal, "record", side_effect=OSError("private host detail")):
            out, err = io.BytesIO(), io.StringIO()
            self.assertEqual(t.main(["trusted","autopilot"], autopilot=f,
                stdin=io.BytesIO(t.canon(f.wire)), stdout=out, stderr=err), 2)
            self.assertEqual(out.getvalue(), b"")
            self.assertNotIn("private", err.getvalue())
        self.assertEqual(f.seals, 0)

    def test_no_retry_after_ambiguous_commit(self):
        self.f.simulate_commit_failure = True
        with self.assertRaises(t.Denied):
            self.export()
        self.assertEqual((self.f.seals, self.f.seal_attempts), (1, 1))
        self.f.simulate_commit_failure = False
        with self.assertRaises(t.Denied):
            self.export()
        self.assertEqual(self.f.seals, 1)

    def test_patch_fields_screened_after_decoding(self):
        f = self.f
        dangerous = "password = 'fixture'\n"
        row = dict(path=f.path, before=f.old.decode(), before_sha256=t.sha(f.old),
                   after=dangerous, after_sha256=t.sha(dangerous.encode()))
        data = t.canon(dict(version=1, source=f.req.scope.revision, candidate=f.job.candidate_sha256,
                            changes=[row]))
        with patch.object(snap, "sanitized_diff", return_value=snap.Difference(data, t.sha(data))):
            self.deny()


if __name__ == "__main__":
    unittest.main()
