"""Offline owner-control tests. All adapters below are synthetic; no child is launched."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from sandbox_next.stop import Baseline, Child, Controller, Denied, Evidence, Request, Termination


class Crash(BaseException):
    pass


class FakeOwner:
    def __init__(self):
        self.operator = object()
        self.mutate = {}
        self.policy = Baseline("copy-A", "original-B", "a" * 64, "private-audit",
                               (1000, 1000000, 1000000, 10, 5000, 10000))

    def grant(self, r):
        g = dict(zip(("owner", "actor", "project", "task", "revision"), r.identity()))
        return dict(g, expires=300, operations=["start", "export"], paths=["src/a.py", "src/b.py"]) | self.mutate

    def may_revoke(self, owner, operator, scope, project, task, actor):
        return owner == "alice" and operator is self.operator

    def baseline(self, request, child):
        return self.policy


class FakeProbe:
    def __init__(self, owner, clock):
        self.owner, self.clock = owner, clock
        self.change = {}
        self.missing = False
        self.seen = []

    def measure(self, r, c, nonce):
        if self.missing:
            return None
        self.seen.append(nonce)
        p = self.owner.policy
        data = [nonce, *r.identity(), r.operation, r.path, c.run, c.handle, c.tree, p.audit_sink]
        ack = hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        e = Evidence(nonce, c.run, c.handle, c.tree, self.clock(), p.copy, p.original,
                     p.mount_table_sha256, (), (), "deny", "deny", (), (), (), (), p.ceilings,
                     (1, 200, 300, 1, 2, 1), p.audit_sink, ack, c.handle, c.tree, "owner-tree-v1")
        return replace(e, **self.change)


class FakeEffects:
    def __init__(self):
        self.started, self.exported, self.stopped = [], [], []
        self.start_outcome = self.export_outcome = True
        self.stop_outcome = "empty"

    def start_isolated(self, req, c):
        self.started.append(c)
        if self.start_outcome == "crash":
            raise Crash()
        return self.start_outcome

    def export_verified(self, req, c):
        self.exported.append(c)
        if self.export_outcome == "crash":
            raise Crash()
        return self.export_outcome

    def terminate_tree(self, c, nonce):
        self.stopped.append(c)
        if self.stop_outcome == "crash":
            raise Crash()
        if self.stop_outcome == "error":
            raise RuntimeError("untrusted detail")
        if self.stop_outcome == "bare":
            return True
        return Termination(c.run, "wrong" if self.stop_outcome == "wrong" else c.handle,
                           c.tree, "old" if self.stop_outcome == "stale" else nonce, "empty")


class StopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.now = 100
        self.authority = FakeOwner()
        self.probe = FakeProbe(self.authority, lambda: self.now)
        self.effects = FakeEffects()
        self.req = Request("alice", "worker-A", "demo", "task-A", "rev-1", "start", "src/a.py")
        self.c = Child("run-A", "handle-A", "tree-A")
        Controller.initialize(self.directory, self.req.owner)
        self.ctl = self.reopen()

    def reopen(self):
        return Controller(self.directory, owner="alice", authority=self.authority, probe=self.probe,
                          effects=self.effects, clock=lambda: self.now)

    def req2(self, same_actor=True):
        return replace(self.req, actor=self.req.actor if same_actor else "worker-B", task="task-B")

    def c2(self):
        return Child("run-B", "handle-B", "tree-B")

    def revoke(self, scope="task"):
        fields = {"task": {"task": self.req.task, "project": self.req.project},
                  "actor": {"actor": self.req.actor}, "global": {}}[scope]
        return self.ctl.revoke(scope, operator=self.authority.operator, **fields)

    def test_positive_then_exactly_one_export(self):
        self.assertEqual(self.ctl.start(self.req, self.c), "started")
        self.assertEqual(self.reopen().during(self.req, self.c), "healthy")
        req = replace(self.req, operation="export", path="src/b.py")
        self.assertEqual(self.reopen().export(req, self.c), "exported")
        with self.assertRaises(Denied):
            self.ctl.export(req, self.c)
        self.assertEqual(self.effects.exported, [self.c])
        self.assertEqual(len(set(self.probe.seen)), len(self.probe.seen))

    def test_scope_and_known_stop(self):
        self.ctl.start(self.req, self.c)
        self.assertEqual(self.revoke(), "revoked")
        self.assertEqual(self.effects.stopped, [self.c])
        self.assertEqual(self.revoke(), "revoked")
        with self.assertRaises(Denied):
            self.reopen().start(replace(self.req, actor="another", revision="r2"), self.c2())
        with self.assertRaises(Denied):
            self.reopen().export(replace(self.req, operation="export"), self.c)
        self.assertEqual(self.effects.exported, [])
        self.assertEqual(self.reopen().start(self.req2(), self.c2()), "started")

    def test_actor_revocation_survives_restart(self):
        self.revoke("actor")
        with self.assertRaises(Denied):
            self.reopen().start(self.req2(), self.c2())
        self.reopen().start(self.req2(False), self.c2())

    def test_global_revocation_survives_restart(self):
        self.ctl.start(self.req, self.c)
        self.ctl.start(self.req2(False), self.c2())
        self.assertEqual(self.revoke("global"), "revoked")
        self.assertCountEqual(self.effects.stopped, [self.c, self.c2()])
        with self.assertRaises(Denied):
            self.reopen().start(replace(self.req, actor="third", project="other", task="new"), self.c)

    def test_unauthorized_stop_does_not_change_state(self):
        self.ctl.start(self.req, self.c)
        with self.assertRaises(Denied):
            self.ctl.revoke("global", operator={"owner": "alice"})
        self.assertEqual(self.effects.stopped, [])
        self.assertEqual(self.ctl.during(self.req, self.c), "healthy")

    def test_scope_target_must_be_unambiguous(self):
        with self.assertRaises(Denied):
            self.ctl.revoke("global", actor="worker-B", operator=self.authority.operator)
        with self.assertRaises(Denied):
            self.ctl.revoke("task", task=self.req.task, operator=self.authority.operator)

    def test_unknown_stop_quarantines_only_actor_and_never_replays(self):
        self.ctl.start(self.req, self.c)
        self.effects.stop_outcome = "error"
        self.assertEqual(self.revoke(), "quarantined")
        self.ctl = self.reopen()
        with self.assertRaises(Denied):
            self.ctl.start(self.req2(), self.c2())
        with self.assertRaises(Denied):
            self.ctl.export(replace(self.req, operation="export"), self.c)
        self.assertEqual(self.revoke("actor"), "quarantined")
        self.assertEqual(self.effects.stopped, [self.c])
        self.ctl.start(self.req2(False), self.c2())

    def test_crash_in_stop_never_replays_after_restart(self):
        self.ctl.start(self.req, self.c)
        self.effects.stop_outcome = "crash"
        with self.assertRaises(Crash):
            self.revoke()
        self.ctl = self.reopen()
        self.assertEqual(self.revoke(), "quarantined")
        self.assertEqual(self.effects.stopped, [self.c])

    def test_unknown_start_survives_crash(self):
        self.effects.start_outcome = "crash"
        with self.assertRaises(Crash):
            self.ctl.start(self.req, self.c)
        self.ctl = self.reopen()
        with self.assertRaises(Denied):
            self.ctl.start(self.req, self.c)
        self.assertEqual(self.effects.started, [self.c])
        self.assertEqual(self.revoke(), "revoked")

    def test_unknown_export_survives_crash(self):
        self.ctl.start(self.req, self.c)
        self.effects.export_outcome = "crash"
        req = replace(self.req, operation="export")
        with self.assertRaises(Crash):
            self.ctl.export(req, self.c)
        self.ctl = self.reopen()
        with self.assertRaises(Denied):
            self.ctl.export(req, self.c)
        with self.assertRaises(Denied):
            self.ctl.start(self.req2(), self.c2())
        self.assertEqual(self.effects.exported, [self.c])

    def test_no_reuse_of_task_or_handle_or_tree(self):
        self.ctl.start(self.req, self.c)
        for req, c in ((self.req, self.c2()), (self.req2(), replace(self.c2(), handle=self.c.handle)),
                       (self.req2(), replace(self.c2(), tree=self.c.tree))):
            with self.subTest(c=c), self.assertRaises(Denied):
                self.ctl.start(req, c)
        self.assertEqual(self.effects.started, [self.c])

    def test_missing_and_drift_evidence(self):
        self.probe.missing = True
        with self.assertRaises(Denied):
            self.ctl.start(self.req, self.c)
        self.probe.missing = False
        variants = ({"nonce": "old"}, {"observed_utc": 99}, {"observed_utc": 101}, {"run": "other"},
                    {"copy": "original-B"}, {"mount_table_sha256": "f"*64},
                    {"writable_originals": ("original",)}, {"forbidden_mounts": ("host",)},
                    {"available_interfaces": ("lo",)}, {"resolvers": ("dns",)},
                    {"effective_allow_rules": ("metadata",)}, {"ingress_default": "allow"},
                    {"egress_default": "allow"}, {"escaped_children": ("other",)},
                    {"effective_limits": (1,2,3)}, {"usage": (1, -1, 1, 1, 1, 1)},
                    {"usage": (1,2,3,10,5,6)}, {"effective_limits": (1001,100,100,2,100,100)},
                    {"audit_ack": "0"*64}, {"audit_sink": "worker"}, {"stop_handle": "pid"},
                    {"stop_tree": "foreign"}, {"stop_backend": None})
        for change in variants:
            self.probe.change = change
            with self.subTest(change=change), self.assertRaises(Denied):
                self.ctl.start(self.req, self.c)
        self.assertEqual(self.effects.started, [])

    def test_runtime_drift_stops_and_provides_remediation(self):
        self.ctl.start(self.req, self.c)
        self.probe.change = {"resolvers": ("unexpected",)}
        with self.assertRaisesRegex(Denied, "isolate network"):
            self.ctl.during(self.req, self.c)
        self.assertEqual(self.effects.stopped, [self.c])
        with self.assertRaises(Denied):
            self.reopen().export(replace(self.req, operation="export"), self.c)

    def test_missing_evidence_during_blocks_export(self):
        self.ctl.start(self.req, self.c)
        self.probe.missing = True
        with self.assertRaises(Denied):
            self.ctl.export(replace(self.req, operation="export"), self.c)
        self.assertEqual(self.effects.exported, [])
        self.assertEqual(self.effects.stopped, [self.c])

    def test_changed_owner_policy_cannot_rebaseline_existing_task(self):
        self.ctl.start(self.req, self.c)
        self.authority.policy = replace(self.authority.policy, mount_table_sha256="b"*64)
        with self.assertRaises(Denied):
            self.ctl.during(self.req, self.c)
        self.assertEqual(self.effects.stopped, [self.c])

    def test_grant_rejected_and_never_launches(self):
        for changed in ({"owner": "eve"}, {"actor": "x"}, {"project": "x"}, {"task": "x"},
                        {"revision": "old"}, {"expires": True}, {"expires": 100}, {"paths": []},
                        {"operations": ["export"]}, {"extra": "injected"}):
            self.authority.mutate = changed
            with self.subTest(changed=changed), self.assertRaises(Denied):
                self.ctl.start(self.req, self.c)
        self.assertEqual(self.effects.started, [])

    def test_expired_running_task_stops(self):
        self.ctl.start(self.req, self.c)
        self.now = 300
        with self.assertRaises(Denied):
            self.ctl.during(self.req, self.c)
        self.assertEqual(self.effects.stopped, [self.c])

    def test_clock_rollback_detected_after_restart(self):
        self.ctl.start(self.req, self.c)
        self.now -= 1
        with self.assertRaises(Denied):
            self.reopen().during(self.req, self.c)

    def test_foreign_binding_is_not_a_kill_capability(self):
        self.ctl.start(self.req, self.c)
        with self.assertRaises(Denied):
            self.ctl.during(self.req, replace(self.c, handle="foreign"))
        self.assertEqual(self.effects.stopped, [])

    def test_request_path_rejected(self):
        for path in ("", "/tmp/file", "../a", "src/./a", "a//b", "src\\a"):
            with self.subTest(path=path), self.assertRaises(Denied):
                self.ctl.start(replace(self.req, path=path), self.c)

    def test_false_start_does_not_allow_retry(self):
        self.effects.start_outcome = False
        with self.assertRaises(Denied):
            self.ctl.start(self.req, self.c)
        with self.assertRaises(Denied):
            self.reopen().start(self.req, self.c)
        self.assertEqual(self.effects.started, [self.c])

    def test_bare_or_foreign_or_replayed_receipt_is_not_confirmation(self):
        for i, bad in enumerate(("bare", "wrong", "stale")):
            req = replace(self.req, actor="actor"+str(i), task="task"+str(i))
            c = Child("run"+str(i), "handle"+str(i), "tree"+str(i))
            self.ctl.start(req, c)
            self.effects.stop_outcome = bad
            self.assertEqual(self.ctl.revoke("task", project=req.project, task=req.task,
                                            operator=self.authority.operator), "quarantined")

    def test_missing_ledger_does_not_reinitialize(self):
        (self.directory/"stop.sqlite").unlink()
        with self.assertRaises((OSError, Denied)):
            self.reopen()
        self.assertFalse((self.directory/"stop.sqlite").exists())
        with self.assertRaises(FileExistsError):
            Controller.initialize(self.directory, "alice")

    def test_wrong_owner_and_unsafe_permissions_are_rejected(self):
        with self.assertRaises(Denied):
            Controller(self.directory, owner="mallory", authority=self.authority, probe=self.probe,
                       effects=self.effects)
        os.chmod(self.directory/"stop.sqlite", 0o644)
        with self.assertRaises(Denied):
            self.reopen()


if __name__ == "__main__":
    unittest.main()
