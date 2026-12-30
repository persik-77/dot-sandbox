"""Offline composition only. Run in a disposable source copy, Python 3.11+.

dot.py, CLI, queue, public handler, personal adapter, A039 and A041 are real
local modules. Direct ports consist of records in memory. All-zero wire data
and SHA-256 fixture tags are public test values, never keys or live evidence.
No listener, browser, network, install, dispatch, or real delivery.
"""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import bridge
from autopilot import browser_calibration, reply_correlation, personal_bridge, release

ROOT = Path(__file__).resolve().parents[1]
GOAL = "Проверить сортировку списка чисел с повторами."
ANSWER = "Один, два, два.\nГотово.".encode()
LABEL = "fixture-v1"
SESSION = bridge.Session("sample-session", "sample-profile", "sample-chat",
                         "sample-window", "sample-plugin", "https://example.invalid",
                         "https://example.invalid/sample", LABEL)
TARGET = browser_calibration.BrowserTarget(SESSION.profile_id, SESSION.origin, SESSION.window_id,
                            SESSION.chat_key, SESSION.plugin_id, SESSION.address,
                            "sample-browser", "sample-tab")
HEADERS = (("Host", "127.0.0.1"), ("Authorization", "Bearer " + "0" * 64))
TRANSCRIPT = (("system", "Тест"), ("user", "1 2"), ("assistant", "1 2"),
              ("user", GOAL))
BODY = json.dumps({"model": LABEL, "messages": [
    {"role": role, "content": text} for role, text in TRANSCRIPT
]}, ensure_ascii=False).encode("utf-8")


def canonical(record):
    return json.dumps(record, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def completion(service, rid):
    pairs = HEADERS + (("X-Session-Id", SESSION.session_id),
                       ("X-Request-Id", rid),
                       ("Content-Type", "application/json; charset=utf-8"),
                       ("Content-Length", str(len(BODY))))
    return service.handle_http("POST", "/v1/chat/completions", pairs, BODY)


class Records:
    """Synthetic, bounded, in-memory ports. No executor or persistent claim."""

    def __init__(self, tid, *, persist=True):
        self.tid = tid
        self.persist = persist
        self.trace = []
        self.request = self.receipt = None

    def adapter(self):
        return personal_bridge.create_personal_bridge(
            token="0" * 64, session=SESSION, target=TARGET, coordinator=self,
            observer=self, claim_observation=browser_calibration.CalibrationClaims(),
            verify_observation=self.check_sample, verify_response=self.check_reply)

    def reserve(self, request, *, deadline_ms):
        self.trace.append("reserve")
        if self.request is not None:
            return False
        self.request = request
        self.deadline = deadline_ms
        return True

    def guard(self, request, target, *, deadline_ms):
        return (request is self.request and request.session == SESSION and
                target == TARGET and deadline_ms == self.deadline)

    def observe(self, *, request_id, input_digest, deadline_ms):
        self.trace.append("sample")
        sample = browser_calibration.BrowserObservation(
            TARGET, request_id, input_digest, time.monotonic_ns() // 1_000_000,
            authenticated=True, window_active=True, tab_active=True,
            plugin_enabled=True, selected_plugin_count=1, draft_empty=True,
            chat_busy=False)
        fields = asdict(sample)
        del fields["signature"]
        self.sample_bytes = canonical({"domain": "autopilot.browser-observation.v1",
                                       "observation": fields})
        return replace(sample, signature=sha256(self.sample_bytes).digest())

    def check_sample(self, payload, tag):
        self.trace.append("check_sample")
        return payload == self.sample_bytes and tag == sha256(payload).digest()

    def offer_once(self, request, target, messages, *, deadline_ms, cancelled):
        if not self.guard(request, target, deadline_ms=deadline_ms) or cancelled():
            raise ValueError
        self.trace.append("fixture")
        self.transcript = messages
        return personal_bridge.Acceptance(request, self.tid, "stage", "attempt", "parent")

    def read_reply(self, accepted, *, deadline_ms, cancelled):
        self.trace.append("reply")
        envelope = dict(task_id=self.tid, stage_id="stage", attempt_id="attempt",
                        request_id=self.request.request_id, input_digest=sha256(BODY).hexdigest(),
                        profile_id=SESSION.profile_id, chat_key=SESSION.chat_key,
                        window_id=SESSION.window_id, plugin_id=SESSION.plugin_id,
                        session_id=SESSION.session_id, address=SESSION.address,
                        reply_to="parent", message_id="child", role="assistant", final=True,
                        status="SUCCEEDED", body_digest=sha256(ANSWER).hexdigest())
        self.reply_bytes = b"autopilot.a041.response.v1\0" + canonical(envelope)
        envelope["signature"] = sha256(self.reply_bytes).digest()
        return envelope, ANSWER

    def check_reply(self, payload, tag):
        self.trace.append("check_reply")
        return payload == self.reply_bytes and tag == sha256(payload).digest()

    def commit_receipt(self, accepted, receipt, *, deadline_ms, cancelled):
        self.trace.append("commit")
        if not self.persist or cancelled() or self.receipt is not None:
            return False
        self.receipt = receipt
        return True


class Composition(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="j9-five-", dir=ROOT)
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.state = self.work / "private-state"

    def cli(self, action, *args, stdin=b""):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(ROOT / "dot.py"),
             "autopilot", "--json", action, *args],
            cwd=self.work, env={"HOME": str(self.work), "LANG": "C.UTF-8",
                                "DOT_SANDBOX_AUTOPILOT_ROOT": str(self.state)},
            input=stdin, capture_output=True, timeout=15, check=False)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, b"")
        reply = json.loads(proc.stdout)
        self.assertIs(reply["ok"], True)
        self.assertEqual(reply["action"], action)
        self.assertNotIn(GOAL, json.dumps(reply, ensure_ascii=False))
        return reply

    def read(self, action, tid):
        return release.command(action, state_root=self.state, task_id=tid)

    def test_cli_task_and_personal_receipt_are_distinct(self):
        created = self.cli("start", "local-check", "--profile", "Conservative",
                           "--mode", "Quick", stdin=(GOAL + "\n").encode())
        tid = created["task_id"]
        self.assertEqual((created["state"], created["profile"], created["mode"]),
                         ("CREATED", "Conservative", "Quick"))
        self.assertEqual(self.read("inspect", tid), dict(created, action="inspect"))
        before = self.read("history", tid)
        records = Records(tid)
        handler = records.adapter()
        status, _, models = handler.handle_http("GET", "/v1/models", HEADERS, b"")
        self.assertEqual(status, 200)
        self.assertEqual([m["id"] for m in json.loads(models)["data"]], [LABEL])
        self.assertEqual(records.trace, [])
        status, headers, raw = completion(handler, "request-one")
        self.assertEqual(status, 200, raw)
        self.assertEqual(int(headers["Content-Length"]), len(raw))
        result = json.loads(raw)
        self.assertEqual((result["id"], result["model"]), ("chatcmpl-request-one", LABEL))
        self.assertEqual(result["choices"], [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": ANSWER.decode()}}])
        self.assertEqual(records.trace, ["reserve", "sample", "check_sample", "fixture",
                                         "reply", "check_reply", "commit"])
        self.assertEqual(records.transcript, TRANSCRIPT)
        self.assertIs(type(records.request), bridge.Request)
        self.assertIs(type(records.receipt), reply_correlation.Correlation)
        self.assertEqual((records.receipt.task_id, records.receipt.request_id,
                          records.receipt.input_digest, records.receipt.body_digest,
                          records.receipt.receipt_digest, records.receipt.next_action),
                         (tid, "request-one", sha256(BODY).hexdigest(),
                          sha256(ANSWER).hexdigest(), sha256(records.reply_bytes).hexdigest(),
                          "COLLECT"))
        self.assertEqual(self.cli("history", tid), before)
        report = self.cli("report", tid)
        self.assertEqual((report["state"], report["report"]["status"]), ("CREATED", "NOT_RUN"))

    def test_direct_and_facade_public_bridges_stay_unconfigured(self):
        personal = Records("synthetic-task").adapter()
        for factory in (bridge.create_bridge, release.public_bridge):
            with self.subTest(factory=factory.__module__):
                public = factory(token="0" * 64, backend=None)
                status, _, raw = public.handle_http("GET", "/v1/models", HEADERS, b"")
                self.assertEqual((status, json.loads(raw)), (200, {"object": "list", "data": []}))
                status, _, raw = completion(public, "public-query")
                self.assertEqual((status, json.loads(raw)["error"]["code"]), (503, "not_configured"))
        self.assertEqual(completion(personal, "personal-query")[0], 200)
        self.assertFalse(self.state.exists())

    def test_explicit_public_and_personal_backends_share_the_wire_contract(self):
        class TextOnly:
            sessions = (SESSION,)

            def reserve(self, request, *, deadline_ms):
                self.request = request
                return request.session == SESSION

            def ready(self, request, *, deadline_ms):
                return request is self.request

            def complete(self, request, messages, *, deadline_ms, cancelled):
                if request is not self.request or cancelled() or messages != TRANSCRIPT:
                    raise ValueError
                return bridge.Reply(request, ANSWER.decode())

        plain = TextOnly()
        public = release.public_bridge(token="0" * 64, backend=plain)
        records = Records("fixture-task")
        personal = records.adapter()
        results = []
        for handler, rid in ((public, "public-one"), (personal, "personal-one")):
            status, _, raw = completion(handler, rid)
            self.assertEqual(status, 200, raw)
            response = json.loads(raw)
            self.assertEqual(response.pop("id"), "chatcmpl-" + rid)
            self.assertIs(type(response.pop("created")), int)
            results.append(response)
        self.assertEqual(results[0], results[1])
        self.assertEqual(plain.request.input_digest, records.receipt.input_digest)
        self.assertNotEqual(plain.request.request_id, records.receipt.request_id)
        self.assertFalse(self.state.exists())

    def test_unconfirmed_fixture_receipt_is_not_a_completion(self):
        created = self.cli("start", "local-check", stdin=GOAL.encode())
        tid = created["task_id"]
        before = self.read("history", tid)
        records = Records(tid, persist=False)
        status, _, raw = completion(records.adapter(), "no-commit")
        self.assertEqual((status, json.loads(raw)["error"]["code"]), (502, "backend_error"))
        self.assertEqual(records.trace[-1], "commit")
        self.assertIsNone(records.receipt)
        self.assertNotIn("choices", json.loads(raw))
        self.assertEqual(self.read("history", tid), before)

    def test_release_start_then_cli_controls_are_local_only(self):
        task = release.command("start", state_root=self.state, project="local-check", goal=GOAL)
        tid = task["task_id"]
        self.assertEqual([t["task_id"] for t in self.cli("status")["tasks"]], [tid])
        for operation, expected in (("pause", "PAUSED"), ("resume", "ANALYZING"),
                                    ("cancel", "CANCELLED")):
            updated = self.cli(operation, tid)
            self.assertEqual(updated["state"], expected)
            self.assertGreater(updated["version"], task["version"])
            self.assertEqual(self.read("inspect", tid)["version"], updated["version"])
            task = updated
        self.assertEqual(self.read("report", tid)["report"]["status"], "NOT_RUN")

    def test_clarification_is_shared_not_dispatched(self):
        task = self.cli("start", "local-check", stdin=b"Goal:\n")
        tid = task["task_id"]
        self.assertEqual(task["state"], "NEEDS_INPUT")
        self.assertEqual(self.read("inspect", tid), dict(task, action="inspect"))
        self.assertEqual(self.cli("report", tid)["report"]["status"], "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
