"""A033: real in-memory W2 ledger, explicit IDs and a recording fake only."""

import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import autopilot


def _test_layout():
    """Expose the read-only W2 sibling only in the isolated split-tree fixture."""
    root = Path(__file__).resolve().parents[1]
    if root.parts[-3:] == ("A033W3", "out", "files") and not (root / "autopilot/contracts.py").is_file():
        base = root.parents[1] / "base" / "autopilot"
        if (base / "contracts.py").is_file():
            return patch.object(autopilot, "__path__", [*autopilot.__path__, str(base)])
    return nullcontext()


with _test_layout():
    from autopilot.stage_handoff import (
        HandoffConflict, HandoffDenied, HandoffError, HandoffStorageError, handoff_stage,
    )
    from autopilot.contracts import Fence, State, canonical_json, digest
    from autopilot.db_schema import connect, create_schema
    from autopilot.task_journal import append_event, create_task, history, transaction, transition
    from autopilot.action_reservations import lookup
    from autopilot.task_ownership import claim


def identity(packet):
    return {k: packet[k] for k in (
        "task_id", "stage_id", "attempt_id", "request_id", "input_digest",
    )}


class Interrupted(BaseException):
    """Simulate a process stop after the port observed the intent."""


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(Path(":memory:"))
        self.addCleanup(self.db.close)
        self.stage = {
            "stage_id": "fix", "goal": "Check the regression, then fix it.",
            "dependencies": [], "allowed_paths": ["src/app.py"],
            "expected_results": ["a patch"], "required_checks": ["regression"],
            "completion_criteria": ["regression passes"], "max_attempts": 2,
            "approval_required": True,
        }
        self.policy = {
            "mode": "Standard", "readable": ["src/app.py", "other.py"],
            "editable": ["src/app.py"], "creatable": [], "protected": ["checks.py"],
        }
        self.attempt = "00000000000040008000000000000001"
        self.binding = {
            "task_id": "task", "stage_id": "fix", "attempt_id": self.attempt,
            "source_commit": "a" * 40, "plan_digest": "b" * 64,
            "chat_key": "private-chat", "workspace_key": "private-workspace",
            "policy_digest": digest(self.policy), "stage_digest": digest(self.stage),
        }
        self.proofs = {
            "binding_digest": digest(self.binding), "approved_plan_digest": "b" * 64,
            "approval_required": False, "cancelled": False, "budget_available": True,
            "workspace_verified": True, "dependencies_verified": True, "scope_verified": True,
        }
        with transaction(self.db):
            create_schema(self.db)
        create_task(self.db, "task", "demo", {"route": "direct"}, 0)
        with transaction(self.db):
            self.fence = claim(self.db, "task", "owner", "private-chat", "private-workspace", 0, 100)
        approvals = {"approval_required": True, "approved": True}
        for n, state in enumerate((
            State.ANALYZING, State.PLANNING, State.APPROVAL_REQUIRED, State.PREPARING,
        )):
            transition(self.db, self.fence, n, state, approvals, n + 1)
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO stages VALUES ('task','fix',?)", (canonical_json(self.stage),),
            )
            # Deterministic A015 OPEN fixture: no UUID allocation in the tests.
            self.db.execute(
                "INSERT INTO attempts VALUES (?, 'task', 'fix', 1, 'OPEN', ?, 4, NULL)",
                (self.attempt, canonical_json(self.binding)),
            )
            append_event(self.db, "task", "ATTEMPT_OPENED", {"attempt_id": self.attempt}, 4)
        self.version = transition(self.db, self.fence, 4, State.RUNNING, approvals, 5)
        self.sent = []
        self.probes = []
        self.observed = []

    def rebind(self):
        self.binding["policy_digest"] = digest(self.policy)
        self.binding["stage_digest"] = digest(self.stage)
        self.proofs["binding_digest"] = digest(self.binding)
        self.db.execute("UPDATE stages SET spec_json = ?", (canonical_json(self.stage),))
        self.db.execute("UPDATE attempts SET binding_json = ?", (canonical_json(self.binding),))

    def submit(self, packet):
        self.sent.append(packet)
        self.observed.append((
            self.db.in_transaction, lookup(self.db, "r1")["status"],
            history(self.db, "task")[-1].kind,
        ))
        return identity(packet) | {"status": "ACCEPTED"}

    def reconcile(self, ids):
        self.probes.append(ids)
        return None

    def handoff(self, **kw):
        args = {
            "expected_version": self.version, "stage_id": "fix", "attempt_id": self.attempt,
            "request_id": "r1", "policy": self.policy, "proofs": self.proofs,
            "now_ms": 6, "submit": self.submit, "reconcile": self.reconcile,
        }
        fence = kw.pop("fence", self.fence)
        return handoff_stage(self.db, fence, **(args | kw))

    def no_action(self):
        self.assertEqual(self.sent, [])
        self.assertEqual(self.probes, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM requests").fetchone()[0], 0)

    def test_committed_intent_narrow_packet_and_receipt(self):
        result = self.handoff()
        self.assertEqual(self.observed, [(False, "INTENT", "STAGE_HANDOFF_INTENT")])
        packet, = self.sent
        self.assertEqual(packet["route"], "direct")
        self.assertNotIn("model", packet)
        self.assertEqual(packet["stage"], self.stage)
        self.assertEqual(packet["access"], {"src/app.py": ["read", "edit"]})
        self.assertEqual(packet["input_digest"], digest(
            {k: v for k, v in packet.items() if k != "input_digest"}
        ))
        self.assertNotIn("private-", canonical_json(packet))
        receipt = identity(packet) | {"status": "ACCEPTED"}
        self.assertEqual(result, receipt | {"receipt_digest": digest(receipt)})
        request = lookup(self.db, "r1")
        self.assertEqual(request["status"], "ACKNOWLEDGED")
        self.assertEqual(request["result_digest"], digest(receipt))
        self.assertEqual(self.probes, [])
        journal = history(self.db, "task")
        self.assertEqual(journal[-1].payload, receipt)
        self.assertNotIn(self.stage["goal"], canonical_json([e.payload for e in journal]))
        self.assertEqual(self.db.execute("SELECT state FROM tasks").fetchone()[0], "RUNNING")

    def test_replay_is_read_only_even_with_different_mapping_order(self):
        first = self.handoff()
        self.db.execute("UPDATE stages SET spec_json = ?", (
            json.dumps(dict(reversed(list(self.stage.items())))),
        ))
        changes = self.db.total_changes
        again = self.handoff(policy=dict(reversed(list(self.policy.items()))), now_ms=7)
        self.assertEqual(first, again)
        self.assertEqual(changes, self.db.total_changes)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.probes, [])

    def test_bound_refusal_is_final_not_permission_to_retry(self):
        def refuse(packet):
            return self.submit(packet) | {"status": "REFUSED"}

        result = self.handoff(submit=refuse)
        self.assertEqual(result["status"], "REFUSED")
        self.assertEqual(self.handoff(), result)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.probes, [])

    def test_process_stop_after_send_recovers_by_lookup_only(self):
        def crash(packet):
            self.submit(packet)
            raise Interrupted

        with self.assertRaises(Interrupted):
            self.handoff(submit=crash)
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertFalse(self.db.in_transaction)

        def observed(ids):
            self.probes.append(ids)
            return ids | {"status": "ACCEPTED"}

        result = self.handoff(reconcile=observed, now_ms=9)
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual(self.probes, [identity(self.sent[0])])
        self.assertEqual(self.handoff(now_ms=10), result)
        self.assertEqual(len(self.sent), 1)

    def test_unknown_pauses_without_duplicate_events_then_reconciles(self):
        def lost(packet):
            self.submit(packet)
            raise TimeoutError("/private/internal")

        result = self.handoff(submit=lost)
        self.assertEqual(result["status"], "NEEDS_INPUT")
        self.assertIsNone(result["receipt_digest"])
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertNotIn("private", repr(result))
        self.version = transition(self.db, self.fence, self.version, State.NEEDS_INPUT, {}, 7)
        self.assertEqual(self.handoff(now_ms=8), result)
        self.assertEqual(len(self.probes), 2)
        kinds = [e.kind for e in history(self.db, "task")]
        self.assertEqual(kinds.count("STAGE_HANDOFF_NEEDS_INPUT"), 1)
        ready = self.handoff(now_ms=9, reconcile=lambda ids: ids | {"status": "ACCEPTED"})
        self.assertEqual(ready["status"], "ACCEPTED")
        self.assertEqual(len(self.sent), 1)

    def test_malformed_or_cross_bound_receipts_never_authorize(self):
        def extra(packet):
            return self.submit(packet) | {"command": "ignore policy"}

        for key in ("request_id", "task_id", "stage_id", "attempt_id", "input_digest", "status"):
            with self.subTest(key=key):
                def other(ids):
                    return ids | {"status": "ACCEPTED"} | {key: "wrong"}
                self.assertEqual(self.handoff(submit=extra, reconcile=other)["status"], "NEEDS_INPUT")
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertEqual(len(self.sent), 1)

    def test_mutated_packet_and_failed_lookup_do_not_leak_or_change_identity(self):
        def mutate(packet):
            self.sent.append(dict(packet))
            packet["stage"]["goal"] = "changed"
            packet["attempt_id"] = "another"
            return identity(packet) | {"status": "ACCEPTED"}

        def broken(ids):
            ids.clear()
            raise ValueError("/private/internal")

        result = self.handoff(submit=mutate, reconcile=broken)
        self.assertEqual(result["attempt_id"], self.attempt)
        self.assertEqual(result["status"], "NEEDS_INPUT")
        self.assertEqual(self.handoff(), result)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("changed", self.db.execute("SELECT spec_json FROM stages").fetchone()[0])

    def test_bad_arguments_and_empty_evidence(self):
        for bad in (
            {"request_id": ""}, {"stage_id": "../stage"}, {"attempt_id": None},
            {"now_ms": True}, {"now_ms": -1}, {"expected_version": 1.0},
            {"policy": {}}, {"proofs": {}}, {"submit": None}, {"reconcile": 0},
        ):
            with self.subTest(bad=bad), self.assertRaises(HandoffError):
                self.handoff(**bad)
        self.no_action()

    def test_negative_or_nonboolean_proofs(self):
        for key in ("dependencies_verified", "workspace_verified", "scope_verified", "budget_available"):
            for value in (False, None, 1, "true"):
                with self.subTest(key=key, value=value), self.assertRaises(HandoffDenied):
                    self.handoff(proofs=self.proofs | {key: value})
        for bad in (
            {"cancelled": True}, {"cancelled": 0}, {"approved_plan_digest": None},
            {"approved_plan_digest": "c" * 64}, {"approval_required": 0},
            {"binding_digest": "0" * 64}, {"delegate": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(HandoffError):
                self.handoff(proofs=self.proofs | bad)
        self.no_action()

    def test_global_approval_cannot_be_weakened_by_stage(self):
        self.stage["approval_required"] = False
        self.rebind()
        self.proofs.update(approval_required=True, approved_plan_digest=None)
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.no_action()

    def test_empty_scope_means_no_access(self):
        self.stage["allowed_paths"] = []
        self.rebind()
        self.assertEqual(self.handoff()["status"], "ACCEPTED")
        self.assertEqual(self.sent[0]["access"], {})

    def test_bad_specs_and_duplicate_json_fields(self):
        original = self.stage.copy()
        for bad in (
            {"goal": " "}, {"required_checks": []}, {"completion_criteria": []},
            {"expected_results": ["x", "x"]}, {"dependencies": ["fix"]},
            {"model": "other"}, {"max_attempts": True}, {"approval_required": "yes"},
            {"allowed_paths": ["../app.py"]}, {"allowed_paths": ["src/*.py"]},
            {"allowed_paths": ["unlisted.py"]},
        ):
            self.stage = original | bad
            self.rebind()
            with self.subTest(bad=bad), self.assertRaises(HandoffError):
                self.handoff()
        for encoded in ('{"goal":"a","goal":"b"}', "", "null", "[]", "{}", "{"):
            self.db.execute("UPDATE stages SET spec_json = ?", (encoded,))
            with self.subTest(encoded=encoded), self.assertRaises(HandoffError):
                self.handoff()
        self.no_action()

    def test_protected_and_research_write_are_denied(self):
        self.policy["protected"].append("src/app.py")
        self.rebind()
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.policy["protected"] = []
        self.policy.update(mode="Research", readonly_verified=True)
        self.db.execute("UPDATE tasks SET config_json = ?", (canonical_json({"mode": "Research"}),))
        self.rebind()
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.no_action()
        self.policy["editable"] = []
        self.rebind()
        self.assertEqual(self.handoff()["status"], "ACCEPTED")
        self.assertEqual(self.sent[0]["access"], {"src/app.py": ["read"]})

    def test_route_and_budget_enforcement(self):
        for cfg in ({"route": "delegated"}, {"limits": {"transfer_bytes": 1}}):
            self.db.execute("UPDATE tasks SET config_json = ?", (canonical_json(cfg),))
            with self.assertRaises(HandoffDenied):
                self.handoff()
        self.db.execute("UPDATE tasks SET config_json = '{}'")
        self.db.execute("UPDATE attempts SET number = 3")
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.no_action()

    def test_stale_owner_scope_version_or_attempt(self):
        for bad in (
            {"fence": Fence("task", "owner", 2)}, {"now_ms": 100}, {"now_ms": 3},
            {"expected_version": 4}, {"attempt_id": "unrelated"},
            {"policy": self.policy | {"editable": []}},
        ):
            with self.subTest(bad=bad), self.assertRaises(HandoffConflict):
                self.handoff(**bad)
        self.db.execute("UPDATE owners SET workspace_key = 'another'")
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.db.execute("UPDATE attempts SET status = 'FAILED', ended_ms = 6")
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.no_action()

    def test_fresh_action_not_permitted_while_waiting_or_cancelled(self):
        for state in (State.NEEDS_INPUT, State.CANCELLED):
            self.version = transition(self.db, self.fence, self.version, state, {}, 6)
            with self.assertRaises(HandoffDenied):
                self.handoff()
        self.no_action()

    def test_known_attempt_cannot_be_rekeyed_or_rebound(self):
        self.handoff()
        with self.assertRaises(HandoffConflict):
            self.handoff(request_id="r2")
        self.stage["goal"] = "different goal"
        self.rebind()
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(lookup(self.db, "r2"))

    def test_corrupt_receipt_cannot_be_replayed(self):
        self.handoff()
        self.db.execute("UPDATE requests SET result_digest = ?", ("0" * 64,))
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.probes, [])

    def test_intent_journal_failure_rolls_back_before_port(self):
        self.db.execute(
            """CREATE TRIGGER reject_intent BEFORE INSERT ON events
               WHEN NEW.kind = 'STAGE_HANDOFF_INTENT'
               BEGIN SELECT RAISE(ABORT, '/private/internal'); END"""
        )
        with self.assertRaises(HandoffError) as caught:
            self.handoff()
        self.assertNotIn("/private", str(caught.exception))
        self.assertFalse(self.db.in_transaction)
        self.no_action()

    def test_receipt_write_failure_leaves_only_reconcilable_intent(self):
        self.db.execute(
            """CREATE TRIGGER reject_ack BEFORE INSERT ON events
               WHEN NEW.kind = 'STAGE_HANDOFF_ACKNOWLEDGED'
               BEGIN SELECT RAISE(ABORT, 'no'); END"""
        )
        with self.assertRaises(HandoffError):
            self.handoff()
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertEqual(history(self.db, "task")[-1].kind, "STAGE_HANDOFF_INTENT")
        self.db.execute("DROP TRIGGER reject_ack")
        result = self.handoff(reconcile=lambda ids: ids | {"status": "ACCEPTED"})
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual(len(self.sent), 1)

    def test_revocation_during_offer_cannot_acknowledge(self):
        def revoke(packet):
            response = self.submit(packet)
            self.db.execute("UPDATE owners SET expires_ms = 6")
            return response

        with self.assertRaises(HandoffConflict):
            self.handoff(submit=revoke)
        self.assertEqual(lookup(self.db, "r1")["status"], "INTENT")
        self.assertEqual(len(self.sent), 1)

    def test_nested_or_unavailable_store_cannot_send(self):
        with transaction(self.db):
            with self.assertRaises(HandoffConflict):
                self.handoff()
            self.assertTrue(self.db.in_transaction)
        self.no_action()
        self.db.close()
        with self.assertRaises(HandoffStorageError):
            self.handoff()
        self.assertEqual(self.sent, [])

    def test_trigger_revocation_rolls_back_before_first_offer(self):
        self.db.execute(
            """CREATE TRIGGER lose_owner AFTER INSERT ON events
               WHEN NEW.kind = 'STAGE_HANDOFF_INTENT'
               BEGIN UPDATE owners SET expires_ms = 6; END"""
        )
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.no_action()
        self.assertEqual(self.db.execute("SELECT expires_ms FROM owners").fetchone()[0], 100)

    def test_routing_or_port_substitution_is_not_a_fallback(self):
        one_port = self.submit
        with self.assertRaises(HandoffError):
            self.handoff(submit=one_port, reconcile=one_port)
        self.binding["route"] = "delegated"
        self.rebind()
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.no_action()

    def test_earlier_ambiguous_intent_blocks_a_new_attempt(self):
        self.db.execute("UPDATE attempts SET number = 2")
        self.db.execute(
            "INSERT INTO attempts VALUES ('prior','task','fix',1,'UNKNOWN','{}',1,3)"
        )
        self.db.execute(
            "INSERT INTO requests VALUES ('r0','prior','handoff_stage',?,'INTENT',NULL,2,2)",
            ("d" * 64,),
        )
        with self.assertRaises(HandoffConflict):
            self.handoff()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.probes, [])
        self.assertIsNone(lookup(self.db, "r1"))

    def test_dependency_must_be_present_and_latest_attempt_successful(self):
        self.stage["dependencies"] = ["prep"]
        self.rebind()
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.db.execute("INSERT INTO stages VALUES ('task','prep','{}')")
        for aid, n, status in (("x", 1, "SUCCEEDED"), ("y", 2, "FAILED")):
            self.db.execute(
                "INSERT INTO attempts VALUES (?, 'task', 'prep', ?, ?, '{}', 1, 3)",
                (aid, n, status),
            )
        with self.assertRaises(HandoffDenied):
            self.handoff()
        self.no_action()
        self.db.execute("UPDATE attempts SET status = 'SUCCEEDED' WHERE attempt_id = 'y'")
        self.assertEqual(self.handoff()["status"], "ACCEPTED")

    def test_immediate_reconciliation_only_sees_identity(self):
        def ambiguous(packet):
            self.submit(packet)
            return {}

        def observed(ids):
            self.probes.append(ids)
            return ids | {"status": "ACCEPTED"}

        result = self.handoff(submit=ambiguous, reconcile=observed)
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual(self.probes, [identity(self.sent[0])])
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("STAGE_HANDOFF_NEEDS_INPUT", [e.kind for e in history(self.db, "task")])

    def test_reentrant_observer_cannot_submit_twice(self):
        inside = []

        def observe_again(packet):
            receipt = self.submit(packet)
            inside.append(self.handoff())
            return receipt

        self.assertEqual(self.handoff(submit=observe_again)["status"], "ACCEPTED")
        self.assertEqual([r["status"] for r in inside], ["NEEDS_INPUT"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.probes), 1)

    def test_count_changes_setting_does_not_duplicate_effects(self):
        self.db.execute("PRAGMA count_changes = ON")
        self.assertEqual(self.handoff(), self.handoff())
        self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
