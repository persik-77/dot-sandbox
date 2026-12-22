"""Offline Control contract tests. No socket, filesystem, network or real peer."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stdout, redirect_stderr
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import unittest

from sandbox_next.control import Control, Delivery, Observation, Peer


def request():
    return dict(owner="private_owner", actor="private_worker", project="private_project",
                task="private_task", revision="a" * 64, operation="read",
                path="private_tree/internal.py")


def grant():
    d = request()
    path = d.pop("path")
    d.pop("operation")
    return dict(d, expires=40, paths=[path, "other_private.py"], operations=["write", "read"])


class LocalFixture:
    """Trusted local host double. Emission checks in-memory authority at handoff.
    Tests do not establish real peer authentication or crash-safe revocation.
    """
    def __init__(self):
        self.conn = object()
        self.identity = Peer(self.conn, "private_owner", True, True, True)
        self.current = grant()
        self.online = True
        self.subscription = True
        self.active_grant = True
        self.isolated = True
        self.epoch = 7
        self.state = ("started", "clear", "pending")
        self.times = iter((12, 13))
        self.commit_time = 14
        self.before = lambda: None
        self.alter_observation = lambda observation: observation
        self.reply = True
        self.close_failure = False
        self.fail_observe = False
        self.opens = self.observations = self.attempts = 0
        self.outputs = []
        self.fences = []

    @contextmanager
    def open(self, connection):
        self.opens += 1
        yield self if self.online and connection is self.conn else None
        if self.close_failure:
            raise OSError("private close diagnostic")

    def peer(self):
        return self.identity

    def utc(self):
        return next(self.times)

    def observe(self, scope):
        self.observations += 1
        if self.fail_observe or not (self.isolated and self.active_grant):
            raise PermissionError("private source diagnostic")
        return self.alter_observation(Observation(scope, self.epoch, self.current, *self.state))

    def send_if_current(self, connection, fence, public_bytes):
        self.attempts += 1
        self.before()
        current_digest = sha256(json.dumps(self.current, sort_keys=True, separators=(",", ":"),
                                          ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        if not (connection is self.conn and self.identity.connection is connection
                and self.identity.authenticated is True and self.identity.local is True
                and self.identity.control_opt_in is True and self.identity.owner == fence.scope.owner
                and self.online and self.active_grant and self.isolated and self.subscription
                and fence.epoch == self.epoch and fence.grant_sha256 == current_digest
                and fence.observed_utc <= self.commit_time < fence.expires):
            return False
        self.fences.append(fence)
        if self.reply is True or isinstance(self.reply, Exception):
            self.outputs.append(public_bytes)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def send(self, req=None):
        return Control(True, self).publish(self.conn, request() if req is None else req)


class ControlTests(unittest.TestCase):
    def test_exact_canonical_projection_only(self):
        host = LocalFixture()
        self.assertIs(host.send(), Delivery.SENT)
        self.assertEqual(host.outputs, [
            b'{"event":"started","result":"pending","rights":{"read":true,"write":true},"stop":"clear","v":1}'])
        for raw in (*request().values(), "other_private.py", host.fences[0].grant_sha256):
            if raw != "read":
                self.assertNotIn(raw.encode(), host.outputs[0])
        self.assertEqual(host.fences[0].observed_utc, 13)

    def test_observe_only_no_inverse_command(self):
        host = LocalFixture()
        host.state = ("stopped", "stopped", "cancelled")
        host.current["operations"] = ["read"]
        self.assertIs(host.send(), Delivery.SENT)
        d = json.loads(host.outputs[0])
        self.assertEqual((d["event"], d["stop"], d["result"], d["rights"]["write"]),
                         ("stopped", "stopped", "cancelled", False))
        self.assertEqual(host.state, ("stopped", "stopped", "cancelled"))

    def test_lifecycle_and_unknown_not_inferred(self):
        for state in (("rights_changed", "unknown", "unknown"),
                      ("queued", "clear", "pending"), ("result_recorded", "clear", "failed"),
                      ("stop_requested", "requested", "pending")):
            with self.subTest(state=state):
                host = LocalFixture()
                host.state = state
                self.assertIs(host.send(), Delivery.SENT)
                view = json.loads(host.outputs[0])
                self.assertEqual((view["event"], view["stop"], view["result"]), state)

    def test_public_disabled_even_with_attached_host(self):
        host = LocalFixture()
        for control in (Control(), Control(host=host), Control(1, host), Control("enabled", host)):
            self.assertIs(control.publish(host.conn, {}), Delivery.DISABLED)
        self.assertEqual(host.opens, 0)
        self.assertEqual(host.outputs, [])

    def test_disconnected_missing_and_wrong_peer(self):
        host = LocalFixture()
        self.assertIs(Control(True).publish(host.conn, request()), Delivery.DISCONNECTED)
        self.assertIs(Control(True, host).publish(None, request()), Delivery.DISCONNECTED)
        self.assertIs(Control(True, host).publish(object(), request()), Delivery.DISCONNECTED)
        host.online = False
        self.assertIs(host.send(), Delivery.DISCONNECTED)
        self.assertEqual((host.observations, host.attempts), (0, 0))

    def test_no_observation_for_unverified_identity_or_no_opt_in(self):
        for changes in ({"owner": "wrong"}, {"authenticated": False}, {"local": False},
                        {"control_opt_in": False}, {"authenticated": 1}, {"connection": object()}):
            with self.subTest(changes=changes):
                host = LocalFixture()
                host.identity = replace(host.identity, **changes)
                self.assertIs(host.send(), Delivery.DENIED)
                self.assertEqual((host.observations, host.attempts, host.outputs), (0, 0, []))

    def test_request_is_not_an_authority_or_route(self):
        for delta in ({"url": "private_endpoint"}, {"authenticated": True}, {"operation": "stop"},
                      {"operation": "write"}, {"path": "../bad"}, {"path": "/root.py"},
                      {"revision": "A" * 64}, {"owner": True}, {"task": ""}):
            with self.subTest(delta=delta):
                host = LocalFixture()
                self.assertIs(host.send(request() | delta), Delivery.DENIED)
                self.assertEqual(host.opens, 0)
        for k in request():
            host = LocalFixture()
            req = request()
            del req[k]
            self.assertIs(host.send(req), Delivery.DENIED)
            self.assertEqual(host.opens, 0)

    def test_all_grant_bindings_and_shape(self):
        for k in ("owner", "actor", "task", "project", "revision"):
            host = LocalFixture()
            host.current[k] = "different"
            self.assertIs(host.send(), Delivery.DENIED, k)
            self.assertEqual(host.attempts, 0)
        for delta in ({"extra": "private"}, {"paths": []}, {"paths": ["other.py"]},
                      {"operations": ["write"]}, {"operations": ["read", "remote"]},
                      {"operations": ["read", "read"]}, {"paths": ["../x", request()["path"]]},
                      {"expires": 12}, {"expires": True}):
            host = LocalFixture()
            host.current.update(delta)
            self.assertIs(host.send(), Delivery.DENIED, delta)
            self.assertEqual(host.attempts, 0)
        for k in grant():
            host = LocalFixture()
            del host.current[k]
            self.assertIs(host.send(), Delivery.DENIED, k)
            self.assertEqual(host.outputs, [])

    def test_scope_and_epoch_bound(self):
        for alter in (lambda obs: replace(obs, scope=replace(obs.scope, task="different")),
                      lambda obs: replace(obs, epoch=True), lambda obs: replace(obs, epoch=-1),
                      lambda obs: {"text": "untrusted diagnostic"}):
            host = LocalFixture()
            host.alter_observation = alter
            self.assertIs(host.send(), Delivery.DENIED)
            self.assertEqual(host.attempts, 0)

    def test_event_fields_cannot_carry_raw_strings(self):
        for state in (("private detail", "clear", "pending"),
                      ("started", "private detail", "pending"),
                      ("started", "clear", "private detail"),
                      ("stop_requested", "clear", "failed"), ("stopped", "requested", "pending"),
                      ("result_recorded", "clear", "pending")):
            host = LocalFixture()
            host.state = state
            self.assertIs(host.send(), Delivery.DENIED)
            self.assertEqual((host.attempts, host.outputs), (0, []))

    def test_expiry_and_utc_boundaries(self):
        for clock in ((40, 40), (12, 40), (12, 11), (True, 13), (12, 13.0), (-1, 13)):
            host = LocalFixture()
            host.times = iter(clock)
            self.assertIs(host.send(), Delivery.DENIED, clock)
            self.assertEqual(host.attempts, 0)

    def test_revocation_and_rebinding_at_handoff(self):
        for change in (lambda h: setattr(h, "active_grant", False),
                       lambda h: setattr(h, "conn", object()),
                       lambda h: setattr(h, "identity", replace(h.identity, authenticated=False)),
                       lambda h: setattr(h, "identity", replace(h.identity, owner="other")),
                       lambda h: setattr(h, "epoch", 8),
                       lambda h: setattr(h, "isolated", False),
                       lambda h: setattr(h, "subscription", False),
                       lambda h: setattr(h, "online", False),
                       lambda h: h.current.update(operations=["read"]),
                       lambda h: setattr(h, "commit_time", 12),
                       lambda h: setattr(h, "commit_time", 40)):
            host = LocalFixture()
            host.before = lambda: change(host)
            self.assertIs(host.send(), Delivery.DENIED)
            self.assertEqual((host.attempts, host.outputs), (1, []))

    def test_preexisting_revocation_not_recovered_by_new_exporter(self):
        host = LocalFixture()
        host.active_grant = False
        self.assertIs(host.send(), Delivery.UNAVAILABLE)
        self.assertEqual(host.outputs, [])
        host.times = iter((15, 16))
        self.assertIs(host.send(), Delivery.UNAVAILABLE)
        self.assertEqual(host.attempts, 0)

    def test_disconnection_exception_no_leak_or_retry(self):
        host = LocalFixture()
        host.fail_observe = True
        capture = StringIO()
        with redirect_stdout(capture), redirect_stderr(capture):
            self.assertIs(host.send(), Delivery.UNAVAILABLE)
        self.assertEqual(capture.getvalue(), "")
        self.assertEqual((host.opens, host.attempts), (1, 0))
        for receipt in (None, 1, "private failure", ConnectionError("private diagnostic")):
            host = LocalFixture()
            host.reply = receipt
            self.assertIs(host.send(), Delivery.UNKNOWN)
            self.assertEqual((host.opens, host.attempts), (1, 1))
        host = LocalFixture()
        host.close_failure = True
        self.assertIs(host.send(), Delivery.UNKNOWN)
        self.assertEqual((host.attempts, len(host.outputs)), (1, 1))

    def test_false_receipt_is_not_success(self):
        host = LocalFixture()
        host.reply = False
        self.assertIs(host.send(), Delivery.DENIED)
        self.assertEqual((host.attempts, host.outputs), (1, []))


if __name__ == "__main__":
    unittest.main()
