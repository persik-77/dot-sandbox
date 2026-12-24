"""A039: offline, independently pinned snapshots. No real UI or signing keys."""

from dataclasses import FrozenInstanceError, asdict, replace
import hashlib
import json
import unittest

from autopilot.browser_calibration import (
    BrowserCalibrator, BrowserObservation, BrowserTarget, Calibration,
    CalibrationClaims, CalibrationDenied, CalibrationError, CalibrationReplay,
    CalibrationTimeout, CalibrationUnavailable, observation_payload,
)


def expected_payload(sample):
    """Fixture encoder independent of the production verification callback."""
    body = asdict(sample)
    del body["signature"]
    record = {"domain": "autopilot.browser-observation.v1", "observation": body}
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


class CapturedView:
    def __init__(self, sample):
        self.sample = sample
        self.failure = None
        self.calls = []

    def observe(self, *, request_id, input_digest, deadline_ms):
        self.calls.append((request_id, input_digest, deadline_ms))
        if self.failure:
            raise self.failure
        return self.sample


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.target = BrowserTarget(
            profile_id="p1", origin="https://chat.example", window_id="w1",
            chat_key="c1", plugin_id="sandbox-3", address="https://chat.example/chat/c1",
            browser_id="browser-1", tab_id="t1",
        )
        self.sample = BrowserObservation(
            target=self.target, request_id="r1", input_digest="a" * 64, observed_ms=1000,
            authenticated=True, window_active=True, tab_active=True, plugin_enabled=True,
            selected_plugin_count=1, draft_empty=True, chat_busy=False,
            signature=b"fixture-attestation",
        )
        self.source = CapturedView(self.sample)
        self.options = dict(authorized=True, request_id="r1", input_digest="a" * 64,
                            timeout_ms=100)
        self.checks = []
        self.calibrator = self.make()

    def make(self, **changes):
        def verify(payload, signature):
            self.checks.append((payload, signature))
            return (payload, signature) == (expected_payload(self.sample), self.sample.signature)

        ports = dict(observer=self.source, verify=verify, clock_ms=lambda: 1000,
                     claim_once=CalibrationClaims())
        return BrowserCalibrator(**(ports | changes))

    def read(self, calibrator=None, **changes):
        return (calibrator or self.calibrator).calibrate(self.target, **(self.options | changes))

    def test_exact_binding_deadline_and_detached_receipt(self):
        result = self.read()
        payload = expected_payload(self.sample)
        self.assertEqual(self.source.calls, [("r1", "a" * 64, 1100)])
        self.assertEqual(self.checks, [(payload, b"fixture-attestation")])
        self.assertEqual(result, Calibration(self.target, "r1", "a" * 64, 1000,
                                             hashlib.sha256(payload).hexdigest()))
        self.assertIsNot(result.target, self.target)
        for obj in (result, self.sample, self.target):
            self.assertNotIn("chat.example", repr(obj))
            self.assertNotIn("fixture-attestation", repr(obj))
        with self.assertRaises(FrozenInstanceError):
            result.target.window_id = "other"
        with self.assertRaises(FrozenInstanceError):
            result.observed_ms = 9
        self.assertFalse(hasattr(result, "signature"))
        self.assertFalse(hasattr(result, "can_send"))

    def test_no_consent_no_claim_no_observation(self):
        for denied in (False, None, 1, "approved", object()):
            with self.subTest(value=denied), self.assertRaises(CalibrationDenied):
                self.read(authorized=denied)
        self.assertEqual(self.source.calls, [])
        self.read()

    def test_strict_ids_digests_and_budgets_before_observation(self):
        for key, invalid in (
            ("request_id", ("", "with spaces", "../private", "a\n", "a" * 129, True)),
            ("input_digest", ("a" * 63, "A" * 64, "a" * 64 + "\n", None, 1)),
            ("timeout_ms", (0, -1, 30001, 1.0, True, None)),
        ):
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaises(CalibrationError):
                    self.read(**{key: value})
        for name in ("profile_id", "chat_key", "window_id", "tab_id", "browser_id", "plugin_id"):
            for bad in ("", " ", "/private/profile", False, 2):
                with self.subTest(name=name), self.assertRaises(CalibrationError) as caught:
                    self.calibrator.calibrate(replace(self.target, **{name: bad}), **self.options)
                self.assertNotIn("/private", str(caught.exception))
        self.assertEqual(self.source.calls, [])

    def test_canonical_https_only_no_normalization(self):
        for origin in (
            "https://chat.example.evil:443", "https://chat.example/", "http://chat.example",
            "https://chat.example@evil.example", "https://a..example", "https://localhost",
            "https://127.0.0.1", "https://c\u04bbat.example", "https://xn--cht-4qa.example",
            "https://Chat.example", " https://chat.example", "https://chat.example\n",
        ):
            target = replace(self.target, origin=origin, address=origin + "/chat/c1")
            with self.subTest(origin=origin), self.assertRaises(CalibrationError):
                self.calibrator.calibrate(target, **self.options)
        for suffix in (
            ".evil/chat/c1", "@evil.example/chat/c1", ":443/chat/c1", "//chat/c1",
            "/chat/c1?", "/chat/c1#", "/chat/c1?redirect=x", "/chat/c1#other",
            "/chat/c1\n", "/chat/../c1", "/./chat/c1", "/chat/%2fc1",
            "/chat\\c1", "/chat/ c1", "/chat/c1/", "/" + "x" * 2048,
        ):
            target = replace(self.target, address=self.target.origin + suffix)
            with self.subTest(suffix=suffix), self.assertRaises(CalibrationError):
                self.calibrator.calibrate(target, **self.options)
        self.assertEqual(self.source.calls, [])

    def test_validly_attested_but_wrong_view_is_not_accepted(self):
        changes = (
            dict(browser_id="browser-2"), dict(profile_id="p2"), dict(window_id="w2"),
            dict(tab_id="t2"), dict(chat_key="C1"), dict(plugin_id="sandbox-30"),
            dict(plugin_id="Sandbox-3"), dict(address=self.target.address + "0"),
            dict(origin="https://other.example", address="https://other.example/chat/c1"),
        )
        for change in changes:
            changed = replace(self.target, **change)
            self.source.sample = replace(self.sample, target=changed)
            with self.subTest(change=change), self.assertRaisesRegex(CalibrationDenied, "target"):
                self.read(self.make(verify=lambda *args: True))

    def test_foreign_draft_busy_chat_and_ui_denials(self):
        for key, value in (
            ("draft_empty", False), ("chat_busy", True), ("authenticated", False),
            ("window_active", False), ("tab_active", False), ("plugin_enabled", False),
            ("selected_plugin_count", 0), ("selected_plugin_count", 2),
        ):
            self.source.sample = replace(self.sample, **{key: value})
            with self.subTest(key=key), self.assertRaises(CalibrationDenied):
                self.read(self.make(verify=lambda *args: True))
            self.assertIs(getattr(self.source.sample, key), value)
        self.assertEqual(len(self.source.calls), 8)

    def test_malformed_and_ambiguous_evidence_is_never_coerced(self):
        class Trap(str):
            def __eq__(self, other):
                raise AssertionError("equality hook")

            def __bool__(self):
                raise AssertionError("truth hook")

        for raw in (
            None, {}, asdict(self.sample), object(), BrowserObservation.__new__(BrowserObservation),
            replace(self.sample, request_id=Trap("r1")),
            replace(self.sample, target=replace(self.target, chat_key=Trap("c1"))),
            replace(self.sample, authenticated=1), replace(self.sample, window_active="yes"),
            replace(self.sample, draft_empty=Trap("yes")), replace(self.sample, chat_busy=0),
            replace(self.sample, selected_plugin_count=True), replace(self.sample, observed_ms=True),
            replace(self.sample, signature=bytearray(b"bad")),
            replace(self.sample, signature=b"x" * 4097),
        ):
            self.source.sample = raw
            with self.subTest(kind=type(raw)), self.assertRaises(CalibrationError):
                self.read(self.make())
        self.assertEqual(self.checks, [])

    def test_invalid_missing_or_tampered_signature(self):
        self.assertEqual(observation_payload(replace(self.sample, signature=b"")),
                         expected_payload(self.sample))
        for bad in (b"", b"bad", b"fixture-attestation\x00"):
            self.source.sample = replace(self.sample, signature=bad)
            with self.assertRaisesRegex(CalibrationDenied, "signature"):
                self.read(self.make())
        # A previously accepted signature cannot cover a changed timestamp,
        # even one within the otherwise acceptable interval.
        self.source.sample = replace(self.sample, observed_ms=1001)
        clock = iter((1000, 1000, 1001)).__next__
        with self.assertRaisesRegex(CalibrationDenied, "signature"):
            self.read(self.make(clock_ms=clock))

    def test_altered_profile_cannot_use_an_old_signature_or_refund_a_claim(self):
        changed = replace(self.target, profile_id="p2")
        self.source.sample = replace(self.sample, target=changed)
        # Even if the coordinator now approves p2, the signature was for p1.
        with self.assertRaisesRegex(CalibrationDenied, "signature"):
            self.calibrator.calibrate(changed, **self.options)
        self.source.sample = self.sample
        with self.assertRaises(CalibrationReplay):
            self.read()
        self.assertEqual(len(self.source.calls), 1)

    def test_request_is_reserved_before_observer_can_reenter(self):
        claims = CalibrationClaims()
        nested = self.make(claim_once=claims)

        class Reentrant:
            def observe(inner, **request):
                with self.assertRaises(CalibrationReplay):
                    self.read(nested)
                return self.source.observe(**request)

        self.read(self.make(observer=Reentrant(), claim_once=claims))
        self.assertEqual(len(self.source.calls), 1)

    def test_verifier_and_claim_require_exact_true(self):
        for decision in (1, "yes", None, False):
            with self.subTest(decision=decision), self.assertRaises(CalibrationDenied):
                self.read(self.make(verify=lambda *args: decision))
            count = len(self.source.calls)
            with self.assertRaises(CalibrationError):
                self.read(self.make(claim_once=lambda request: decision))
            self.assertEqual(len(self.source.calls), count)
        for port in ("verify", "clock_ms", "claim_once"):
            with self.subTest(port=port), self.assertRaises(CalibrationError):
                self.make(**{port: None})

    def test_replay_rejected_before_second_read_even_for_different_inputs(self):
        claims = CalibrationClaims(capacity=1)
        self.read(self.make(claim_once=claims))
        second = self.make(claim_once=claims)
        for digest in ("a" * 64, "b" * 64):
            with self.assertRaises(CalibrationReplay):
                self.read(second, input_digest=digest)
        with self.assertRaises(CalibrationUnavailable):
            self.read(second, request_id="r2")
        with self.assertRaises(CalibrationReplay):
            self.read(second)
        self.assertEqual(len(self.source.calls), 1)

    def test_request_or_input_replay_from_observer(self):
        for change in (dict(request_id="r2"), dict(input_digest="b" * 64)):
            with self.assertRaisesRegex(CalibrationDenied, "another request"):
                self.read(self.make(), **change)
        self.assertEqual(self.checks, [])

    def test_read_fails_closed_redacts_and_spends_request(self):
        for cause, error in (
            (PermissionError, CalibrationDenied), (TimeoutError, CalibrationTimeout),
            (RuntimeError, CalibrationUnavailable),
        ):
            self.source.failure = cause("private /home/owner/draft")
            calibrator = self.make()
            with self.assertRaises(error) as caught:
                self.read(calibrator)
            self.assertNotIn("/home", str(caught.exception))
            self.assertIsNone(caught.exception.__context__)
            self.source.failure = None
            with self.assertRaises(CalibrationReplay):
                self.read(calibrator)
        self.assertEqual(len(self.source.calls), 3)
        self.assertEqual(self.checks, [])

    def test_dependency_failure_does_not_expose_private_messages(self):
        def unavailable(*args):
            raise RuntimeError("/private/session")

        for port in ("verify", "clock_ms", "claim_once"):
            with self.assertRaises(CalibrationUnavailable) as caught:
                self.read(self.make(**{port: unavailable}))
            self.assertNotIn("/private", str(caught.exception))
            self.assertIsNone(caught.exception.__context__)
        self.assertEqual(len(self.source.calls), 1)

    def test_time_budget_covers_claim_read_and_verification(self):
        for times in ((1000, 1100), (1000, 1000, 1100), (1000, 1000, 1001, 1100)):
            with self.subTest(times=times), self.assertRaises(CalibrationTimeout):
                self.read(self.make(clock_ms=iter(times).__next__))
        self.assertEqual(len(self.source.calls), 2)
        self.assertEqual(len(self.checks), 1)
        self.read(self.make(clock_ms=iter((1000, 1000, 1099, 1099)).__next__))

    def test_stale_future_or_regressing_clock(self):
        for times in ((1000, 1001, 1002), (998, 999, 999)):
            with self.assertRaisesRegex(CalibrationDenied, "stale or future"):
                self.read(self.make(clock_ms=iter(times).__next__))
        for times in ((True,), (-1,), (2**63 - 1,), (1000, 999), (1000, 1000, 999)):
            with self.assertRaises(CalibrationError):
                self.read(self.make(clock_ms=iter(times).__next__))
        self.assertEqual(self.checks, [])

    def test_detaches_snapshot_before_calling_an_external_verifier(self):
        def verify(payload, signature):
            object.__setattr__(self.source.sample.target, "window_id", "removed")
            object.__setattr__(self.source.sample, "observed_ms", 0)
            return True

        result = self.read(self.make(verify=verify))
        self.assertEqual(result.target.window_id, "w1")
        self.assertEqual(result.observed_ms, 1000)


if __name__ == "__main__":
    unittest.main()
