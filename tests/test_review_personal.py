"""A093: local browser-view and response contracts, NOT a live Bridge test.

Only the actual pure A039 and A041 modules are imported. A bounded synthetic
observation, verifier and clock stand in for all platform-facing operations.
"""
from dataclasses import replace
from hashlib import sha256
import json
import unittest

from autopilot import browser_calibration as view
from autopilot import reply_correlation as replies


class ReadOnlySample:
    """No browser instance, mutating port, transport or user data."""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []

    def observe(self, *, request_id, input_digest, deadline_ms):
        self.calls.append((request_id, input_digest, deadline_ms))
        return self.snapshot


class PersonalViewContract(unittest.TestCase):
    def setUp(self):
        self.target = view.BrowserTarget(
            "profile-A", "https://review.invalid", "window-A", "chat-A",
            "plugin-A", "https://review.invalid/chat/A", "browser-A", "tab-A",
        )
        self.parameters = {
            "authorized": True, "request_id": "read-1",
            "input_digest": sha256(b"synthetic exercise").hexdigest(), "timeout_ms": 50,
        }
        self.sample = view.BrowserObservation(
            self.target, "read-1", self.parameters["input_digest"], 100,
            True, True, True, True, 1, True, False, b"fixture-observation",
        )
        self.claims = view.CalibrationClaims()
        self.observer = ReadOnlySample(self.sample)

    def calibrate(self, **overrides):
        snapshot = self.observer.snapshot
        expected = view.observation_payload(snapshot)
        calibrator = view.BrowserCalibrator(
            self.observer, clock_ms=lambda: 100, claim_once=self.claims,
            verify=lambda data, marker: (data, marker) == (expected, b"fixture-observation"),
        )
        return calibrator.calibrate(self.target, **(self.parameters | overrides))

    def test_exact_view_is_observed_only_once(self):
        result = self.calibrate()
        self.assertEqual(result.target, self.target)
        self.assertEqual(result.evidence_digest, sha256(view.observation_payload(self.sample)).hexdigest())
        with self.assertRaises(view.CalibrationReplay):
            self.calibrate()
        self.assertEqual(self.observer.calls, [("read-1", self.parameters["input_digest"], 150)])

    def test_no_user_consent_no_observation(self):
        with self.assertRaises(view.CalibrationDenied):
            self.calibrate(authorized=False)
        self.assertFalse(self.observer.calls)

    def test_busy_or_unavailable_view_never_becomes_ready(self):
        changes = ({"chat_busy": True}, {"draft_empty": False}, {"window_active": False},
                   {"tab_active": False}, {"authenticated": False}, {"plugin_enabled": False},
                   {"selected_plugin_count": 0}, {"selected_plugin_count": 2})
        for i, patch in enumerate(changes):
            with self.subTest(patch=patch):
                rid = f"view-{i}"
                self.observer.snapshot = replace(self.sample, request_id=rid, **patch)
                with self.assertRaises(view.CalibrationDenied):
                    self.calibrate(request_id=rid)
        self.assertEqual(len(self.observer.calls), len(changes))

    def test_exact_destination_required(self):
        for key, value in (("chat_key", "chat-B"), ("profile_id", "profile-B"),
                           ("plugin_id", "plugin-B"), ("window_id", "window-B"),
                           ("tab_id", "tab-B"), ("address", "https://review.invalid/chat/B")):
            with self.subTest(key=key):
                rid = "route-" + key
                other = replace(self.target, **{key: value})
                self.observer.snapshot = replace(self.sample, target=other, request_id=rid)
                with self.assertRaises(view.CalibrationDenied):
                    self.calibrate(request_id=rid)

    def test_stale_read_is_not_retried(self):
        self.observer.snapshot = replace(self.sample, observed_ms=99)
        with self.assertRaises(view.CalibrationDenied):
            self.calibrate()
        with self.assertRaises(view.CalibrationReplay):
            self.calibrate()
        self.assertEqual(len(self.observer.calls), 1)


class PersonalReplyContract(unittest.TestCase):
    def setUp(self):
        self.request = dict(task_id="task1", stage_id="stage1", attempt_id="trial1",
                            request_id="req1", input_digest=sha256(b"question").hexdigest())
        route = dict(profile_id="p1", chat_key="chat1", window_id="w1",
                     plugin_id="plugin1", session_id="s1", address="https://review.invalid/a")
        self.target = dict(route, sent_message_id="sent1")
        self.body = "тестовый результат".encode("utf-8")
        self.response = {
            **self.request, **route, "reply_to": "sent1", "message_id": "reply1",
            "role": "assistant", "final": True, "status": "SUCCEEDED",
            "body_digest": sha256(self.body).hexdigest(), "signature": b"fixture-reply",
        }
        self.canonical = b"autopilot.a041.response.v1\0" + json.dumps(
            {k: v for k, v in self.response.items() if k != "signature"},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode()
        self.args = dict(
            expected=self.request, response=self.response, target=self.target, body=self.body,
            verify=lambda raw, marker: (raw, marker) == (self.canonical, b"fixture-reply"),
            now_ms=90, deadline_ms=100, max_bytes=len(self.body),
            authorized=True, draft_clear=True, cancelled=False,
        )

    def correlate(self, **overrides):
        return replies.correlate_response(**(self.args | overrides))

    def test_one_collection_even_on_duplicate_delivery(self):
        first = self.correlate()
        self.assertEqual(first.receipt_digest, sha256(self.canonical).hexdigest())
        self.assertEqual(first.next_action, "COLLECT")
        replay = self.correlate(previous_receipt_digest=first.receipt_digest)
        self.assertTrue(replay.replayed)
        self.assertIsNone(replay.next_action)
        self.assertEqual(replay.body_digest, first.body_digest)

    def test_unrelated_or_incomplete_reply_is_not_collected(self):
        for key, val in (("request_id", "req2"), ("session_id", "s2"), ("chat_key", "chat2"),
                         ("profile_id", "p2"), ("plugin_id", "plugin2"), ("reply_to", "sent2")):
            with self.subTest(key=key), self.assertRaises(replies.CorrelationConflict):
                self.correlate(response=self.response | {key: val})
        with self.assertRaises(replies.CorrelationDenied):
            self.correlate(response=self.response | {"final": False})
        with self.assertRaises(replies.CorrelationConflict):
            self.correlate(body=b"other")

    def test_cancellation_precedes_late_success(self):
        result = self.correlate(cancelled=True)
        self.assertEqual((result.status, result.next_action), ("CANCELLED", "CANCELLED"))
        self.assertIsNone(result.receipt_digest)

    def test_timeout_or_missing_evidence_does_not_authorize_another_send(self):
        def slow(*args):
            raise TimeoutError

        for changes in (dict(response=None, body=None), dict(now_ms=100), dict(verify=slow)):
            with self.subTest(kind=tuple(changes)):
                result = self.correlate(**changes)
                self.assertEqual((result.status, result.next_action), ("UNKNOWN", "NEEDS_INPUT"))
                self.assertIsNone(result.receipt_digest)


if __name__ == "__main__":
    unittest.main()
