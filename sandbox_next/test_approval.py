"""Offline synthetic fixtures only. No project, credentials or runtime integrations."""
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from dataclasses import replace
from pathlib import Path

from sandbox_next.approval import (ApprovalCenter, Candidate, Check, Consumption, Denied, FileChange,
                      OwnerEvent, OwnerView)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


class Clock:
    def __init__(self):
        self.value = 100

    def utc(self):
        return self.value


def fixture(task="task1", patch=None, before=None):
    raw = "--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-x = 1\n+x = 2  # café\n".encode() if patch is None else patch
    first = sha(b"x = 1\n") if before is None else before
    files = (FileChange("code.py", first, sha("x = 2  # café\n".encode())),)
    files_pin = sha(canonical([dict(path=f.path, before=f.before, after=f.after) for f in files]))
    rev = sha(b"synthetic source")
    check = Check("unit", sha(b"synthetic suite"), sha(b"synthetic report"), rev,
                  sha(raw), files_pin, 3, 3)
    grant = dict(owner="owner1", actor="worker1", project="demo", task=task, revision=rev,
                 expires=150, operations=["read", "write"], paths=["code.py"])
    return Candidate(grant, rev, "issue1", "demo-preview", raw, files, (check,),
                     True, True, True, True, True)


class Source:
    def __init__(self):
        self.value = fixture()
        self.allowed = True
        self.requests = []

    @contextmanager
    def hold(self, task):
        yield self  # immutable-by-convention synthetic broker for this test

    def candidate(self):
        return self.value

    def authorize(self, grant, request, now):
        self.requests.append((grant, request, now))
        return self.allowed


class Identity:
    def __init__(self):
        self.event = None
        self.view = OwnerView("owner1", "human-owner", "task1", 99, 150)
        self.after = None

    def verify_view(self, proof, task):
        return self.view if proof == b"fixture view" else None

    def verify(self, proof, task, digest, choice):
        if self.after:
            self.after()
        return self.event if proof == b"fixture click" else None


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "private.sqlite3"
        self.clock, self.source, self.identity = Clock(), Source(), Identity()
        self.center = self.open()
        self.center.provision()

    def open(self, **kw):
        return ApprovalCenter(self.path, source=self.source, verifier=self.identity,
                              clock=self.clock, enabled=kw.get("enabled", True))

    def ticket(self):
        v = self.center.register("task1")
        self.identity.event = OwnerEvent("owner1", "human-owner", True, v.task, v.digest,
                                         "approve", "interaction1", 100, 145)
        return v

    def click(self, v, choice="approve", proof=b"fixture click"):
        self.center.decide(v.task, v.digest, choice, proof)

    def use(self, v):
        return self.center.consume(v.task, v.digest, "demo-preview")

    def denied(self, fn, *args):
        with self.assertRaisesRegex(Denied, "^approval unavailable or denied$"):
            fn(*args)

    def test_exact_display_and_grant_requests(self):
        v = self.ticket()
        self.assertEqual(self.center.preview("task1", b"fixture view"), v)
        doc = json.loads(v.document)
        self.assertEqual(canonical(doc), v.document)
        self.assertEqual(sha(v.document), v.digest)
        self.assertEqual(doc["patch"].encode("utf-8"), self.source.value.patch)
        self.assertEqual(doc["patch_sha256"], sha(self.source.value.patch))
        self.assertEqual(doc["grant"], self.source.value.grant)
        self.assertEqual(doc["files_sha256"], sha(canonical(doc["files"])))
        self.assertEqual(doc["checks"][0]["files_sha256"], doc["files_sha256"])
        self.assertIn("café".encode(), v.document)
        expected = [dict(owner="owner1", actor="worker1", project="demo", task="task1",
                         revision=self.source.value.revision, operation=op, path="code.py")
                    for op in ("read", "write")]
        self.assertEqual([r for _, r, _ in self.source.requests], expected * 2)

    def test_lifecycle_and_replay_across_reopen(self):
        v = self.ticket()
        self.denied(self.use, v)
        self.click(v)
        self.center = self.open()
        self.denied(self.click, v)
        self.assertEqual(self.use(v), Consumption(v.task, v.digest, "demo-preview"))
        self.center = self.open()
        self.denied(self.use, v)
        self.denied(self.center.register, v.task)

    def test_disabled_has_no_side_effects(self):
        x = ApprovalCenter(self.path.with_name("unused"), source=self.source,
                           verifier=self.identity, clock=self.clock)
        self.denied(x.provision)
        self.denied(x.register, "task1")
        self.assertFalse(self.path.with_name("unused").exists())
        self.denied(self.open(enabled=1).register, "task1")

    def test_no_reprovision_or_silent_recreation(self):
        self.denied(self.center.provision)
        self.path.rename(self.path.with_suffix(".removed"))
        self.denied(self.center.register, "task1")
        self.assertFalse(self.path.exists())

    def test_corrupt_storage_is_not_repaired(self):
        self.path.write_bytes(b"fixture invalid database")
        self.denied(self.center.register, "task1")
        self.assertEqual(self.path.read_bytes(), b"fixture invalid database")

    def test_owner_view_requires_authentication_and_scope(self):
        v = self.ticket()
        self.denied(self.center.preview, v.task, b"logged-in-claim")
        view = self.identity.view
        for changes in (dict(subject="worker1"), dict(principal="agent"), dict(task="other"),
                        dict(issued=101), dict(expires=100), dict(issued=True)):
            with self.subTest(changes=changes):
                self.identity.view = replace(view, **changes)
                self.denied(self.center.preview, v.task, b"fixture view")
        self.denied(self.use, v)

    def test_client_cannot_assert_owner_or_use_session_as_decision(self):
        v = self.ticket()
        for proof in (b"fixture view", b'{"owner":"owner1","approve":true}', b"", "fixture click", b"x"*16385):
            self.denied(self.click, v, "approve", proof)
        self.denied(self.use, v)
        self.click(v)

    def test_no_self_approval_and_bound_owner_interaction(self):
        v = self.ticket()
        e = self.identity.event
        for changes in (dict(subject="worker1"), dict(subject="another-owner"),
                        dict(principal="agent"), dict(explicit=False), dict(explicit=1),
                        dict(task="other"), dict(digest="0"*64), dict(choice="deny"),
                        dict(issued=99), dict(issued=101), dict(expires=100), dict(issued=True),
                        dict(event_id="")):
            with self.subTest(changes=changes):
                self.identity.event = replace(e, **changes)
                self.denied(self.click, v)
                self.denied(self.use, v)
        self.identity.event = e
        self.click(v)

    def test_owner_cannot_also_be_requesting_actor(self):
        c = self.source.value
        self.source.value = replace(c, grant=dict(c.grant, actor=c.grant["owner"]))
        self.denied(self.center.register, "task1")

    def test_deny_is_terminal(self):
        v = self.ticket()
        self.identity.event = replace(self.identity.event, choice="deny")
        self.click(v, "deny")
        self.denied(self.click, v, "deny")
        self.denied(self.click, v)
        self.denied(self.use, v)
        self.denied(self.center.register, "task1")

    def test_action_and_service_separation(self):
        v = self.ticket()
        self.denied(self.click, v, "deny")
        self.denied(self.click, v, "maybe")
        self.denied(self.center.decide, v.task, "0"*64, "approve", b"fixture click")
        self.click(v)
        self.denied(self.center.consume, v.task, v.digest, "other")
        self.denied(self.center.consume, v.task, "0"*64, "demo-preview")
        self.assertIsInstance(self.use(v), Consumption)

    def test_changes_invalidate_approved_digest(self):
        v = self.ticket()
        self.click(v)
        base = self.source.value
        variants = [fixture(patch=b"other verified synthetic diff"), fixture(before=sha(b"new start")),
                    replace(base, service="other"), replace(base, instance="issue2"),
                    replace(base, checks=(replace(base.checks[0], report_sha256=sha(b"new report")),)),
                    replace(base, checks=(replace(base.checks[0], suite_sha256=sha(b"new suite")),))]
        for key, value in (("owner","other"), ("actor","other"), ("project","other"),
                           ("expires",151), ("operations",["write"]), ("paths",["code.py","data.py"])):
            variants.append(replace(base, grant=dict(base.grant, **{key:value})))
        rev = sha(b"other revision")
        variants.append(replace(base, revision=rev, grant=dict(base.grant, revision=rev),
                                checks=(replace(base.checks[0], revision=rev),)))
        for i, c in enumerate(variants):
            with self.subTest(i=i):
                self.source.value = c
                self.denied(self.center.consume, v.task, v.digest, c.service)
        self.source.value = base
        self.assertIsInstance(self.use(v), Consumption)

    def test_stale_display_rejected_before_decision(self):
        v = self.ticket()
        self.source.value = fixture(patch=b"changed")
        self.denied(self.click, v)
        self.denied(self.center.preview, v.task, b"fixture view")

    def test_invalid_evidence_and_unverified_controls(self):
        b = self.source.value
        for key in ("isolated_copy","controls_verified","sanitized","diff_verified","stop_clear"):
            for value in (False, None, 1):
                self.source.value = replace(b, **{key:value})
                self.denied(self.center.register, "task1")
        k, f = b.checks[0], b.files[0]
        for c in (replace(b, patch=b""), replace(b, patch=b"\xff"), replace(b, patch=b"\x00"),
                  replace(b, revision="not-a-digest"), replace(b, files=()), replace(b, files=(f,f)),
                  replace(b, files=(replace(f,path="../code.py"),)), replace(b, files=(replace(f,path="other.py"),)),
                  replace(b, files=(replace(f,before=f.after),)), replace(b, files=(replace(f,before=None,after=None),)),
                  replace(b, checks=()), replace(b, checks=(k,k)), replace(b, checks=(replace(k, passed=2),)),
                  replace(b, checks=(replace(k,expected=True,passed=True),)),
                  replace(b, checks=(replace(k,patch_sha256="0"*64),)),
                  replace(b, checks=(replace(k,files_sha256="0"*64),)),
                  replace(b, checks=(replace(k,revision="0"*64),))):
            self.source.value = c
            self.denied(self.center.register, "task1")

    def test_grant_validation_and_exact_registry(self):
        b = self.source.value
        for data in (dict(expires=True), dict(expires=100), dict(revision="A"*64), dict(task="other"),
                     dict(paths=["code.py","code.py"]), dict(paths=["../code.py"]), dict(operations=["read"]),
                     dict(operations=["write","exec"]), dict(unverified="extra")):
            self.source.value = replace(b, grant=dict(b.grant, **data))
            self.denied(self.center.register, "task1")
        self.source.value = b
        for result in (False, None, 1):
            self.source.allowed = result
            self.denied(self.center.register, "task1")

    def test_durable_revocation_before_registration_and_after_decision(self):
        self.center.revoke("unused")
        self.center = self.open()
        self.source.value = fixture("unused")
        self.denied(self.center.register, "unused")
        self.source.value = fixture()
        v = self.ticket()
        self.click(v)
        self.center.revoke(v.task)
        self.center = self.open()
        self.denied(self.use, v)
        self.denied(self.center.register, v.task)

    def test_policy_rechecked_for_consume(self):
        v = self.ticket()
        self.click(v)
        self.source.allowed = False
        self.denied(self.use, v)
        self.source.allowed = True
        self.clock.value = 150
        self.denied(self.use, v)

    def test_expiry_rechecked_after_verifier(self):
        for cutoff in (145, 150):
            v = self.ticket() if cutoff == 145 else v
            self.clock.value = 100
            self.identity.after = lambda: setattr(self.clock, "value", cutoff)
            self.denied(self.click, v)
            self.denied(self.use, v)

    def test_backwards_and_invalid_clocks(self):
        v = self.ticket()
        for now in (99, True, None, -1, 100.0):
            self.clock.value = now
            self.denied(self.click, v)
        self.clock.value = 100
        self.identity.after = lambda: setattr(self.clock, "value", 99)
        self.denied(self.click, v)

    def test_one_event_cannot_confirm_two_tasks(self):
        v = self.ticket()
        self.click(v)
        self.source.value = fixture("task2")
        other = self.center.register("task2")
        self.identity.event = replace(self.identity.event, task=other.task, digest=other.digest)
        self.denied(self.click, other)
        self.denied(self.use, other)
        self.identity.event = replace(self.identity.event, event_id="interaction2")
        self.click(other)

    def race(self, fn):
        barrier = threading.Barrier(2)
        def run():
            barrier.wait(timeout=5)
            try:
                fn()
                return "committed"
            except Denied:
                return "denied"
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(run) for _ in range(2)]
            self.assertEqual(sorted(j.result(timeout=10) for j in jobs), ["committed","denied"])

    def test_separate_connections_race_on_confirm_and_consume(self):
        v = self.ticket()
        self.race(lambda: self.open().decide(v.task, v.digest, "approve", b"fixture click"))
        self.race(lambda: self.open().consume(v.task, v.digest, "demo-preview"))

    def test_suppressed_adapter_exception_cannot_turn_denial_into_success(self):
        v = self.ticket()
        class Bad(Source):
            @contextmanager
            def hold(self, task):
                try:
                    yield self
                except Exception:
                    pass
        self.source = Bad()
        self.source.allowed = False
        self.center = self.open()
        self.denied(self.click, v)
        self.denied(self.use, v)

    def test_journal_never_stores_patch_or_proof(self):
        v = self.ticket()
        self.click(v)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT * FROM decisions").fetchone()
        self.assertEqual(row, ("task1",v.digest,100,100,"APPROVED",sha(b"interaction1")))
        self.assertNotIn(b"fixture click", self.path.read_bytes())
        self.assertNotIn(self.source.value.patch, self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
