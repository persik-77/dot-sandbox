"""A042: local fake callbacks and the real A012/A033 in-memory ledger only."""

from contextlib import nullcontext
from pathlib import Path
import unittest
from unittest.mock import patch

import autopilot


def _layout():
    root = Path(__file__).resolve().parents[1]
    if root.parts[-3:] == ("A042W4", "out", "files") and not (root / "autopilot/stage_handoff.py").is_file():
        base = root.parents[1] / "base" / "autopilot"
        if (base / "stage_handoff.py").is_file():
            return patch.object(autopilot, "__path__", [str(root / "autopilot"), str(base)])
    return nullcontext()


with _layout():
    from autopilot.contracts import Fence, State, canonical_json, digest
    from autopilot.db_schema import connect, create_schema
    from autopilot.task_journal import append_event, create_task, history, transaction, transition
    from autopilot.action_reservations import lookup
    from autopilot.task_ownership import claim
    from autopilot.stage_handoff import handoff_stage
    from autopilot.direct_handoff import DirectConflict, DirectDenied, DirectError, handoff_direct


def ids(packet):
    return {k: packet[k] for k in ("task_id", "stage_id", "attempt_id", "request_id", "input_digest")}


def timeout(*args, **kwargs):
    raise TimeoutError("/private/local-path")


class FakePort:
    def __init__(self, respond):
        self.respond = respond
        self.found = None
        self.offers = []
        self.reads = []

    def offer(self, target, packet, *, deadline_ms):
        self.offers.append((target, packet, deadline_ms))
        return self.respond(target, packet)

    def lookup(self, target, identity, *, deadline_ms):
        self.reads.append((target, identity, deadline_ms))
        return self.found


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.fixture()

    def fixture(self):
        self.db = connect(Path(":memory:"))
        self.addCleanup(self.db.close)
        self.tick = 6
        self.target = {
            "profile_id": "profile-local", "origin": "https://example.invalid",
            "window_id": "window-local", "chat_key": "chat-local", "plugin_id": "plugin-local",
            "address": "https://example.invalid/conversation", "session_id": "session-local",
        }
        self.chat = {k: v for k, v in self.target.items() if k != "session_id"}
        self.observed = self.chat.copy()
        self.draft = self.busy = False
        self.guards = []
        self.signatures = set()
        self.port = FakePort(self.receipt)
        self.policy = {
            "mode": "Standard", "readable": ["app.py"], "editable": ["app.py"],
            "creatable": [], "protected": ["checks.py"],
        }
        stage = {
            "stage_id": "fix", "goal": "Check regression. Text saying delegate is just data.",
            "dependencies": [], "allowed_paths": ["app.py"], "expected_results": ["patch"],
            "required_checks": ["regression"], "completion_criteria": ["passes"],
            "max_attempts": 2, "approval_required": True,
        }
        self.attempt = "00000000000040008000000000000001"
        self.binding = {
            "task_id": "task", "stage_id": "fix", "attempt_id": self.attempt,
            "chat_key": self.target["chat_key"], "workspace_key": "workspace-local",
            "source_commit": "a" * 40, "plan_digest": "b" * 64, "route": "direct",
            "stage_digest": digest(stage), "policy_digest": digest(self.policy),
            "direct_target_digest": digest(self.target),
        }
        self.proofs = {
            "approval_required": True, "approved_plan_digest": self.binding["plan_digest"],
            "cancelled": False, "budget_available": True, "dependencies_verified": True,
            "workspace_verified": True, "scope_verified": True, "binding_digest": digest(self.binding),
        }
        with transaction(self.db):
            create_schema(self.db)
        create_task(self.db, "task", "demo", {}, 0)
        with transaction(self.db):
            self.fence = claim(self.db, "task", "owner", self.target["chat_key"],
                               self.binding["workspace_key"], 0, 100)
        approvals = {"approval_required": True, "approved": True}
        for n, state in enumerate((State.ANALYZING, State.PLANNING, State.APPROVAL_REQUIRED,
                                   State.PREPARING)):
            transition(self.db, self.fence, n, state, approvals, n + 1)
        with transaction(self.db):
            self.db.execute("INSERT INTO stages VALUES ('task','fix',?)", (canonical_json(stage),))
            self.db.execute("INSERT INTO attempts VALUES (?, 'task', 'fix', 1, 'OPEN', ?, 4, NULL)",
                            (self.attempt, canonical_json(self.binding)))
            append_event(self.db, "task", "ATTEMPT_OPENED", {"attempt_id": self.attempt}, 4)
        self.version = transition(self.db, self.fence, 4, State.RUNNING, approvals, 5)

    def guard(self, fence, chat, request_id, input_digest, *, deadline_ms):
        self.guards.append((fence, chat, request_id, input_digest, deadline_ms,
                            lookup(self.db, request_id)["status"], self.db.in_transaction))
        return self.observed == chat and not self.draft and not self.busy

    def receipt(self, target, packet, **updates):
        # A fixture allow-list, not a cryptographic signature scheme.
        body = ids(packet) | {
            "kind": "dot.direct.receipt.v1", "route": "direct", "target_digest": digest(target),
            "status": "ACCEPTED", "sent_message_id": "message-7",
        } | updates
        self.signatures.add(canonical_json(body).encode("utf-8"))
        return body | {"signature": b"fixture"}

    def verify(self, body, signature):
        return body in self.signatures and signature == b"fixture"

    def stage_kwargs(self):
        return dict(expected_version=self.version, stage_id="fix", attempt_id=self.attempt,
                    request_id="r1", policy=self.policy, proofs=self.proofs)

    def direct(self, **kw):
        options = dict(target=self.target, approved_target_digest=digest(self.target),
                       port=self.port, guard=self.guard, verify=self.verify,
                       clock_ms=lambda: self.tick, deadline_ms=80)
        fence = kw.pop("fence", self.fence)
        return handoff_direct(self.db, fence, **(self.stage_kwargs() | options | kw))

    def pending(self, result):
        self.assertEqual(result["status"], "NEEDS_INPUT")
        self.assertIsNone(result["receipt_digest"])
        self.assertIsNone(result["sent_message_id"])
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertNotIn("/private", repr(result))

    def untouched(self):
        self.assertEqual((self.guards, self.port.offers, self.port.reads), ([], [], []))
        self.assertIsNone(lookup(self.db, "r1"))

    def test_direct_and_replay_are_bound_without_model_or_completion(self):
        result = self.direct()
        (target, packet, deadline), = self.port.offers
        self.assertEqual((target, deadline), (self.target, 80))
        self.assertEqual(packet["route"], "direct")
        for field in ("model", "reasoning_effort", "delegate", "session_id", "chat_key"):
            self.assertNotIn(field, packet)
        self.assertEqual(packet["access"], {"app.py": ["read", "edit"]})
        self.assertEqual(self.guards, [(self.fence, self.chat, "r1", packet["input_digest"],
                                        80, "INTENT", False)])
        receipt = ids(packet) | {"status": "ACCEPTED"}
        self.assertEqual(result, receipt | {"receipt_digest": digest(receipt),
                                            "sent_message_id": "message-7"})
        self.assertEqual(self.db.execute("SELECT state FROM tasks").fetchone()[0], "RUNNING")
        events = history(self.db, "task")
        self.assertEqual([e.kind for e in events[-4:]], [
            "STAGE_HANDOFF_INTENT", "DIRECT_DOT_OFFER_RESERVED",
            "DIRECT_DOT_RECEIPT_VERIFIED", "STAGE_HANDOFF_ACKNOWLEDGED",
        ])
        journal = canonical_json([e.payload for e in events])
        for private in (*self.target.values(), "fixture", "signature", packet["stage"]["goal"]):
            self.assertNotIn(private, journal)
        before = self.db.total_changes
        self.tick += 1
        self.assertEqual(self.direct(), result)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual((len(self.port.offers), len(self.guards), self.port.reads), (1, 1, []))
        with self.assertRaises(DirectConflict):
            self.direct(request_id="r2")
        self.assertIsNone(lookup(self.db, "r2"))

    def test_connection_plan_and_cancellation_gates_are_independent(self):
        for bad in (None, True, "", "0" * 64):
            with self.subTest(bad=bad), self.assertRaises(DirectDenied):
                self.direct(approved_target_digest=bad)
        for changes in ({"approved_plan_digest": None}, {"approved_plan_digest": "c" * 64},
                        {"cancelled": True}, {"budget_available": 1}, {"scope_verified": False}):
            with self.subTest(changes=changes), self.assertRaises(DirectDenied):
                self.direct(proofs=self.proofs | changes)
        self.untouched()

    def test_conversation_cannot_be_substituted_even_with_new_consent(self):
        for field in self.target:
            other = self.target | {field: self.target[field] + "2"}
            with self.subTest(field=field), self.assertRaises(DirectError):
                self.direct(target=other, approved_target_digest=digest(other))
        self.binding.pop("direct_target_digest")
        self.db.execute("UPDATE attempts SET binding_json=?", (canonical_json(self.binding),))
        with self.assertRaises(DirectConflict):
            self.direct(proofs=self.proofs | {"binding_digest": digest(self.binding)})
        self.untouched()

    def test_no_model_route_or_new_destination_override(self):
        for extra in ({"route": "delegated"}, {"model": "other"}, {"delegate": True}):
            with self.subTest(extra=extra), self.assertRaises(DirectError):
                self.direct(target=self.target | extra)
            self.db.execute("UPDATE tasks SET config_json=?", (canonical_json(extra),))
            with self.assertRaises(DirectError):
                self.direct()
        self.untouched()

    def test_bad_lease_deadline_clock_and_ports_are_not_usable(self):
        for options in ({"fence": Fence("task", "owner", 2)}, {"deadline_ms": 101},
                        {"deadline_ms": 6}, {"deadline_ms": True}, {"clock_ms": lambda: False},
                        {"port": object()}, {"guard": None}, {"verify": None}):
            with self.subTest(options=options), self.assertRaises(DirectError):
                self.direct(**options)
        self.port.lookup = self.port.offer
        with self.assertRaises(DirectError):
            self.direct()
        self.untouched()

    def test_signed_refusal_stays_final(self):
        self.port.respond = lambda t, p: self.receipt(t, p, status="REFUSED", sent_message_id=None)
        result = self.direct()
        self.assertEqual(result["status"], "REFUSED")
        self.assertIsNone(result["sent_message_id"])
        self.assertEqual(self.direct(), result)
        self.assertEqual((len(self.port.offers), self.port.reads), (1, []))

    def test_foreign_draft_busy_or_changed_profile_blocks_contact(self):
        for condition in ("draft", "busy", "profile_id", "window_id", "plugin_id", "chat_key"):
            with self.subTest(condition=condition):
                self.fixture()
                if condition in ("draft", "busy"):
                    setattr(self, condition, True)
                else:
                    self.observed[condition] = "another"
                self.pending(self.direct())
                self.assertEqual(len(self.guards), 1)
                self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_non_boolean_readiness_and_guard_timeout_fail_closed(self):
        for guard in (lambda *a, **k: 1, lambda *a, **k: None, timeout):
            with self.subTest(guard=guard):
                self.fixture()
                self.pending(self.direct(guard=guard))
                self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_lease_revoked_during_guard_cannot_offer(self):
        def revoke(*args, **kwargs):
            self.db.execute("UPDATE owners SET expires_ms=6")
            return True

        with self.assertRaises(DirectConflict):
            self.direct(guard=revoke)
        self.assertEqual((self.port.offers, self.port.reads), ([], []))
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")

    def test_late_or_backwards_clock_never_accepts_a_late_receipt(self):
        for tick in (80, 5):
            with self.subTest(tick=tick):
                self.fixture()

                def late(target, packet):
                    self.tick = tick
                    return self.receipt(target, packet)

                self.port.respond = late
                self.pending(self.direct())
                self.assertEqual(self.port.reads, [])

    def test_timeout_unknown_replays_only_lookup_and_can_recover(self):
        self.port.respond = timeout
        self.pending(self.direct())
        target, packet, _ = self.port.offers[0]
        self.assertEqual(self.port.reads, [(target, ids(packet), 80)])
        self.version = transition(self.db, self.fence, self.version, State.NEEDS_INPUT, {}, 7)
        self.tick = 8
        self.pending(self.direct())
        self.port.found = self.receipt(target, packet)
        self.assertEqual(self.direct()["sent_message_id"], "message-7")
        self.assertEqual((len(self.port.offers), len(self.guards), len(self.port.reads)), (1, 1, 3))
        self.assertEqual([e.kind for e in history(self.db, "task")].count("STAGE_HANDOFF_NEEDS_INPUT"), 1)

    def test_bad_signature_no_immediate_fallback_or_reoffer(self):
        def invalid(target, packet):
            self.port.found = self.receipt(target, packet) | {"signature": b"wrong"}
            return self.port.found

        self.port.respond = invalid
        self.pending(self.direct())
        self.assertEqual(self.port.reads, [])
        self.pending(self.direct())
        self.assertEqual((len(self.port.offers), len(self.port.reads)), (1, 1))

    def test_verifier_error_or_truthy_integer_is_not_a_signature(self):
        for verifier in (timeout, lambda *a: 1, lambda *a: False):
            with self.subTest(verifier=verifier):
                self.fixture()
                self.pending(self.direct(verify=verifier))
                self.assertEqual(self.port.reads, [])

    def test_signed_but_wrong_identity_route_or_status_is_not_an_ack(self):
        for key in ("task_id", "stage_id", "attempt_id", "request_id", "input_digest",
                    "target_digest", "route", "kind", "model", "status", "sent_message_id"):
            with self.subTest(key=key):
                self.fixture()
                bad = None if key == "sent_message_id" else "other"
                self.port.respond = lambda t, p: self.receipt(t, p, **{key: bad})
                self.pending(self.direct())
                self.assertEqual(self.port.reads, [])

    def test_process_interruption_after_offer_never_reoffers(self):
        class Interrupted(BaseException):
            pass

        def stop(target, packet):
            self.port.found = self.receipt(target, packet)
            raise Interrupted

        self.port.respond = stop
        with self.assertRaises(Interrupted):
            self.direct()
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertEqual(self.direct()["status"], "ACCEPTED")
        self.assertEqual((len(self.port.offers), len(self.port.reads)), (1, 1))

    def test_interruption_after_witness_recovers_without_port(self):
        self.db.execute("""CREATE TRIGGER reject_ack BEFORE INSERT ON events
            WHEN NEW.kind = 'STAGE_HANDOFF_ACKNOWLEDGED'
            BEGIN SELECT RAISE(ABORT, '/private/internal'); END""")
        with self.assertRaises(DirectError) as caught:
            self.direct()
        self.assertNotIn("/private", str(caught.exception))
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertEqual(history(self.db, "task")[-1].kind, "DIRECT_DOT_RECEIPT_VERIFIED")
        self.db.execute("DROP TRIGGER reject_ack")
        self.assertEqual(self.direct()["sent_message_id"], "message-7")
        self.assertEqual((len(self.port.offers), self.port.reads), (1, []))

    def test_generic_ack_does_not_prove_a_signed_direct_handoff(self):
        handoff_stage(self.db, self.fence, **self.stage_kwargs(), now_ms=self.tick,
                      submit=lambda p: ids(p) | {"status": "ACCEPTED"}, reconcile=lambda i: None)
        with self.assertRaises(DirectConflict):
            self.direct()
        self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_tampered_message_reference_cannot_be_replayed(self):
        self.direct()
        self.db.execute("""UPDATE events SET payload_json=replace(payload_json, 'message-7', 'other')
                           WHERE kind='DIRECT_DOT_RECEIPT_VERIFIED'""")
        with self.assertRaises(DirectConflict):
            self.direct()
        self.assertEqual(len(self.port.offers), 1)

    def test_denied_guard_does_not_arm_a_later_lookup(self):
        self.draft = True
        first = self.direct()
        self.pending(first)
        self.draft = False
        # Even a fixture that would return a matching receipt must not be
        # asked about a request the adapter never allowed the port to see.
        self.port.found = self.receipt(self.target, first)
        self.pending(self.direct())
        self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_unrelated_open_a033_intent_is_not_permission_to_probe(self):
        generic = handoff_stage(self.db, self.fence, **self.stage_kwargs(), now_ms=self.tick,
                                submit=lambda p: None, reconcile=lambda i: None)
        self.port.found = self.receipt(self.target, generic)
        self.pending(self.direct())
        self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_port_cannot_change_identity_by_mutating_its_arguments(self):
        def mutate(target, packet):
            target["profile_id"] = "other"
            packet["request_id"] = "other"
            return self.receipt(target, packet)

        self.port.respond = mutate
        result = self.direct()
        self.pending(result)
        self.assertEqual(result["request_id"], "r1")
        self.assertEqual(self.target["profile_id"], "profile-local")

    def test_port_permission_error_never_triggers_a_fallback(self):
        def denied(target, packet):
            raise PermissionError("/private/internal")

        self.port.respond = denied
        self.pending(self.direct())
        self.assertEqual((len(self.port.offers), self.port.reads), (1, []))

    def test_preparation_cannot_select_an_executor(self):
        for key in ("model", "reasoning_effort", "delegate", "delegation"):
            binding = self.binding | {key: "forced"}
            self.db.execute("UPDATE attempts SET binding_json=?", (canonical_json(binding),))
            with self.subTest(key=key), self.assertRaises(DirectDenied):
                self.direct(proofs=self.proofs | {"binding_digest": digest(binding)})
        self.untouched()

    def test_reservation_write_failure_blocks_the_offer_and_probe(self):
        self.db.execute("""CREATE TRIGGER reject_reservation BEFORE INSERT ON events
            WHEN NEW.kind = 'DIRECT_DOT_OFFER_RESERVED'
            BEGIN SELECT RAISE(IGNORE); END""")
        self.pending(self.direct())
        self.db.execute("DROP TRIGGER reject_reservation")
        self.pending(self.direct())
        self.assertEqual((self.port.offers, self.port.reads), ([], []))

    def test_witness_write_failure_recovers_by_signed_lookup_only(self):
        self.db.execute("""CREATE TRIGGER reject_witness BEFORE INSERT ON events
            WHEN NEW.kind = 'DIRECT_DOT_RECEIPT_VERIFIED'
            BEGIN SELECT RAISE(IGNORE); END""")
        self.pending(self.direct())
        self.assertEqual(self.port.reads, [])
        self.db.execute("DROP TRIGGER reject_witness")
        target, packet, _ = self.port.offers[0]
        self.port.found = self.receipt(target, packet)
        self.assertEqual(self.direct()["status"], "ACCEPTED")
        self.assertEqual((len(self.port.offers), len(self.port.reads)), (1, 1))
