"""A038 offline tests: no sockets, launchers, accounts, files or wall clock."""

from dataclasses import FrozenInstanceError, replace
import unittest

from autopilot.contracts import CheckStatus
from autopilot.tunnel_status import (
    ConnectProbe, Readiness, TunnelConflict, TunnelDenied, TunnelError,
    TunnelReadiness, TunnelSession,
)


class Rejected(Exception):
    """Stand-in for the exception raised by the existing Core readiness call."""


class FakeCore:
    def __init__(self, session):
        self.live = session
        self.health = True
        self.calls = []
        self.deadlines = []
        self.after = None

    def observe(self):
        self.calls.append("observe")
        if isinstance(self.live, Exception):
            raise self.live
        return self.live

    def ready(self, port):
        self.calls.append(("ready", port))
        if self.after is not None:
            self.after()
        if isinstance(self.health, Exception):
            raise self.health
        return self.health

    def run_until(self, deadline, function):
        self.deadlines.append(deadline)
        return function()


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        self.pin = TunnelSession("run-test", "owner-1", 42, "729",
                                 "http://127.0.0.1:3210/")
        self.backend = FakeCore(replace(self.pin))
        self.adapter = ConnectProbe(self.backend.observe, self.backend.ready,
                                    self.backend.run_until, Rejected)
        self.gate = self.make_gate()

    def make_gate(self, *, times=None, budget=50):
        clock = (lambda: 10) if times is None else iter(times).__next__
        return TunnelReadiness(probe=self.adapter, clock_ms=clock, max_requests=budget)

    def check(self, key="q-1", gate=None, **options):
        request = dict(request_id=key, expected=self.pin, deadline_ms=20)
        return (gate or self.gate).check(**(request | options))

    def test_exact_pinned_instance_before_and_after_a_single_call(self):
        result = self.check(gate=self.make_gate(times=[10, 11, 12, 19]))
        self.assertEqual(result, Readiness("q-1", "run-test", "owner-1",
                                           CheckStatus.PASSED, "ready", 19))
        self.assertTrue(result)
        self.assertEqual(self.backend.calls, ["observe", ("ready", 3210), "observe"])
        self.assertEqual(self.backend.deadlines, [20, 20, 20])
        self.assertNotIn("3210", repr(result) + repr(self.pin))
        with self.assertRaises(FrozenInstanceError):
            result.status = CheckStatus.FAILED

    def test_listener_is_literal_loopback_with_valid_port_only(self):
        for url in (
            "https://127.0.0.1:1", "http://localhost:80", "http://[::1]:80",
            "http://127.0.0.1:80@other", "http://127.0.0.1:80/extra",
            "http://127.0.0.1:0", "http://127.0.0.1:01", "http://127.0.0.1:65536",
            "http://127.0.0.1:80\n", "http://127.0.0.1:1?query", "/private/item", None,
        ):
            with self.subTest(url=url), self.assertRaises(TunnelDenied) as cm:
                replace(self.pin, health_url=url)
            self.assertNotIn("/private/", str(cm.exception))
        for port in (1, 65535):
            target = replace(self.pin, health_url=f"http://127.0.0.1:{port}")
            self.assertEqual(target.port, port)
        self.assertEqual(self.backend.calls, [])

    def test_invalid_inputs_cannot_reach_an_observer(self):
        for change in ({"pid": True}, {"pid": 1}, {"start": None}, {"start": "1/2"},
                       {"owner_id": "../foreign"}, {"session_id": "wrong-label"}):
            with self.subTest(change=change), self.assertRaises(TunnelError):
                replace(self.pin, **change)
        for option in ({"request_id": "bad/path"}, {"expected": {}}, {"deadline_ms": True},
                       {"deadline_ms": -1}, {"deadline_ms": 2**63}):
            with self.subTest(option=option), self.assertRaises(TunnelError):
                self.check(**option)
        with self.assertRaises(TunnelError):
            self.make_gate(budget=False)
        with self.assertRaises(TunnelError):
            replace(self.adapter, rejected=Exception)
        self.assertEqual(self.backend.calls, [])

    def test_inactive_session_and_foreign_owner_prevent_probe(self):
        for index, change in enumerate((
            {"owner_id": "other"}, {"session_id": "run-other"}, {"pid": 43},
            {"start": "730"}, {"health_url": "http://127.0.0.1:3211"},
        )):
            with self.subTest(change=change):
                self.backend.live = replace(self.pin, **change)
                result = self.check(str(index))
                self.assertEqual((result.status, result.reason),
                                 (CheckStatus.FAILED, "session_mismatch"))
                self.assertFalse(result)
        self.backend.live = None
        self.assertEqual(self.check().reason, "inactive")
        self.assertEqual(self.backend.calls, ["observe"] * 6)

    def test_process_exit_or_pid_reuse_invalidates_in_flight_success(self):
        for index, live in enumerate((None, replace(self.pin, start="731"),
                                      replace(self.pin, owner_id="other"))):
            with self.subTest(live=live):
                self.backend.live = self.pin
                self.backend.after = lambda: setattr(self.backend, "live", live)
                self.assertFalse(self.check(str(index)))
        self.assertEqual(self.backend.calls.count(("ready", 3210)), 3)

    def test_core_denial_timeout_and_transport_failure_are_not_retried(self):
        private = "/private/never-echo"
        for index, (failure, status, reason) in enumerate((
            (Rejected(private), CheckStatus.FAILED, "denied"),
            (PermissionError(private), CheckStatus.FAILED, "denied"),
            (TimeoutError(private), CheckStatus.UNAVAILABLE, "timeout"),
            (ConnectionError(private), CheckStatus.UNAVAILABLE, "unavailable"),
            (RuntimeError(private), CheckStatus.INCONCLUSIVE, "invalid_observation"),
            (False, CheckStatus.UNAVAILABLE, "not_ready"),
        )):
            with self.subTest(reason=reason):
                self.backend.calls.clear()
                self.backend.health = failure
                result = self.check(str(index))
                self.assertEqual((result.status, result.reason), (status, reason))
                self.assertFalse(result)
                self.assertNotIn(private, repr(result))
                with self.assertRaises(TunnelConflict):
                    self.check(str(index))
                self.assertEqual(self.backend.calls, ["observe", ("ready", 3210)])

    def test_deadline_is_exclusive_before_during_and_after_probe(self):
        for times, calls in (([20], 0), ([10, 20], 1), ([10, 11, 20], 2),
                             ([10, 11, 12, 20], 3)):
            with self.subTest(times=times):
                self.backend.calls.clear()
                result = self.check(gate=self.make_gate(times=times))
                self.assertEqual((result.status, result.reason),
                                 (CheckStatus.UNAVAILABLE, "timeout"))
                self.assertEqual(len(self.backend.calls), calls)

    def test_unmeasurable_or_backward_clock_never_passes(self):
        for times in ([True], [-1], [10, 9], [10, 11, 10], [10, 11, 15, 14]):
            with self.subTest(times=times):
                result = self.check(gate=self.make_gate(times=times))
                self.assertEqual(result.status, CheckStatus.INCONCLUSIVE)

    def test_consumed_success_cannot_be_replayed_or_rebound(self):
        gate = self.make_gate(budget=2)
        self.assertTrue(self.check(gate=gate))
        for pin in (self.pin, replace(self.pin, owner_id="new")):
            with self.assertRaises(TunnelConflict):
                self.check(gate=gate, expected=pin)
        self.backend.health = False
        self.assertFalse(self.check("q-2", gate))
        with self.assertRaises(TunnelDenied):
            self.check("q-3", gate)
        self.assertEqual(self.backend.calls.count(("ready", 3210)), 2)

    def test_reentrant_probe_is_not_a_second_grant(self):
        def nested_check():
            with self.assertRaises(TunnelConflict):
                self.check("other")
        self.backend.after = nested_check
        self.assertTrue(self.check())
        self.assertEqual(self.backend.calls.count(("ready", 3210)), 1)

    def test_foreign_draft_is_neither_a_live_session_nor_health_evidence(self):
        # A038 has no browser API. Unrelated chat material is never interpreted.
        foreign = {"session_id": self.pin.session_id, "foreign_draft": "/private/text"}
        self.backend.live = foreign
        result = self.check()
        self.assertEqual(result.reason, "invalid_session")
        self.assertNotIn("/private/", repr(result))
        self.assertEqual(self.backend.calls, ["observe"])
        self.backend.live = self.pin
        self.backend.health = foreign
        self.assertEqual(self.check("q-2").reason, "invalid_readiness")

    def test_upstream_bad_signature_denial_is_final_and_claims_are_untrusted(self):
        # Signature validation belongs upstream. No locally invented signature.
        self.backend.live = PermissionError("invalid signature: /private/data")
        denied = self.check()
        self.assertEqual(denied.reason, "denied")
        self.assertNotIn("/private/", repr(denied))
        self.assertEqual(self.backend.calls, ["observe"])
        self.backend.live = self.pin
        for index, forged in enumerate((1, "ready", None, denied,
                                        {"ready": True, "signature": "invalid"})):
            with self.subTest(index=index):
                self.backend.health = forged
                result = self.check(str(index))
                self.assertEqual(result.status, CheckStatus.INCONCLUSIVE)
                self.assertEqual(result.reason, "invalid_readiness")


if __name__ == "__main__":
    unittest.main()
