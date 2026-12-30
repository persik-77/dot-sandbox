"""V2 transport contract. In-memory driver; no UI, processes, sleeps or I/O."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from watcher import coordinator as c, receiver_host as rh, transport as tr


LANE = rh.Lane("3", "window3", "Demo Three", "Dot Sandbox 3")
PIN = "demo:chat-3"
TEXT = "Задание job-2: Demo job\nПапка: AP100/demo/2"
REQUEST = c.Request("a" * 64, "ISSUE", "b" * 64, "demo", None, "job-2", "c" * 64)
HOLD = rh.Delivery(False, None, "HOLD")
OLD = tr.Row(7, "old-7", "user", TEXT)  # Identical text is already visible.
NEW = tr.Row(8, "msg-8", "user", TEXT)
EMPTY = tr.Snapshot(LANE, PIN, False, "", False, OLD)
PASTED = replace(EMPTY, draft=TEXT, has_draft=True)
PROOF = replace(EMPTY, row=NEW)
WRONG_CONTEXT = (
    {"pin": PIN + "0"},  # Same window and title, different conversation.
    {"lane": replace(LANE, window="window30")},
    {"lane": replace(LANE, chat_title="Demo three")},
    {"lane": replace(LANE, dot="4")},
    {"lane": replace(LANE, plugin="Dot Sandbox 30")},
)


class Driver:
    """Inject races at exact boundaries, including inside the driver's CAS."""

    def __init__(self):
        self.state = EMPTY
        self.calls = []
        self.effects = []
        self.guards = []
        self.hooks = {}
        self.return_id = NEW.message_id

    def stage(self, name):
        if name in self.hooks:
            self.hooks[name]()

    def observe(self, deadline):
        self.calls.append("observe")
        self.stage("observe")
        return self.state

    def guard(self, action, expected, deadline, allowed):
        self.calls.append(action)
        self.stage("before_" + action)
        granted = allowed()
        self.guards.append((action, granted))
        if self.state != expected or granted is not True:
            raise RuntimeError("stale snapshot or revoked action")
        if tr.time.monotonic() >= deadline:
            raise TimeoutError

    def paste(self, expected, text, deadline, allowed):
        self.guard("paste", expected, deadline, allowed)
        self.effects.append(("paste", text))
        self.state = replace(self.state, draft=text, has_draft=True)
        self.stage("after_paste")
        return True

    def press_return(self, expected, deadline, allowed):
        self.guard("return", expected, deadline, allowed)
        self.effects.append(("return", self.state.draft))
        self.state = replace(self.state, draft="", has_draft=False)
        self.stage("after_return")
        return self.return_id


class Clock:
    """Virtual time only for the port and coordinator, never for the test runner."""

    def __init__(self):
        self.now = 100.0

    def advance(self):
        self.now += 1.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now + 1000.0


def stalled():
    raise TimeoutError("driver did not return evidence")


@contextmanager
def offered(request=REQUEST, source="fixture", *, seconds=10, authorized=lambda: True):
    """Use the real request and deadline checks without dispatching a worker."""
    window = c._Window.begin(seconds, c.time.time() + 60)
    token = c._OFFER.set(c._Call(request, window, source, authorized))
    try:
        yield
    finally:
        c._OFFER.reset(token)


class Transport15(unittest.TestCase):
    def ready(self):
        driver = Driver()
        port = tr.Transport(driver, LANE, PIN, timeout_ms=1000)
        self.assertTrue(rh._ready(port.readiness(LANE), LANE))
        self.assertEqual(driver.calls, ["observe"])
        driver.calls.clear()
        return driver, port

    def pending(self):
        driver, port = self.ready()
        result = port.send(LANE, TEXT)
        self.assertIs(type(result), rh.Pending)
        self.assertRegex(result.message_id, r"\A[A-Za-z0-9_@][A-Za-z0-9_.:@-]{0,127}\Z")
        self.assertEqual(driver.effects, [("paste", TEXT), ("return", TEXT)])
        self.assertEqual(driver.guards, [("paste", True), ("return", True)])
        self.assertEqual(driver.calls.count("return"), 1)
        driver.calls.clear()
        return driver, result.message_id

    def test_foreign_draft_busy_and_wrong_context_before_input(self):
        bad = (*WRONG_CONTEXT, {"busy": True}, {"busy": None},
               {"draft": "чужой", "has_draft": True},
               {"draft": " "}, {"has_draft": True}, {"draft": None})
        for change in bad:
            with self.subTest(change=change):
                driver = Driver()
                driver.state = replace(EMPTY, **change)
                port = tr.Transport(driver, LANE, PIN)
                self.assertFalse(rh._ready(port.readiness(LANE), LANE))
                self.assertEqual(driver.calls, ["observe"])
                self.assertEqual(driver.effects, [])

    def test_change_between_readiness_and_send_blocks_paste(self):
        for change in (*WRONG_CONTEXT, {"busy": True}, {"row": NEW},
                       {"draft": TEXT, "has_draft": True}, {"has_draft": True}):
            with self.subTest(change=change):
                driver, port = self.ready()
                driver.state = replace(EMPTY, **change)
                self.assertEqual(port.send(LANE, TEXT), HOLD)
                self.assertEqual(driver.calls, ["observe"])
                self.assertEqual(driver.effects, [])
                self.assertEqual(driver.state, replace(EMPTY, **change))

    def test_change_after_paste_blocks_return_without_clearing_draft(self):
        for change in (*WRONG_CONTEXT, {"busy": True}, {"row": NEW},
                       {"draft": TEXT + " "}, {"draft": ""}, {"has_draft": False}):
            with self.subTest(change=change):
                driver, port = self.ready()
                changed = replace(PASTED, **change)
                driver.hooks["after_paste"] = lambda: setattr(driver, "state", changed)
                self.assertEqual(port.send(LANE, TEXT), HOLD)
                self.assertEqual(driver.effects, [("paste", TEXT)])
                self.assertNotIn("return", driver.calls)
                self.assertEqual(driver.state, changed)

    def test_race_at_point_of_action(self):
        for action, changed, effects in (
                ("paste", replace(EMPTY, draft="чужой", has_draft=True), []),
                ("return", replace(PASTED, pin="other"), [("paste", TEXT)])):
            with self.subTest(action=action):
                driver, port = self.ready()
                driver.hooks["before_" + action] = lambda: setattr(driver, "state", changed)
                self.assertEqual(port.send(LANE, TEXT), HOLD)
                self.assertEqual(driver.calls.count(action), 1)
                self.assertEqual(driver.state, changed)
                self.assertEqual(driver.effects, effects)

    def test_lost_reply_after_return_never_retries_or_infers_delivery(self):
        for value in (stalled, None, False, "", "bad id", "x" * 49, OLD.message_id):
            with self.subTest(value=value):
                driver, port = self.ready()
                if value is stalled:
                    driver.hooks["after_return"] = stalled
                else:
                    driver.return_id = value
                self.assertEqual(port.send(LANE, TEXT), HOLD)
                calls = driver.calls.copy()
                self.assertFalse(rh._ready(port.readiness(LANE), LANE))
                self.assertEqual(port.send(LANE, TEXT), HOLD)
                self.assertEqual(driver.calls, calls)
                self.assertEqual(driver.calls.count("return"), 1)
                self.assertEqual(driver.effects, [("paste", TEXT), ("return", TEXT)])

    def test_driver_must_check_authorization_at_both_effects(self):
        driver, port = self.ready()
        driver.paste = lambda *args: setattr(driver, "state", PASTED) or True
        self.assertEqual(port.send(LANE, TEXT), HOLD)
        self.assertNotIn("return", driver.calls)
        driver, port = self.ready()
        driver.press_return = lambda *args: NEW.message_id
        self.assertEqual(port.send(LANE, TEXT), HOLD)

    def test_deadline_is_exclusive_and_not_renewed_between_steps(self):
        for stage, count in (("observe", 0), ("after_paste", 1),
                             ("before_return", 1), ("after_return", 2)):
            with self.subTest(stage=stage):
                clock = Clock()
                with patch.object(tr, "time", clock):
                    driver, port = self.ready()
                    driver.hooks[stage] = clock.advance
                    self.assertEqual(port.send(LANE, TEXT), HOLD)
                    self.assertEqual(clock.now, 101.0)
                    self.assertEqual(len(driver.effects), count)
                    if stage == "before_return":
                        self.assertEqual(driver.guards[-1], ("return", False))

    def test_offer_revoked_or_expired_inside_driver_before_return(self):
        for revoked in (False, True):
            with self.subTest(revoked=revoked):
                clock = Clock()
                with patch.object(tr, "time", clock), patch.object(c, "time", clock):
                    approved = True

                    def interrupt():
                        nonlocal approved
                        if revoked:
                            approved = False
                        else:
                            clock.now += 0.25  # Receiver deadline before port deadline.

                    with offered(seconds=0.25, authorized=lambda: approved):
                        driver, port = self.ready()
                        driver.hooks["before_return"] = interrupt
                        self.assertEqual(port.send(LANE, TEXT), HOLD)
                        self.assertEqual(driver.guards, [("paste", True), ("return", False)])
                        self.assertEqual(driver.effects, [("paste", TEXT)])

    def test_recovery_proof_is_bound_to_request_source_pin_and_text(self):
        for request, source, pin, text in (
                (REQUEST, "fixture", PIN, TEXT),
                (replace(REQUEST, digest="d" * 64), "fixture", PIN, TEXT),
                (REQUEST, "another", PIN, TEXT),
                (REQUEST, "fixture", PIN + "0", TEXT),
                (REQUEST, "fixture", PIN, TEXT + "x")):
            with self.subTest(request=request, source=source, pin=pin, text=text):
                with offered():
                    driver, message_id = self.pending()
                # Even a row matching the NEW arguments cannot prove the old send.
                driver.state = replace(PROOF, pin=pin, row=replace(NEW, text=text))
                with offered(request, source):
                    reopened = tr.Transport(driver, LANE, pin)
                    proof = reopened.confirm(request, LANE, text, message_id)
                if (request, source, pin, text) == (REQUEST, "fixture", PIN, TEXT):
                    self.assertEqual(proof, rh.Confirmation(REQUEST, message_id))
                else:
                    self.assertIsNone(proof)
                self.assertEqual(driver.calls, ["observe"])

    def test_confirmation_after_restart_requires_fresh_user_row_and_empty_input(self):
        driver, message_id = self.pending()
        driver.state = replace(PROOF, busy=True)  # The recipient is now working.
        reopened = tr.Transport(driver, LANE, PIN)
        self.assertEqual(reopened.confirm(REQUEST, LANE, TEXT, message_id),
                         rh.Confirmation(REQUEST, message_id))
        self.assertEqual(driver.calls, ["observe"])
        self.assertEqual(driver.state, replace(PROOF, busy=True))

    def test_missing_stale_or_ambiguous_proof_is_not_polled(self):
        for change in (*WRONG_CONTEXT, {"draft": " "}, {"has_draft": True},
                       {"row": None}, {"row": OLD}, {"row": replace(NEW, seq=OLD.seq)},
                       {"row": replace(NEW, role="assistant")},
                       {"row": replace(NEW, text=TEXT + "\n")},
                       {"row": replace(NEW, message_id="other")}):
            with self.subTest(change=change):
                driver, message_id = self.pending()
                driver.state = replace(PROOF, **change)
                reopened = tr.Transport(driver, LANE, PIN)
                self.assertIsNone(reopened.confirm(REQUEST, LANE, TEXT, message_id))
                driver.state = PROOF
                self.assertIsNone(reopened.confirm(REQUEST, LANE, TEXT, message_id))
                self.assertEqual(driver.calls, ["observe"])

    def test_confirmation_timeout_cannot_become_ack(self):
        clock = Clock()
        for hook in (stalled, clock.advance):
            with self.subTest(hook=hook), patch.object(tr, "time", clock):
                driver, message_id = self.pending()
                driver.state = PROOF
                driver.hooks["observe"] = hook
                reopened = tr.Transport(driver, LANE, PIN, timeout_ms=1000)
                self.assertIsNone(reopened.confirm(REQUEST, LANE, TEXT, message_id))
                self.assertEqual(driver.calls, ["observe"])
