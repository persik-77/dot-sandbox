"""A040: isolated SQLite ledger, read-only fake observer, no browser or keys."""

import unittest
from contextlib import nullcontext
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import autopilot


def _test_layout():
    """Only the isolated split tree needs the read-only base namespace."""
    root = Path(__file__).resolve().parents[1]
    if root.parts[-3:] == ("A040W4", "out", "files") and not (root / "autopilot/contracts.py").is_file():
        source = root.parents[1] / "base" / "autopilot"
        if (source / "contracts.py").is_file():
            return patch.object(autopilot, "__path__", [*autopilot.__path__, str(source)])
    return nullcontext()


with _test_layout():
    from autopilot.contracts import Fence, State, canonical_json, digest
    from autopilot.db_schema import connect, create_schema
    from autopilot.task_journal import append_event, create_task, history, transaction, transition
    from autopilot.task_ownership import claim
    from autopilot.stage_handoff import handoff_stage
    from autopilot.chat_guard import (
        ChatBinding, ChatConflict, ChatDenied, ChatGuard, ChatGuardError, ChatObservation,
        ChatTarget, ChatTimeout, DraftStamp, observation_message, ownership_message,
    )


TARGET = ChatTarget(
    "profile", "https://example.invalid", "window", "chat", "sandbox-3",
    "https://example.invalid/c/chat",
)
ATTEMPT = "00000000000040008000000000000001"


def stamp(text="", revision="rev-1"):
    raw = text.encode("utf-8")
    return DraftStamp(revision, len(raw), sha256(raw).hexdigest())


class Authority:
    """Exact message allowlists stand in for two independent signature checks."""

    approved_result = True
    observation = None
    ownership = None

    def approved(self, binding):
        return self.approved_result

    def verify_observation(self, message, signature):
        return (message, signature) == self.observation

    def verify_ownership(self, message, signature):
        return (message, signature) == self.ownership


class Observer:
    """This fake has no navigate, interrupt, clear, edit or send method."""

    def __init__(self, scenario):
        self.s = scenario
        self.calls = []
        self.sample = ChatObservation(
            request_id="r1", target=TARGET, observed_ms=10, authorized=True,
            active=True, busy=False, composer_ready=True, has_attachments=False,
            draft=stamp(),
        )
        self.on_read = lambda: None
        self.signature = b"observation"

    def observe(self, target, challenge):
        self.calls.append((target, challenge, self.s.db.in_transaction))
        self.on_read()
        self.s.authority.observation = (
            observation_message(challenge, self.sample), b"observation",
        )
        return self.sample, self.signature


class Scenario:
    """A033-shaped committed intent. One test uses the real submit boundary."""

    def __init__(self, case, seed=True):
        self.db = db = connect(Path(":memory:"))
        case.addCleanup(db.close)
        self.now = 10
        self.authority = Authority()
        self.observer = Observer(self)
        self.stage = {
            "stage_id": "fix", "goal": "Check regression", "dependencies": [],
            "allowed_paths": [], "expected_results": ["finding"],
            "required_checks": ["regression"], "completion_criteria": ["checked"],
            "max_attempts": 1, "approval_required": False,
        }
        self.policy = {
            "mode": "Standard", "readable": [], "editable": [], "creatable": [],
            "protected": [],
        }
        self.prepared = {
            "task_id": "task", "stage_id": "fix", "attempt_id": ATTEMPT,
            "chat_key": "chat", "workspace_key": "workspace",
            "source_commit": "a" * 40, "plan_digest": "b" * 64,
            "stage_digest": digest(self.stage), "policy_digest": digest(self.policy),
        }
        with transaction(db):
            create_schema(db)
        create_task(db, "task", "demo", {"route": "direct"}, 0)
        with transaction(db):
            self.fence = claim(db, "task", "owner", "chat", "workspace", 0, 100)
        approvals = {"approval_required": True, "approved": True}
        for n, state in enumerate((
            State.ANALYZING, State.PLANNING, State.APPROVAL_REQUIRED, State.PREPARING,
        )):
            transition(db, self.fence, n, state, approvals, n + 1)
        with transaction(db):
            db.execute("INSERT INTO stages VALUES ('task','fix',?)", (canonical_json(self.stage),))
            db.execute(
                "INSERT INTO attempts VALUES (?, 'task', 'fix', 1, 'OPEN', ?, 4, NULL)",
                (ATTEMPT, canonical_json(self.prepared)),
            )
            append_event(db, "task", "ATTEMPT_OPENED", {"attempt_id": ATTEMPT}, 4)
        self.version = transition(db, self.fence, 4, State.RUNNING, approvals, 5)
        self.binding = ChatBinding(self.fence, TARGET, "r1", "c" * 64)
        if seed:
            with transaction(db):
                db.execute(
                    "INSERT INTO requests VALUES ('r1',?,'handoff_stage',?,'INTENT',NULL,6,6)",
                    (ATTEMPT, self.binding.input_digest),
                )
                append_event(db, "task", "STAGE_HANDOFF_INTENT", {
                    "task_id": "task", "stage_id": "fix", "attempt_id": ATTEMPT,
                    "request_id": "r1", "input_digest": self.binding.input_digest,
                }, 6)

    def check(self, deadline_ms=30, **kwargs):
        # Reconstruct the guard every time: replay protection cannot rely on its memory.
        guard = ChatGuard(
            self.db, observer=self.observer, authority=self.authority, clock_ms=lambda: self.now,
        )
        return guard.check(self.binding, deadline_ms=deadline_ms, **kwargs)

    def observe(self, **kw):
        self.observer.sample = replace(self.observer.sample, **kw)

    def receipt(self, draft, binding=None):
        self.authority.ownership = (ownership_message(binding or self.binding, draft), b"writer")
        return b"writer"


class ChatGuardTests(unittest.TestCase):
    def test_empty_snapshot_consumes_only_metadata_not_a_send(self):
        s = Scenario(self)
        before = s.db.total_changes
        result = s.check()
        self.assertEqual((result.state, result.draft), ("EMPTY", stamp()))
        self.assertEqual(result.binding_digest, digest(asdict(s.binding)))
        target, challenge, in_transaction = s.observer.calls[0]
        self.assertEqual(target, TARGET)
        self.assertFalse(in_transaction)
        self.assertEqual((challenge.started_ms, challenge.deadline_ms), (10, 30))
        self.assertEqual(s.db.total_changes, before + 1)
        self.assertEqual(s.db.execute("SELECT status FROM requests").fetchone()[0], "INTENT")
        marker = history(s.db, "task")[-1]
        self.assertEqual(marker.kind, "CHAT_CHECK_STARTED")
        self.assertEqual(marker.payload, {
            "request_id": "r1", "binding_digest": result.binding_digest,
        })
        self.assertNotIn(TARGET.address, repr(result) + repr(s.binding))

    def test_real_handoff_does_not_convert_readiness_to_delivery(self):
        s = Scenario(self, seed=False)
        snapshots = []

        def submit(packet):
            s.binding = replace(s.binding, input_digest=packet["input_digest"])
            snapshots.append(s.check())
            return None  # No send, no receipt.

        def run():
            return handoff_stage(
                s.db, s.fence, expected_version=s.version, stage_id="fix", attempt_id=ATTEMPT,
                request_id="r1", policy=s.policy, now_ms=10,
                submit=submit, reconcile=lambda _: None,
                proofs={
                    "binding_digest": digest(s.prepared), "approval_required": False,
                    "approved_plan_digest": None, "cancelled": False, "budget_available": True,
                    "dependencies_verified": True, "workspace_verified": True,
                    "scope_verified": True,
                },
            )

        self.assertEqual(run()["status"], "NEEDS_INPUT")
        self.assertEqual(run()["status"], "NEEDS_INPUT")
        self.assertEqual([result.state for result in snapshots], ["EMPTY"])
        self.assertEqual(len(s.observer.calls), 1)

    def test_no_consent_or_wrong_lease_never_reads(self):
        for value in (False, None, 1, "true"):
            s = Scenario(self)
            s.authority.approved_result = value
            with self.subTest(value=value), self.assertRaises(ChatDenied):
                s.check()
            self.assertFalse(s.observer.calls)
        for kw in (
            {"target": replace(TARGET, chat_key="other")}, {"fence": Fence("task", "owner", 2)},
            {"fence": Fence("task", "other", 1)}, {"request_id": "r2"},
            {"input_digest": "d" * 64},
        ):
            s = Scenario(self)
            s.binding = replace(s.binding, **kw)
            with self.subTest(kw=kw), self.assertRaises(ChatConflict):
                s.check()
            self.assertFalse(s.observer.calls)

    def test_invalid_or_cross_origin_target_never_reads(self):
        for change in (
            {"address": "https://example.invalid.evil/c/chat"}, {"address": "file:///private"},
            {"address": "https://user@example.invalid/c/chat"}, {"origin": ""},
            {"window_id": " "}, {"plugin_id": None}, {"chat_key": "chat\n"},
        ):
            s = Scenario(self)
            s.binding = replace(s.binding, target=replace(TARGET, **change))
            with self.subTest(change=change), self.assertRaises(ChatGuardError):
                s.check()
            self.assertFalse(s.observer.calls)

    def test_even_signed_foreign_context_is_denied(self):
        for change in (
            {"profile_id": "other"}, {"window_id": "other"}, {"chat_key": "other"},
            {"plugin_id": "sandbox-30"}, {"address": TARGET.address + "-other"},
            {"origin": "https://other.invalid", "address": "https://other.invalid/c/chat"},
        ):
            s = Scenario(self)
            s.observe(target=replace(TARGET, **change))
            with self.subTest(change=change), self.assertRaises(ChatDenied):
                s.check()
            self.assertEqual([t for t, _, _ in s.observer.calls], [TARGET])

    def test_busy_or_unavailable_never_interrupts_or_polls(self):
        for change in (
            {"busy": True}, {"authorized": False}, {"active": False}, {"composer_ready": False},
            {"has_attachments": True}, {"request_id": "r2"},
        ):
            s = Scenario(self)
            s.observe(**change)
            with self.subTest(change=change), self.assertRaises(ChatDenied):
                s.check()
            self.assertEqual(len(s.observer.calls), 1)

    def test_uncertain_or_inconsistent_is_not_empty(self):
        for change in (
            {"draft": None}, {"busy": 0}, {"active": 1}, {"authorized": "yes"},
            {"composer_ready": None}, {"has_attachments": None}, {"observed_ms": True},
            {"draft": stamp(revision="")}, {"draft": replace(stamp(), size_bytes=False)},
            {"draft": replace(stamp(), size_bytes=1)}, {"draft": replace(stamp("x"), size_bytes=0)},
            {"draft": replace(stamp(), sha256="not-a-digest")},
        ):
            s = Scenario(self)
            s.observe(**change)
            with self.subTest(change=change), self.assertRaises(ChatGuardError):
                s.check()

    def test_foreign_draft_including_whitespace_or_invisible_text_is_preserved(self):
        for text in ("another person's text", " ", "\r\n", "\u200b"):
            s = Scenario(self)
            s.observe(draft=stamp(text))
            original = s.observer.sample
            with self.subTest(text=text), self.assertRaisesRegex(ChatDenied, "preserve"):
                s.check()
            self.assertEqual(s.observer.sample, original)

    def test_exact_independent_receipt_and_nothing_less(self):
        s = Scenario(self)
        draft = stamp("Привет\n")
        s.observe(draft=draft)
        result = s.check(ownership_signature=s.receipt(draft))
        self.assertEqual((result.state, result.draft), ("OWNED", draft))
        self.assertNotIn(draft.sha256, canonical_json(history(s.db, "task")[-1].payload))
        for other in (stamp("Привет"), replace(draft, revision="rev-2"), stamp()):
            s = Scenario(self)
            s.observe(draft=other)
            with self.subTest(other=other), self.assertRaises(ChatDenied):
                s.check(ownership_signature=s.receipt(draft))

    def test_same_text_other_owner_generation_or_request_is_not_proof(self):
        draft = stamp("identical")
        for change in (
            {"fence": Fence("task", "other", 1)}, {"fence": Fence("task", "owner", 2)},
            {"target": replace(TARGET, profile_id="other")},
            {"target": replace(TARGET, chat_key="other")},
            {"request_id": "r2"}, {"input_digest": "e" * 64},
        ):
            s = Scenario(self)
            s.observe(draft=draft)
            receipt = s.receipt(draft, replace(s.binding, **change))
            with self.subTest(change=change), self.assertRaises(ChatDenied):
                s.check(ownership_signature=receipt)

    def test_bad_signatures_and_nonboolean_verdicts(self):
        s = Scenario(self)
        s.observer.signature = b"forged"
        with self.assertRaises(ChatDenied):
            s.check()
        s = Scenario(self)
        s.authority.verify_observation = lambda *args: 1
        with self.assertRaises(ChatDenied):
            s.check()
        s = Scenario(self)
        s.observe(draft=stamp("text"))
        s.receipt(s.observer.sample.draft)
        with self.assertRaises(ChatDenied):
            s.check(ownership_signature=b"observation")
        s = Scenario(self)
        s.observe(draft=stamp("text"))
        s.authority.verify_ownership = lambda *args: "true"
        with self.assertRaises(ChatDenied):
            s.check(ownership_signature=b"forged")

    def test_prior_signed_observation_cannot_cross_challenge(self):
        old = Scenario(self)
        old.check()
        s = Scenario(self)
        # Even with an identical sample and request, the deadline is signed.
        s.authority.verify_observation = old.authority.verify_observation
        with self.assertRaises(ChatDenied):
            s.check(deadline_ms=29)

    def test_mutation_after_signature_check_cannot_turn_busy_into_idle(self):
        s = Scenario(self)
        s.observe(busy=True)
        verify = s.authority.verify_observation

        def mutate(message, signature):
            accepted = verify(message, signature)
            object.__setattr__(s.observer.sample, "busy", False)
            return accepted

        s.authority.verify_observation = mutate
        with self.assertRaisesRegex(ChatDenied, "busy"):
            s.check()

    def test_stale_or_already_held_intent_cannot_start_an_observation(self):
        for sql in (
            "UPDATE owners SET expires_ms = 10",
            "UPDATE requests SET status = 'ACKNOWLEDGED'",
            "UPDATE requests SET result_digest = 'receipt'",
            "UPDATE attempts SET ended_ms = 9",
            "DELETE FROM requests",
            "DELETE FROM events WHERE kind = 'STAGE_HANDOFF_INTENT'",
            "UPDATE events SET kind = 'STAGE_HANDOFF_NEEDS_INPUT' "
            "WHERE kind = 'STAGE_HANDOFF_INTENT'",
        ):
            s = Scenario(self)
            s.db.execute(sql)
            with self.subTest(sql=sql), self.assertRaises(ChatConflict):
                s.check()
            self.assertFalse(s.observer.calls)

    def test_late_verifier_and_descriptor_errors_fail_closed(self):
        s = Scenario(self)

        def late(*args):
            s.now = 30
            return True

        s.authority.verify_observation = late
        with self.assertRaises(ChatTimeout):
            s.check()

        class MissingObserver:
            @property
            def observe(self):
                raise ChatDenied("/private/internal")

        s = Scenario(self)
        s.observer = MissingObserver()
        with self.assertRaises(ChatGuardError) as caught:
            s.check()
        self.assertNotIn("/private", str(caught.exception))

    def test_reentrant_and_later_replays_do_not_read_again(self):
        s = Scenario(self)
        denied = []

        def reenter():
            with self.assertRaises(ChatConflict):
                s.check()
            denied.append(True)

        s.observer.on_read = reenter
        self.assertEqual(s.check().state, "EMPTY")
        self.assertEqual(denied, [True])
        with self.assertRaises(ChatConflict):
            s.check(deadline_ms=80)
        self.assertEqual(len(s.observer.calls), 1)

    def test_timeout_denial_and_port_failure_are_redacted_and_consumed(self):
        for error, expected in (
            (TimeoutError, ChatTimeout), (PermissionError, ChatDenied),
            (RuntimeError, ChatGuardError), (ChatDenied, ChatGuardError),
        ):
            s = Scenario(self)

            def fail():
                raise error("/private/session")

            s.observer.on_read = fail
            with self.subTest(error=error), self.assertRaises(expected) as caught:
                s.check()
            self.assertNotIn("/private", str(caught.exception))
            with self.assertRaises(ChatConflict):
                s.check()
            self.assertEqual(len(s.observer.calls), 1)

    def test_clock_and_lease_boundaries(self):
        for observed in (9, 11):
            s = Scenario(self)
            s.observe(observed_ms=observed)
            with self.assertRaises(ChatDenied):
                s.check()
        for deadline in (True, 1.5, 0, 10, 2**63):
            s = Scenario(self)
            with self.assertRaises(ChatGuardError):
                s.check(deadline_ms=deadline)
            self.assertFalse(s.observer.calls)
        for later in (9, 30, 31):
            s = Scenario(self)
            s.observer.on_read = lambda: setattr(s, "now", later)
            with self.assertRaises(ChatGuardError):
                s.check()
        s = Scenario(self)
        s.observer.on_read = lambda: setattr(s, "now", 100)
        with self.assertRaises(ChatTimeout):
            s.check(deadline_ms=200)
        self.assertEqual(s.observer.calls[0][1].deadline_ms, 100)

    def test_revocation_during_observation_prevents_readiness(self):
        for sql in (
            "UPDATE owners SET generation = 2", "UPDATE owners SET chat_key = 'other'",
            "UPDATE requests SET status = 'ACKNOWLEDGED'", "UPDATE attempts SET status = 'FAILED'",
            "UPDATE tasks SET state = 'CANCELLED'",
            "DELETE FROM events WHERE kind = 'CHAT_CHECK_STARTED'",
        ):
            s = Scenario(self)
            s.observer.on_read = lambda: s.db.execute(sql)
            with self.subTest(sql=sql), self.assertRaises(ChatConflict):
                s.check()
        s = Scenario(self)
        s.observer.on_read = lambda: setattr(s.authority, "approved_result", False)
        with self.assertRaises(ChatDenied):
            s.check()

    def test_uncommitted_or_failed_reservation_never_reads(self):
        s = Scenario(self)
        with transaction(s.db):
            with self.assertRaises(ChatConflict):
                s.check()
            self.assertTrue(s.db.in_transaction)
        s.db.execute(
            """CREATE TRIGGER reject_marker BEFORE INSERT ON events
               WHEN NEW.kind = 'CHAT_CHECK_STARTED'
               BEGIN SELECT RAISE(ABORT, '/private/internal'); END"""
        )
        with self.assertRaises(ChatGuardError) as caught:
            s.check()
        self.assertNotIn("/private", str(caught.exception))
        self.assertFalse(s.db.in_transaction)
        self.assertFalse(s.observer.calls)
        self.assertEqual(history(s.db, "task")[-1].kind, "STAGE_HANDOFF_INTENT")


if __name__ == "__main__":
    unittest.main()
