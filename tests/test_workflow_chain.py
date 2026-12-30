"""Independent, in-process G3 checks. No transport, UI, account or real runner.

Exercise the public handler with a transcript, not a socket. The book below
survives handler replacement in one test only; it is NOT durable infrastructure.
"""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import os
from pathlib import Path
import tempfile
from hashlib import sha256
import json
import time
import unittest

from unittest.mock import patch

from autopilot import db_schema, db_migrations, task_journal, stage_attempts, action_reservations, task_ownership, state_location, plan_format, workspace_tree, stage_results, browser_calibration
from autopilot import commands, release
from autopilot.contracts import CheckStatus, ConflictError, State, canonical_json, digest
from autopilot.runtime import Meter, Supervisor, control
from autopilot.verification import Applied, Receipt, Snapshot, VerificationError, Verifier
from autopilot.personal_bridge import Acceptance, create_personal_bridge
from bridge import Session


def checksum(data):
    return sha256(data).hexdigest()


# Inert, public parser fixture; no secret, key store or session discovery.
MARKER = "0" * 64
CHAT = "/v1/chat/completions"
GOAL = "Correct the total in value.txt. Keep other files unchanged."
PATCH = (b"diff --git a/value.txt b/value.txt\n--- a/value.txt\n+++ b/value.txt\n"
         b"@@ -1 +1 @@\n-3\n+4\n")
BODY = json.dumps({"model": "fixture", "messages": [
    {"role": "user", "content": GOAL}]}).encode()
A = Session("sa", "pa", "ca", "wa", "plugin", "https://fixture.invalid",
            "https://fixture.invalid/a", "fixture")
B = replace(A, session_id="sb", profile_id="pb", chat_key="cb", window_id="wb",
            address="https://fixture.invalid/b")


def identity(session):
    return {k: getattr(session, k) for k in (
        "profile_id", "chat_key", "window_id", "plugin_id", "session_id", "address")}


def reference(rid="request-a"):
    return dict(task_id="task", stage_id="fix", attempt_id="trial",
                request_id=rid, input_digest=checksum(BODY))


class Book:
    def __init__(self):
        self.claims = {}
        self.pending = {}
        self.offers = []
        self.commits = {}
        self.calibrations = browser_calibration.CalibrationClaims()


class Transcript:
    """One prearranged exchange. All evidence, including signatures, is synthetic."""
    def __init__(self, book, session, ref, *, answer=PATCH, changes=None):
        self.book, self.session, self.ref = book, session, ref
        self.target = browser_calibration.BrowserTarget(
            session.profile_id, session.origin, session.window_id, session.chat_key,
            session.plugin_id, session.address, "browser", "tab-" + session.session_id)
        self.answer = answer
        self.sent = "synthetic-" + ref["request_id"]
        self.envelope = dict(ref, **identity(session), reply_to=self.sent,
                             message_id="answer-" + ref["request_id"], role="assistant",
                             final=True, status="SUCCEEDED", body_digest=checksum(answer))
        self.envelope.update(changes or {})
        self.canonical = b"autopilot.a041.response.v1\0" + json.dumps(
            self.envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

    def handler(self):
        return create_personal_bridge(
            token=MARKER, session=self.session, target=self.target, coordinator=self,
            observer=self, claim_observation=self.book.calibrations,
            verify_observation=lambda data, sig: (data, sig) == (self.view, b"view"),
            verify_response=lambda data, sig: (data, sig) == (self.canonical, b"response"))

    def reserve(self, request, *, deadline_ms):
        if (request.session != self.session or request.request_id != self.ref["request_id"]
                or request.input_digest != self.ref["input_digest"]
                or request.request_id in self.book.claims
                or self.session.chat_key in self.book.pending):
            return False
        self.book.claims[request.request_id] = request
        return True

    def guard(self, request, target, *, deadline_ms):
        return self.book.claims.get(request.request_id) is request and target == self.target

    def observe(self, *, request_id, input_digest, deadline_ms):
        observation = browser_calibration.BrowserObservation(
            self.target, request_id, input_digest, time.monotonic_ns() // 1_000_000,
            True, True, True, True, 1, True, False, b"view")
        self.view = browser_calibration.observation_payload(observation)
        return observation

    def offer_once(self, request, target, messages, *, deadline_ms, cancelled):
        if (cancelled() or messages != (("user", GOAL),) or target != self.target
                or self.session.chat_key in self.book.pending):
            raise PermissionError
        self.book.offers.append(request.request_id)
        self.book.pending[self.session.chat_key] = request.request_id
        return Acceptance(request, self.ref["task_id"], self.ref["stage_id"],
                          self.ref["attempt_id"], self.sent)

    def read_reply(self, accepted, *, deadline_ms, cancelled):
        return dict(self.envelope, signature=b"response"), self.answer

    def commit_receipt(self, accepted, receipt, *, deadline_ms, cancelled):
        rid = accepted.request.request_id
        if (cancelled() or self.book.pending.get(self.session.chat_key) != rid
                or rid in self.book.commits):
            return False
        self.book.commits[rid] = receipt
        del self.book.pending[self.session.chat_key]
        return True


def post(transcript, *, session=None, body=BODY, handler=None):
    pairs = (("Authorization", "Bearer " + MARKER), ("Host", "127.0.0.1"),
             ("X-Session-ID", (session or transcript.session).session_id),
             ("X-Request-ID", transcript.ref["request_id"]),
             ("Content-Type", "application/json"), ("Content-Length", str(len(body))))
    return (handler or transcript.handler()).handle_http("POST", CHAT, pairs, body)


class DeliveryBoundary(unittest.TestCase):
    def setUp(self):
        self.book = Book()

    def test_rejected_reply_cannot_commit_a_receipt_before_outer_validation(self):
        # The response is correlated but unsuitable for delivery. A 502 alone
        # is too late if the inner layer already released the pending session.
        bad = Transcript(self.book, A, reference(), answer=b"fixture " + MARKER.encode())
        code, _, raw = post(bad)
        self.assertEqual(code, 502)
        self.assertNotIn(MARKER.encode(), raw)
        self.assertEqual(self.book.offers, ["request-a"])
        self.assertEqual(len(self.book.commits), 0, "502 must leave no committed receipt")
        self.assertEqual(self.book.pending, {A.chat_key: "request-a"})
        self.assertEqual(post(Transcript(self.book, A, reference("other")))[0], 409)
        self.assertEqual(self.book.offers, ["request-a"])

    def test_foreign_final_fences_only_that_chat_even_after_handler_replacement(self):
        bad = Transcript(self.book, A, reference(), changes=identity(B))
        self.assertEqual(post(bad)[0], 502)
        self.assertFalse(self.book.commits)
        self.assertEqual(post(bad)[0], 409)
        self.assertEqual(post(Transcript(self.book, A, reference("new-a")))[0], 409)
        good = Transcript(self.book, B, reference("request-b"))
        self.assertEqual(post(good)[0], 200)
        self.assertEqual(self.book.offers, ["request-a", "request-b"])
        self.assertEqual(list(self.book.commits), ["request-b"])
        self.assertEqual(self.book.pending, {A.chat_key: "request-a"})

    def test_wrong_session_and_changed_bytes_never_reach_an_offer(self):
        tx = Transcript(self.book, A, reference())
        self.assertEqual(post(tx, session=B)[0], 404)
        self.assertEqual(post(tx, body=BODY + b"\n")[0], 409)
        self.assertFalse(self.book.claims)
        self.assertFalse(self.book.offers)
        self.assertEqual(post(tx)[0], 200)
        self.assertEqual(post(tx)[0], 409)
        self.assertEqual(self.book.offers, ["request-a"])

    def test_cancellation_scoped_to_active_session_suppresses_late_final(self):
        tx = Transcript(self.book, A, reference())
        handler = tx.handler()
        original = tx.read_reply
        codes = []

        def interrupt(*args, **kwargs):
            for session in (B, A):
                headers = {"Authorization": "Bearer " + MARKER,
                           "X-Session-ID": session.session_id}
                codes.append(handler.handle("POST", CHAT + "/request-a/cancel", headers, b"")[0])
            return original(*args, **kwargs)

        tx.read_reply = interrupt
        code, _, raw = post(tx, handler=handler)
        self.assertEqual((codes, code), ([404, 202], 499))
        self.assertNotIn(b"diff --git", raw)
        self.assertFalse(self.book.commits)
        self.assertEqual(post(tx)[0], 409)
        self.assertEqual(self.book.offers, ["request-a"])


def now():
    return time.time_ns() // 1_000_000


SOURCE = {"value.txt": (b"3\n", False)}
PROTECTED = {"checks/expected.txt": (b"4\n", False)}
WRONG = PATCH.replace(b"+4\n", b"+5\n")
CHECKS = {"total": ("two_plus_two",)}
CEILING = Meter(8, 4096, 4096)


class OfflineChain(unittest.TestCase):
    """The test coordinates the components; CLI start alone never does this."""
    def setUp(self):
        folder = Path(__file__).resolve().parent
        self.private = Path(self.enterContext(tempfile.TemporaryDirectory(dir=folder)))
        self.state = self.private / "state"
        self.store = self.private / "artifacts"
        self.store.mkdir(mode=0o700)
        self.book = Book()
        created = self.cli("start", "fixture", "--goal", GOAL)
        self.assertEqual((created["state"], created["route"]), ("CREATED", "direct"))
        self.tid = created["task_id"]
        self.assertEqual(self.cli("report", self.tid)["report"]["status"], "NOT_RUN")
        self.connect()
        self.prepare()
        self.runs, self.feedback = [], []

    def cli(self, *args):
        out, err = StringIO(), StringIO()
        with patch.dict(os.environ, {"DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)}):
            with redirect_stdout(out), redirect_stderr(err):
                code = commands.main([*args, "--json"])
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertNotIn(GOAL, out.getvalue())
        self.assertNotIn(str(self.private), out.getvalue())
        return json.loads(out.getvalue())

    def connect(self):
        self.db = db_schema.connect(state_location.state_path(self.state))
        self.addCleanup(self.db.close)
        db_migrations.migrate(self.db)

    def prepare(self):
        db, tid, at = self.db, self.tid, now()
        with task_journal.transaction(db):
            self.owner = task_ownership.claim(db, tid, "test-owner", A.chat_key, "copy", at, 60_000)
        version = 0
        for state in (State.ANALYZING, State.PLANNING, State.PREPARING):
            proof = {"approval_required": False} if state is State.PREPARING else {}
            version = task_journal.transition(db, self.owner, version, state, proof, at)
        stage = {"stage_id": "fix", "goal": GOAL, "dependencies": [],
                 "allowed_paths": ["value.txt"], "expected_results": ["a patch"],
                 "required_checks": list(CHECKS), "completion_criteria": ["total is four"],
                 "approval_required": False, "max_attempts": 2}
        self.plan = plan_format.plan_digest({"version": 1, "task_id": tid, "stages": [stage]})
        prep = dict(task_id=tid, stage_id="fix", chat_key=A.chat_key, workspace_key="copy",
                    plan_digest=self.plan, stage_digest=digest(stage), route="direct")
        with task_journal.transaction(db):
            db.execute("INSERT INTO stages VALUES(?,?,?)", (tid, "fix", canonical_json(stage)))
            self.aid = stage_attempts.begin_attempt(db, tid, "fix", prep, at)
            task_journal.append_event(db, tid, "ATTEMPT_OPENED", {"attempt_id": self.aid}, at)
        self.workspace = workspace_tree.prepare_workspace(
            task_id=tid, stage_id="fix", attempt_id=self.aid, source_commit="a"*40,
            expected_commit="a"*40, blobs=[(k, *v) for k, v in SOURCE.items()],
            baseline_files={k: {"sha256": checksum(v), "executable": x}
                            for k, (v, x) in SOURCE.items()},
            workspace_bytes=4096, editable=("value.txt",),
            policy={"mode": "Standard", "readable": tuple(SOURCE), "editable": ["value.txt"],
                    "creatable": [], "protected": list(PROTECTED)})
        sup = Supervisor(db, self.owner, version)
        version, self.ref = sup.reserve_prepared(
            checksum(BODY), CEILING, binding_digest=digest(dict(prep, attempt_id=self.aid)),
            now_ms=now(), available=True)
        self.sup = Supervisor(db, self.owner, version)
        self.rid = self.ref["request_id"]
        self.assertEqual(self.sup.inspect(now_ms=now())["reference"], self.ref)
        self.assertEqual(action_reservations.lookup(db, self.rid)["status"], "INTENT")

    def exchange(self, answer=PATCH):
        tx = Transcript(self.book, A, self.ref, answer=answer)
        code, _, raw = post(tx)
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertEqual(data["id"], "chatcmpl-" + self.rid)
        body = data["choices"][0]["message"]["content"].encode()
        receipt = self.book.commits[self.rid]
        self.assertEqual({k: getattr(receipt, k) for k in self.ref}, self.ref)
        self.assertEqual((receipt.next_action, receipt.replayed), ("COLLECT", False))
        self.assertEqual(receipt.receipt_digest, checksum(tx.canonical))
        self.assertEqual(receipt.body_digest, checksum(body))
        self.assertEqual(action_reservations.lookup(self.db, self.rid)["status"], "INTENT")
        # A041 correlation, A034 manifest and runtime patch digest are distinct.
        evidence = dict(self.ref, status=receipt.status, artifacts=[
            dict(name="patch", path="changes.patch", digest=receipt.body_digest,
                 size_bytes=len(body))])
        args = dict(expected_artifacts={"patch": "changes.patch"}, max_bytes=4096,
                    artifacts={"changes.patch": body}, cancelled=False, writers_stopped=True)
        with self.assertRaises(stage_results.ResultRefused):
            stage_results.collect_result(self.ref, evidence, frozen=False, **args)
        result = stage_results.collect_result(self.ref, evidence, frozen=True, **args)
        self.assertIs(result.next_state, State.VERIFYING)
        self.assertNotEqual(result.result_digest, result.artifacts[0].digest)
        self.received = body
        self.ack = dict(self.ref, result_digest=result.artifacts[0].digest)

    def reconcile(self):
        version = self.sup.reconcile(self.ack, Meter(2, len(BODY) + len(self.received), 64),
                                     now_ms=now(), available=True, writers_stopped=True, frozen=True)
        self.sup = Supervisor(self.db, self.owner, version)
        self.assertEqual(self.cli("inspect", self.tid)["state"], "VERIFYING")
        self.assertEqual(action_reservations.lookup(self.db, self.rid)["result_digest"], checksum(self.received))
        self.assertEqual(self.cli("report", self.tid)["report"]["status"], "UNAVAILABLE")

    def verify(self, candidate):
        info = self.store.stat()
        snapshot = Snapshot(self.workspace.workspace_id, self.workspace.source_commit,
                            dict(SOURCE), {"value.txt": (candidate, False)}, dict(PROTECTED),
                            True, True, True, True, True, False, (info.st_dev, info.st_ino))

        def replay(request):
            # An oracle for two inert one-line patches; no parser or shell.
            value = {PATCH: b"4\n", WRONG: b"5\n"}[request.patch]
            clean = request.baseline == (("value.txt", b"3\n", False),)
            return Applied(request.request_id, request.binding_digest, clean,
                           {"value.txt": (value, False)})

        def runner(request):
            self.runs.append((request.phase, request.request_id))
            good = (request.protected == (("checks/expected.txt", b"4\n", False),)
                    and request.files == (("value.txt", request.protected[0][1], False),))
            status = CheckStatus.PASSED if good else CheckStatus.FAILED
            return Receipt(request.request_id, request.binding_digest, request.check_id,
                           int(not good), 1, 0, (("two_plus_two", status),))

        self.verifier = Verifier(
            executor_id="fixture", required=CHECKS, protected=PROTECTED,
            plan_digest=self.plan, image_id="sha256:" + "d"*64, verifier_digest="e"*64,
            max_attempts=2, observe=lambda: snapshot, replay=replay, runner=runner,
            feedback=lambda item: self.feedback.append(item) is None)
        return self.verifier.verify(self.workspace, executor_id="fixture", patch=self.received)

    def test_bound_patch_passes_both_checks_and_is_revoked_on_cancellation(self):
        self.exchange()
        self.reconcile()
        result = self.verify(b"4\n")
        self.assertTrue(result.passed)
        self.assertEqual([phase for phase, _ in self.runs], ["candidate", "replay"])
        self.assertNotEqual(self.runs[0][1], self.runs[1][1])
        exported = self.verifier.export(self.store, binding=result.binding)
        self.assertEqual((exported / "changes.patch").read_bytes(), self.received)
        review = release.review_attempt(self.sup, exported, binding=result.binding, now_ms=now())
        self.assertEqual(review, dict(task_id=self.tid, stage_id="fix",
                                      attempt_id=self.aid, status="PASSED"))
        self.assertEqual(self.cli("inspect", self.tid)["state"], "VERIFYING")
        self.assertFalse(self.feedback)
        control(self.db, self.owner, self.sup.version, "cancel", now_ms=now())
        with self.assertRaises(release.ReleaseError):
            release.review_attempt(self.sup, exported, binding=result.binding, now_ms=now())
        self.assertEqual(self.cli("inspect", self.tid)["state"], "CANCELLED")
        self.assertEqual(self.book.offers, [self.rid])

    def test_correlated_wrong_patch_requires_repair_and_has_no_export(self):
        self.exchange(WRONG)
        self.reconcile()
        result = self.verify(b"5\n")
        self.assertFalse(result.passed)
        self.assertEqual(result.results, (("total", CheckStatus.FAILED),))
        self.assertEqual(len(self.feedback), 1)
        self.assertEqual(self.feedback[0].failures, (("candidate", "total", "two_plus_two"),))
        self.assertEqual(self.feedback[0].remaining_attempts, 1)
        with self.assertRaises(VerificationError):
            self.verifier.export(self.store, binding=result.binding)
        self.assertEqual(list(self.store.iterdir()), [])
        self.assertEqual(self.book.offers, [self.rid])
        self.assertEqual(self.cli("report", self.tid)["report"]["status"], "UNAVAILABLE")

    def test_lost_ack_reopens_sqlite_and_reconciles_only_the_existing_intent(self):
        self.exchange()
        held = self.sup.checkpoint("ack_lost", now_ms=now())
        self.db.close()
        self.connect()
        self.sup = Supervisor(self.db, self.owner, held)
        view = self.sup.inspect(now_ms=now())
        self.assertEqual((view["state"], view["reference"]), ("NEEDS_INPUT", self.ref))
        self.assertFalse(view["acknowledged"])
        with self.assertRaises(ConflictError):
            self.sup.reserve(checksum(BODY), CEILING, now_ms=now())
        self.assertEqual(post(Transcript(self.book, A, self.ref))[0], 409)
        self.reconcile()
        events = [e["kind"] for e in self.cli("history", self.tid)["events"]]
        for kind in ("ATTEMPT_OPENED", "R46_BOOKED", "R46_RECEIPT"):
            self.assertEqual(events.count(kind), 1)
        self.assertEqual(self.book.offers, [self.rid])
        self.assertEqual(self.sup.inspect(now_ms=now())["reserved"], view["reserved"])

    def test_second_task_cannot_take_a_chat_with_an_unresolved_intent(self):
        self.sup.checkpoint("ack_lost", now_ms=now())
        second = self.cli("start", "fixture", "--goal", GOAL)["task_id"]
        self.assertNotEqual(second, self.tid)
        with self.assertRaises(ConflictError), task_journal.transaction(self.db):
            task_ownership.claim(self.db, second, "second", A.chat_key, "other-copy", now(), 60_000)
        with task_journal.transaction(self.db):
            other = task_ownership.claim(self.db, second, "second", B.chat_key, "other-copy", now(), 60_000)
        self.assertEqual(other.task_id, second)
        self.assertEqual(self.cli("report", second)["report"]["status"], "NOT_RUN")
        self.assertEqual(self.cli("inspect", self.tid)["state"], "NEEDS_INPUT")
        self.assertEqual(action_reservations.lookup(self.db, self.rid)["status"], "INTENT")
        self.assertFalse(self.book.offers)
