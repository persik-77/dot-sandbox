"""Offline contract tests. No real process, pipe, listener, host API or transport."""
import copy
import threading
import unittest

from native_mcp074.private_relay import (
    RelayClient,
    RelayInterrupted,
    RelayPeerError,
    RelayStateError,
)


WAIT = 5.0  # hang guard, not a way to order the two sends
PEER = "peer-a"
RECIPIENT = "dot1"
TASK = "task-01"


def echo(req, value):
    return {"recipient": req["recipient"], "task_id": req["task_id"], "result": value}


class FakeSession:
    """An object capability handed in by the test. No global current peer/slot."""

    def __init__(self, peer, reply):
        self.peer = peer
        self.reply = reply
        self.calls = []
        self.events = []
        self.lock = threading.Lock()
        # Initialization metadata is deliberately independent of the host identity.
        self.clientInfo = {"name": PEER, "version": "fixture"}

    def authenticated_peer(self):
        with self.lock:
            self.events.append("local-attestation")
        if isinstance(self.peer, Exception):
            raise self.peer
        return self.peer

    def exchange(self, request):
        with self.lock:
            self.calls.append(copy.deepcopy(request))
            self.events.append("exchange")
        return self.reply(request)


def client(session, *, peer=PEER, recipient=RECIPIENT, task=TASK):
    return RelayClient(
        session=session, expected_peer=peer, recipient=recipient, task_id=task
    )


class PrivateRelayAcceptance(unittest.TestCase):
    def test_one_bound_request_one_result_no_duplicate(self):
        result = {"observed": "fixture"}
        session = FakeSession(PEER, lambda request: echo(request, result))
        relay = client(session)
        payload = {"note": "non-sensitive fixture"}
        self.assertEqual(relay.send(payload), result)
        self.assertEqual(session.calls, [
            {"recipient": RECIPIENT, "task_id": TASK, "payload": payload}
        ])
        self.assertIn("local-attestation", session.events[:session.events.index("exchange")])
        with self.assertRaises(RelayStateError):
            relay.send({"note": "different data still may not reuse the slot"})
        self.assertEqual(len(session.calls), 1)

    def test_explicit_null_result_is_not_a_missing_result(self):
        session = FakeSession(PEER, lambda request: echo(request, None))
        self.assertIsNone(client(session).send({"n": 1}))
        self.assertEqual(len(session.calls), 1)

    def test_session_object_cannot_be_claimed_again_even_after_completion(self):
        session = FakeSession(PEER, lambda request: echo(request, {"ok": True}))
        authorized = client(session)
        with self.assertRaises(RelayStateError):
            client(session, recipient="dot2", task="task-02")
        self.assertEqual(session.calls, [])
        self.assertEqual(authorized.send({"n": 1}), {"ok": True})
        with self.assertRaises(RelayStateError):
            client(session, recipient="dot2", task="task-02")
        self.assertEqual(session.calls, [
            {"recipient": RECIPIENT, "task_id": TASK, "payload": {"n": 1}}
        ])

    def test_wrong_local_peer_even_if_client_info_claims_expected_identity(self):
        for other in ("peer-b", PEER.upper()):
            with self.subTest(other=other):
                session = FakeSession(other, lambda req: echo(req, {"ok": True}))
                with self.assertRaises(RelayPeerError):
                    client(session).send({"clientInfo": {"name": PEER}})
                self.assertEqual(session.calls, [])

    def test_attestation_must_still_match_at_send_and_refusal_is_terminal(self):
        session = FakeSession(PEER, lambda request: echo(request, {"ok": True}))
        relay = client(session)
        session.peer = "peer-b"
        with self.assertRaises(RelayPeerError):
            relay.send({"n": 1})
        session.peer = PEER
        with self.assertRaises(RelayStateError):
            relay.send({"n": 1})
        self.assertEqual(session.calls, [])

    def test_missing_or_unavailable_attestation_never_sends(self):
        for attestation in (None, "", OSError("no attestation")):
            with self.subTest(attestation=repr(attestation)):
                session = FakeSession(attestation, lambda req: echo(req, {"ok": True}))
                with self.assertRaises(RelayPeerError):
                    client(session).send({"note": "fixture"})
                self.assertEqual(session.calls, [])

    def test_two_slots_use_only_their_own_session_and_task(self):
        session_a = FakeSession(PEER, lambda req: echo(req, {"from": "a"}))
        session_b = FakeSession("peer-b", lambda req: echo(req, {"from": "b"}))
        slot_a = client(session_a)
        slot_b = client(session_b, peer="peer-b", recipient="dot2", task="task-02")
        self.assertEqual(slot_b.send({"only": "b"}), {"from": "b"})
        self.assertEqual(session_a.calls, [])
        self.assertEqual(slot_a.send({"only": "a"}), {"from": "a"})
        self.assertEqual(session_a.calls, [
            {"recipient": RECIPIENT, "task_id": TASK, "payload": {"only": "a"}}
        ])
        self.assertEqual(session_b.calls, [
            {"recipient": "dot2", "task_id": "task-02", "payload": {"only": "b"}}
        ])

    def test_other_slot_echo_rejected_and_never_routed_to_second_slot(self):
        for recipient, task in (("dot2", TASK), (RECIPIENT, "task-02"), ("dot2", "task-02")):
            with self.subTest(recipient=recipient, task=task):
                misplaced = {"recipient": recipient, "task_id": task, "result": {"from": "b"}}
                session_a = FakeSession(PEER, lambda _: misplaced)
                session_b = FakeSession("peer-b", lambda req: echo(req, {"fresh": True}))
                slot_a = client(session_a)
                slot_b = client(session_b, peer="peer-b", recipient="dot2", task="task-02")
                with self.assertRaises(RelayInterrupted):
                    slot_a.send({"only": "a"})
                with self.assertRaises(RelayStateError):
                    slot_a.send({"only": "a"})
                self.assertEqual(len(session_a.calls), 1)
                self.assertEqual(session_b.calls, [])
                self.assertEqual(slot_b.send({"only": "b"}), {"fresh": True})
                self.assertEqual(len(session_b.calls), 1)

    def test_invalid_response_is_terminal(self):
        for reply in (
            None, [], {}, {"recipient": RECIPIENT, "task_id": TASK},
            {"recipient": RECIPIENT, "result": {}}, {"task_id": TASK, "result": {}},
            {"recipient": RECIPIENT, "task_id": TASK, "result": {}, "error": "failed"},
        ):
            with self.subTest(reply=reply):
                session = FakeSession(PEER, lambda _: reply)
                relay = client(session)
                with self.assertRaises(RelayInterrupted):
                    relay.send({"n": 1})
                with self.assertRaises(RelayStateError):
                    relay.send({"n": 2})
                self.assertEqual(len(session.calls), 1)

    def test_interrupted_after_handoff_is_unknown_and_never_resent(self):
        def dropped_response(_):
            # The fake has already recorded the request; there is no response
            # from which the sender could learn whether the receiver completed.
            raise EOFError("fixture response interrupted")

        session = FakeSession(PEER, dropped_response)
        relay = client(session)
        with self.assertRaises(RelayInterrupted):
            relay.send({"n": 1})
        self.assertEqual(session.calls, [
            {"recipient": RECIPIENT, "task_id": TASK, "payload": {"n": 1}}
        ])
        with self.assertRaises(RelayStateError):
            relay.send({"n": 1})
        self.assertEqual(len(session.calls), 1)

    def test_concurrent_duplicate_while_original_exchange_pending(self):
        entered = threading.Event()
        release = threading.Event()
        duplicate_done = threading.Event()
        outcomes = {}
        outcomes_lock = threading.Lock()

        def held_reply(req):
            if req["payload"]["n"] == 1:
                entered.set()
                if not release.wait(4 * WAIT):
                    raise AssertionError("harness did not release first response")
            return echo(req, {"replied_to": req["payload"]["n"]})

        session = FakeSession(PEER, held_reply)
        relay = client(session)

        def invoke(number, finished=None):
            try:
                outcome = ("result", relay.send({"n": number}))
            except Exception as exc:
                outcome = ("error", exc)
            with outcomes_lock:
                outcomes[number] = outcome
            if finished is not None:
                finished.set()

        first = threading.Thread(target=invoke, args=(1,), daemon=True)
        second = threading.Thread(target=invoke, args=(2, duplicate_done), daemon=True)
        first.start()
        second_started = False
        try:
            self.assertTrue(entered.wait(WAIT), "first never reached exchange")
            second.start()
            second_started = True
            self.assertTrue(duplicate_done.wait(WAIT), "duplicate waited for peer response")
        finally:
            release.set()
            first.join(WAIT)
            if second_started:
                second.join(WAIT)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(outcomes[1], ("result", {"replied_to": 1}))
        self.assertEqual(outcomes[2][0], "error")
        self.assertIsInstance(outcomes[2][1], RelayStateError)
        self.assertEqual(session.calls, [
            {"recipient": RECIPIENT, "task_id": TASK, "payload": {"n": 1}}
        ])


if __name__ == "__main__":
    unittest.main()
