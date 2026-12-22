"""Offline checks for the optional 0.8.0 module; no account or live adapter."""
import hashlib
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

from sandbox_next.sessions import Attachment, Frame, Handle, Job, Lane, Refused, Reply, Route, SessionProvider, Turn


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(b):
    return hashlib.sha256(b).hexdigest()


def attachment(data):
    return Attachment("src/fixture.py", digest(data), data)


def sample(n):
    grant = dict(owner="fixtureOwner", actor="actor" + n, task="task" + n,
                 project="project" + n, revision=digest(n.encode()), expires=201,
                 operations=["read"], paths=["src/fixture.py"])
    request = {k: grant[k] for k in ("owner", "actor", "task", "project", "revision")}
    request.update(operation="read", path="src/fixture.py")
    return grant, request


class Gate:
    """Trusted fixture identity is an object, not an actor supplied by the requester."""
    def __init__(self):
        self.allowed = {}
        self.revoked = set()
        self.blocked = set()
        self.admitted = {}
        self.accept_commit = True
        self.truth = True

    @contextmanager
    def lease(self, *, principal, route, session, scope, action, evidence, now):
        match = self.allowed.get(route.channel)
        if match is None:
            yield False
            return
        expected_route, actor, grant, request, pinned = match
        ok = (route == expected_route and principal is actor
              and wire(grant) == scope.grant and wire(request) == scope.request
              and scope.task not in self.revoked and now < grant["expires"]
              and (scope.task, action) not in self.blocked)
        if action in ("enqueue", "dispatch"):
            job = evidence.job if type(evidence) is Frame else evidence
            ok = ok and type(job) is Job and (job.attachment is None or job.attachment.data == pinned)
        if action == "commit":
            ok = ok and self.accept_commit
        if action == "open":
            ok = ok and route.parent not in self.admitted
            if ok and self.truth is True:
                self.admitted[route.parent] = session
        else:
            ok = ok and self.admitted.get(route.parent) == session
        yield self.truth if ok else False


class Port:
    def __init__(self, label):
        self.label = label
        self.calls = []
        self.entered, self.release = threading.Event(), None
        self.transform = lambda r: r

    def exchange(self, frame):
        self.calls.append(frame)
        self.entered.set()
        if self.release is not None and not self.release.wait(5):
            raise RuntimeError("fixture wait exceeded")
        response = Reply(frame.route, frame.session, frame.attempt, frame.job.name, frame.scope_sha256,
                         self.label + ":" + frame.job.prompt)
        return self.transform(response)


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.now = 200
        self.authority = Gate()
        self.pa, self.pb = object(), object()
        self.a, self.b = Port("A"), Port("B")
        self.ra, self.rb = Route("fixture", "A", "parentA"), Route("fixture", "B", "parentB")
        self.ga, self.qa = sample("A")
        self.gb, self.qb = sample("B")
        self.authority.allowed = {
            "A": (self.ra, self.pa, self.ga.copy(), self.qa.copy(), b"alpha"),
            "B": (self.rb, self.pb, self.gb.copy(), self.qb.copy(), b"beta")}
        self.lanes = (Lane(self.ra, self.a), Lane(self.rb, self.b))
        self.p = self.provider()
        self.ha = self.p.open(self.pa, "A", self.ga, self.qa)
        self.hb = self.p.open(self.pb, "B", self.gb, self.qb)

    def provider(self, lanes=None):
        return SessionProvider(account="fixture", lanes=self.lanes if lanes is None else lanes,
                               enabled=True, authority=self.authority, clock=lambda: self.now)

    def test_disabled_has_no_implicit_default(self):
        p = SessionProvider(account="fixture", lanes=self.lanes, authority=self.authority)
        with self.assertRaises(Refused):
            p.open(self.pa, "A", self.ga, self.qa)
        with self.assertRaises(Refused):
            SessionProvider(account="fixture", enabled=True, lanes=self.lanes)
        self.assertEqual(self.a.calls, [])

    def test_alias_shared_parent_shared_endpoint_and_second_account_refused(self):
        for route, port in ((replace(self.rb, channel="A"), self.b),
                            (replace(self.rb, parent="parentA"), self.b),
                            (self.rb, self.a), (replace(self.rb, account="other"), self.b)):
            with self.subTest(route=route), self.assertRaises(Refused):
                self.provider((self.lanes[0], Lane(route, port)))

    def test_owner_identity_is_not_a_wire_claim(self):
        for principal in (None, "actorA", self.pb):
            with self.subTest(principal=principal), self.assertRaises(Refused):
                self.p.enqueue(principal, self.ha, "name", "fixture")
        with self.assertRaises(Refused):
            self.p.enqueue(self.pa, Handle(), "name", "fixture")
        with self.assertRaises(Refused):
            self.provider().open(self.pa, "B", self.ga, self.qa)
        with self.assertRaises(Refused):
            self.p.open(self.pa, "A", self.ga, self.qa)

    def test_restarting_does_not_make_reserved_parent_fresh(self):
        with self.assertRaises(Refused):
            self.provider().open(self.pa, "A", self.ga, self.qa)

    def test_no_client_identity_or_grant_widening(self):
        clean = Gate()
        clean.allowed = self.authority.allowed.copy()
        self.authority = clean
        for g, q in ((dict(self.ga, expires=True), self.qa), (dict(self.ga, extra=True), self.qa),
                     (dict(self.ga, operations=["read", "read"]), self.qa),
                     (self.ga, dict(self.qa, path="../orig")), (self.ga, dict(self.qa, actor="actorB")),
                     (self.ga, dict(self.qa, operation="write")), (dict(self.ga, expires=300), self.qa),
                     (self.ga, dict(self.qa, revision="a"*64))):
            with self.subTest(), self.assertRaises(Refused):
                self.provider().open(self.pa, "A", g, q)

    def test_fifo_history_cache_and_attachment_scope(self):
        self.p.enqueue(self.pa, self.ha, "same", "uno", attachment(b"alpha"))
        self.p.enqueue(self.pa, self.ha, "next", "dos")
        self.p.enqueue(self.pb, self.hb, "same", "три", attachment(b"beta"))
        for who, h, expected in ((self.pa, self.ha, "same"), (self.pa, self.ha, "next"), (self.pb, self.hb, "same")):
            self.assertEqual(self.p.run_one(who, h), expected)
        self.assertEqual(self.a.calls[0].job.attachment.data, b"alpha")
        self.assertEqual(self.b.calls[0].job.attachment.data, b"beta")
        self.assertEqual(self.b.calls[0].prior, ())
        self.assertEqual(self.a.calls[1].prior, (Turn("same", "uno", "A:uno"),))
        self.assertEqual(self.p.answer(self.pb, self.hb, "same"), "B:три")
        self.assertEqual(self.p.answer(self.pa, self.ha, "same"), "A:uno")
        with self.assertRaises(Refused):
            self.p.answer(self.pb, self.hb, "next")
        with self.assertRaises(Refused):
            self.p.history(self.pb, self.ha)
        with self.assertRaises(Refused):
            self.p.enqueue(self.pa, self.ha, "same", "do not replay")

    def test_reject_foreign_unpinned_or_mutable_attachment(self):
        good = attachment(b"alpha")
        for a in (attachment(b"beta"), replace(good, path="../orig"),
                  replace(good, sha256="0"*64), replace(good, data=bytearray(b"alpha"))):
            with self.subTest(), self.assertRaises(Refused):
                self.p.enqueue(self.pa, self.ha, "x", "text", a)
        self.p.enqueue(self.pa, self.ha, "x", "text", good)
        self.assertEqual(self.p.run_one(self.pa, self.ha), "x")

    def test_shared_id_distinct_channels_run_concurrently(self):
        self.a.release, self.b.release = threading.Event(), threading.Event()
        self.p.enqueue(self.pa, self.ha, "id", "first")
        self.p.enqueue(self.pb, self.hb, "id", "second")
        with ThreadPoolExecutor(2) as pool:
            fa = pool.submit(self.p.run_one, self.pa, self.ha)
            fb = pool.submit(self.p.run_one, self.pb, self.hb)
            try:
                self.assertTrue(self.a.entered.wait(3) and self.b.entered.wait(3))
                with self.assertRaises(Refused):
                    self.p.run_one(self.pa, self.ha)
            finally:
                self.b.release.set()
                self.a.release.set()
            self.assertEqual([fa.result(3), fb.result(3)], ["id", "id"])
        self.assertEqual(self.p.history(self.pa, self.ha), (Turn("id", "first", "A:first"),))
        self.assertEqual(self.p.history(self.pb, self.hb), (Turn("id", "second", "B:second"),))

    def test_queued_cancel_is_local_fifo_and_cannot_replay_id(self):
        for k in ("cancelled", "kept"):
            self.p.enqueue(self.pa, self.ha, k, k)
        self.p.enqueue(self.pb, self.hb, "cancelled", "other")
        with self.assertRaises(Refused):
            self.p.cancel(self.pb, self.ha, "cancelled")
        self.p.cancel(self.pa, self.ha, "cancelled")
        with self.assertRaises(Refused):
            self.p.enqueue(self.pa, self.ha, "cancelled", "retry")
        self.assertEqual(self.p.run_one(self.pa, self.ha), "kept")
        self.assertEqual(self.p.run_one(self.pb, self.hb), "cancelled")
        self.assertEqual([f.job.name for f in self.a.calls], ["kept"])

    def test_active_cancel_quarantines_even_after_late_success(self):
        self.a.release = threading.Event()
        self.p.enqueue(self.pa, self.ha, "x", "cancel me")
        self.p.enqueue(self.pa, self.ha, "y", "never send")
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.p.run_one, self.pa, self.ha)
            try:
                self.assertTrue(self.a.entered.wait(3))
                self.p.cancel(self.pa, self.ha, "x")
                self.p.enqueue(self.pb, self.hb, "x", "alive")
                self.assertEqual(self.p.run_one(self.pb, self.hb), "x")
            finally:
                self.a.release.set()
            with self.assertRaises(Refused):
                pending.result(3)
        for f in (lambda: self.p.answer(self.pa, self.ha, "x"),
                  lambda: self.p.run_one(self.pa, self.ha), lambda: self.p.history(self.pa, self.ha)):
            with self.assertRaises(Refused):
                f()
        self.assertEqual(len(self.a.calls), 1)

    def test_failure_is_sanitized_and_does_not_pop_sibling(self):
        def fail(_):
            raise OSError("private fixture detail")
        self.a.transform = fail
        self.p.enqueue(self.pa, self.ha, "x", "one")
        self.p.enqueue(self.pb, self.hb, "x", "two")
        with self.assertRaises(Refused) as cm:
            self.p.run_one(self.pa, self.ha)
        self.assertNotIn("private", str(cm.exception))
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        self.assertEqual(len(self.a.calls), 1)
        self.assertEqual(self.p.run_one(self.pb, self.hb), "x")

    def test_bad_reply_bindings_and_shape_never_enter_cache(self):
        for changes in (dict(route=self.rb), dict(session="stale"), dict(attempt="old"), dict(job="wrong"),
                        dict(scope_sha256="0"*64), dict(text=""), dict(text="\ud800")):
            self.authority = Gate()
            self.authority.allowed["A"] = (self.ra, self.pa, self.ga.copy(), self.qa.copy(), b"alpha")
            p = self.provider()
            h = p.open(self.pa, "A", self.ga, self.qa)
            self.a.transform = lambda r: replace(r, **changes)
            p.enqueue(self.pa, h, "x", "fixture")
            with self.subTest(changes=changes):
                with self.assertRaises(Refused):
                    p.run_one(self.pa, h)
                with self.assertRaises(Refused):
                    p.answer(self.pa, h, "x")

    def test_previous_real_reply_refused_during_next_job(self):
        saved = []
        self.a.transform = lambda r: saved.append(r) or r
        self.p.enqueue(self.pa, self.ha, "one", "first")
        self.p.run_one(self.pa, self.ha)
        self.a.transform = lambda _: saved[0]
        self.p.enqueue(self.pa, self.ha, "two", "second")
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        with self.assertRaises(Refused):
            self.p.answer(self.pa, self.ha, "two")
        self.assertEqual(len(self.a.calls), 2)

    def test_revoke_after_dispatch_rejects_late_reply_and_new_instance(self):
        def revoke(reply):
            self.authority.revoked.add("taskA")
            return reply
        self.a.transform = revoke
        self.p.enqueue(self.pa, self.ha, "x", "fixture")
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        with self.assertRaises(Refused):
            self.p.answer(self.pa, self.ha, "x")
        with self.assertRaises(Refused):
            self.provider().open(self.pa, "A", self.ga, self.qa)
        self.p.enqueue(self.pb, self.hb, "x", "fixture")
        self.assertEqual(self.p.run_one(self.pb, self.hb), "x")

    def test_expired_at_completion_no_cache_even_if_clock_restored(self):
        def expire(reply):
            self.now = 201
            return reply
        self.a.transform = expire
        self.p.enqueue(self.pa, self.ha, "x", "fixture")
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        self.now = 200
        with self.assertRaises(Refused):
            self.p.answer(self.pa, self.ha, "x")

    def test_revocation_rechecked_on_cached_result(self):
        self.p.enqueue(self.pa, self.ha, "x", "value")
        self.p.run_one(self.pa, self.ha)
        self.authority.revoked.add("taskA")
        with self.assertRaises(Refused):
            self.p.answer(self.pa, self.ha, "x")
        with self.assertRaises(Refused):
            self.p.history(self.pa, self.ha)

    def test_unverified_dispatch_never_calls_endpoint(self):
        self.p.enqueue(self.pa, self.ha, "x", "fixture")
        self.authority.blocked.add(("taskA", "dispatch"))
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        self.assertEqual(self.a.calls, [])
        self.authority.blocked.clear()
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)

    def test_truthy_non_bool_and_unverified_receipt_are_not_controls(self):
        self.authority.truth = 1
        with self.assertRaises(Refused):
            self.p.enqueue(self.pa, self.ha, "x", "fixture")
        self.authority.truth = True
        self.p.enqueue(self.pa, self.ha, "x", "fixture")
        self.authority.accept_commit = False
        with self.assertRaises(Refused):
            self.p.run_one(self.pa, self.ha)
        self.authority.accept_commit = True
        with self.assertRaises(Refused):
            self.p.answer(self.pa, self.ha, "x")

    def test_mapped_grant_snapshot_is_not_caller_mutable(self):
        self.ga.update(actor="someoneElse", expires=999999)
        self.qa["path"] = "elsewhere"
        self.p.enqueue(self.pa, self.ha, "x", "fixture")
        self.assertEqual(self.p.run_one(self.pa, self.ha), "x")
        with self.assertRaises(Refused):
            self.p.open(self.pa, "A", self.ga, self.qa)


if __name__ == "__main__":
    unittest.main()
