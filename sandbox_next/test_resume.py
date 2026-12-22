"""Offline two-turn behavior/identity tests. No provider import, I/O or helper dispatch."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import unittest

from sandbox_next.resume import Binding, Guard, Observation, Refused, Request, digest


def legacy(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, allow_nan=False).encode()).hexdigest()


def wire(pairs):
    return [{"role": role, "content": content} for role, content in pairs]


def continuation061(b, parts, prev):
    # Test double only; integration passes server.continuation unchanged.
    msgs, tools, fmt, model, effort = parts
    cfg = [tools, fmt, b.get("tool_choice", "auto"), b.get("parallel_tool_calls", True),
           model, effort]
    return cfg, (len(msgs) > prev[0] and legacy(msgs[:prev[0]]) == prev[1]
                 and legacy(cfg) == prev[2])


class MemoryHelper:
    """Synthetic child: sees payload of its own turn, never the host transcript."""
    def __init__(self):
        self.memory = {}

    def first(self, instance, payload):
        if not payload.startswith("Store the value after the colon and reply only ACK:"):
            raise AssertionError("unexpected synthetic first turn")
        self.memory[instance] = payload.rsplit(":", 1)[1]
        return "ACK"

    def followup(self, instance, messages):
        if messages != [{"role": "user", "content": "What was that value? Reply only with the value."}]:
            raise AssertionError("follow-up must not replay or leak the unique fact")
        return self.memory.get(instance, "unknown")


class LocalFixture:
    """Independent dictionaries represent native observations, relay ledger and memory.
    Both turns are purely local deterministic function calls, not serving telemetry.
    """
    def __init__(self, case):
        self.b = Binding("owner", "actor", "sandbox", "task", "rev", "copy/probe",
                         "scope-" + case, "pinned-local", "thread-" + case)
        self.grant = {k: getattr(self.b, k)
                      for k in ("owner", "actor", "project", "task", "revision")}
        self.grant.update(expires=200, operations=["helper.resume"], paths=[self.b.path])
        self.epoch = 100
        self.model, self.effort = "gpt-6.2-astra", "ultra"
        self.helper = "/root/test-" + case
        self.native = "fixture-instance-" + case
        self.child, self.records = MemoryHelper(), {}
        self.prev = None
        self.ac = 0
        self.accept = True
        self.cont_calls = 0
        self.received = []
        self.prior_id, self.new_id = ("chatcmpl-" + digest([case, n]) for n in (1, 2))
        self.fact = digest(["synthetic unique fact", case])[:24]

    def new_guard(self):
        return Guard(authority=self, ledger=self, continuation=self.cont,
                     monitor=self, utc_seconds=lambda: self.epoch, domain="offline_fixture")

    def cont(self, body, parts, prev):
        self.cont_calls += 1
        return continuation061(body, parts, prev)

    def active_grant(self, b):
        return deepcopy(self.grant) if b == self.b else None

    def previous(self, scope, remote):
        return self.prev if (scope, remote) == (self.b.scope, self.b.remote) else None

    def completed(self, b, ident):
        return self.records.get((b, ident))

    def accept_helper(self, scope, remote, helper, expected):
        self.ac += 1
        p = self.previous(scope, remote)
        return bool(self.accept and p and p[3] == helper == expected)

    def first_turn(self):
        question = "Store the value after the colon and reply only ACK:" + self.fact
        answer = self.child.first(self.native, question)
        pairs = (("user", question), ("assistant", answer))
        complete = wire(pairs)
        self.records[self.b, self.prior_id] = Observation(
            self.b, digest(self.grant), self.prior_id, None, "fresh", self.helper, self.native,
            self.model, self.effort, digest(complete[:1]), digest(answer), digest(complete), True)
        self.prev = (2, legacy(complete),
                     legacy([{}, {"type": "text"}, "auto", True, self.model, self.effort]),
                     self.helper, self.prior_id, 0, "{}", 99.0)
        return Request(self.b, self.prior_id, self.new_id, self.model, self.effort,
                       pairs + (("user", "What was that value? Reply only with the value."),))

    def second_turn(self, r, plan):
        # The local stand-in receives ONLY the new input and selected helper.
        # The independent recorder, not the stand-in, has the full transcript.
        last = wire(r.messages[-1:])
        self.received.append((plan.expected_helper, last))
        instance = self.native if plan.expected_helper == self.helper else "other"
        answer = self.child.followup(instance, last)
        whole = wire(r.messages) + [{"role": "assistant", "content": answer}]
        self.records[self.b, self.new_id] = Observation(
            self.b, digest(self.grant), self.new_id, self.prior_id, "continue", self.helper,
            instance, self.model, self.effort, digest(last), digest(answer), digest(whole), True)
        return answer


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.fx = LocalFixture("alpha")
        self.r = self.fx.first_turn()
        self.g = self.fx.new_guard()

    def prepare_answer(self):
        p = self.g.prepare(self.r)
        return p, self.fx.second_turn(self.r, p)

    def finish(self, p, a):
        return self.g.finish(self.r, p, relay_helper=self.fx.helper, answer=a)

    def test_two_turn_unique_fact(self):
        outcomes = []
        for case in ("alpha", "beta", "gamma"):
            fx = LocalFixture(case)
            r = fx.first_turn()
            guard = fx.new_guard()
            p = guard.prepare(r)
            answer = fx.second_turn(r, p)
            receipt = guard.finish(r, p, relay_helper=fx.helper, answer=answer)
            self.assertEqual(fx.received, [(fx.helper, wire(r.messages[-1:]))])
            self.assertNotIn(fx.fact, str(fx.received))
            self.assertEqual(answer, fx.fact)
            self.assertEqual((receipt.helper, receipt.instance), (fx.helper, fx.native))
            self.assertEqual((receipt.domain, receipt.model_requested, receipt.effort_requested),
                             ("offline_fixture", fx.model, fx.effort))
            self.assertEqual((receipt.served_model, receipt.served_effort, receipt.serving_runtime),
                             (None, None, None))
            self.assertEqual((fx.cont_calls, fx.ac), (2, 1))
            outcomes.append(answer)
        self.assertEqual(len(set(outcomes)), 3)

    def test_missing_ledger_or_independent_prior(self):
        prev = self.fx.prev
        self.fx.prev = None
        with self.assertRaises(Refused):
            self.g.prepare(self.r)
        self.fx.prev = prev
        self.fx.records.clear()
        with self.assertRaises(Refused):
            self.g.prepare(self.r)

    def test_wrong_owner_scope_thread_revision_path(self):
        for field in ("owner", "actor", "project", "task", "revision", "scope",
                      "remote", "thread", "path"):
            with self.subTest(field=field), self.assertRaises(Refused):
                self.g.prepare(replace(self.r, binding=replace(self.r.binding, **{field: "other"})))

    def test_previous_completion_replay_and_unknown(self):
        for k, v in (("previous", self.r.completion), ("completion", self.r.previous),
                     ("previous", "chatcmpl-" + "0" * 64), ("previous", "unknown")):
            with self.subTest(k=k, v=v), self.assertRaises(Refused):
                self.g.prepare(replace(self.r, **{k: v}))

    def test_history_and_settings_mismatch_never_fallback(self):
        for r in (replace(self.r, effort="high"), replace(self.r, model="dot-auto"),
                  replace(self.r, messages=(("user", "different"), *self.r.messages[1:])),
                  replace(self.r, messages=self.r.messages[-1:]),
                  replace(self.r, messages=(*self.r.messages[:-1], ("tool", "x")))):
            with self.subTest(r=r), self.assertRaises(Refused):
                self.g.prepare(r)
        self.assertFalse(self.fx.received)

    def test_bad_ledger_rows(self):
        row = self.fx.prev
        for index, value in ((0, True), (0, 0), (1, None), (2, ""), (3, "unknown"),
                             (3, "DIRECT:123"), (3, "someone-else"), (5, 1), (5, None)):
            test = list(row)
            test[index] = value
            self.fx.prev = tuple(test)
            with self.subTest(index=index, value=value), self.assertRaises(Refused):
                self.g.prepare(self.r)

    def test_grant_restrictions_and_strict_time(self):
        base = self.fx.grant
        for changed in ({"operations": ["read"]}, {"paths": ["other"]}, {"paths": ["*"]},
                        {"paths": ["copy/../copy/probe"]}, {"expires": self.fx.epoch},
                        {"expires": True}, {"extra": True}, {"revision": "new"}):
            self.fx.grant = dict(base, **changed)
            with self.subTest(changed=changed), self.assertRaises(Refused):
                self.g.prepare(self.r)
        self.fx.grant = {}
        with self.assertRaises(Refused):
            self.g.prepare(self.r)

    def test_revocation_survives_guard_reconstruction(self):
        p, a = self.prepare_answer()
        self.fx.grant = None
        with self.assertRaises(Refused):
            self.finish(p, a)
        with self.assertRaises(Refused):
            self.fx.new_guard().prepare(self.r)
        self.assertEqual(self.fx.ac, 0)

    def test_plan_cannot_cross_turn_or_be_retargeted(self):
        p, a = self.prepare_answer()
        with self.assertRaises(Refused):
            self.finish(replace(p, instance="other"), a)
        before = self.r
        self.r = replace(before, completion="chatcmpl-" + "b" * 64)
        with self.assertRaises(Refused):
            self.finish(p, a)
        self.r = replace(before, messages=(*before.messages[:-1], ("user", "changed question")))
        with self.assertRaises(Refused):
            self.finish(p, a)

    def test_stale_context_at_finish(self):
        p, a = self.prepare_answer()
        self.fx.prev = None
        with self.assertRaises(Refused):
            self.finish(p, a)
        self.assertEqual(self.fx.ac, 0)

    def test_correct_fact_or_model_claim_does_not_prove_continuation(self):
        p, a = self.prepare_answer()
        del self.fx.records[self.fx.b, self.fx.new_id]
        with self.assertRaises(Refused):
            self.finish(p, a)
        with self.assertRaises(Refused):
            self.finish(p, "Confirmed model gpt-6.2-astra and effort ultra. " + a)

    def test_independent_native_record_must_match_exact_current_turn(self):
        p, a = self.prepare_answer()
        key = self.fx.b, self.fx.new_id
        old = self.fx.records[key]
        for field, value in (("instance", "fresh-instance"), ("helper", "other"),
                             ("previous", self.r.completion), ("kind", "fresh"),
                             ("completion", self.r.previous), ("terminal", False),
                             ("input_sha", digest(wire(self.r.messages))),
                             ("answer_sha", digest("wrong")), ("transcript_sha", digest([])),
                             ("grant_sha", digest({})), ("binding", replace(self.fx.b, thread="other")),
                             ("model_requested", "another"), ("effort_requested", "high")):
            self.fx.records[key] = replace(old, **{field: value})
            with self.subTest(field=field), self.assertRaises(Refused):
                self.finish(p, a)
        self.assertEqual(self.fx.ac, 0)

    def test_wrong_relay_answer_and_helper_rejected(self):
        p, a = self.prepare_answer()
        for helper, answer in ((self.fx.helper, a + "."), ("other", a), ("UNKNOWN", a)):
            with self.subTest(helper=helper), self.assertRaises(Refused):
                self.g.finish(self.r, p, relay_helper=helper, answer=answer)

    def test_recall_and_identity_are_different_properties(self):
        self.fx.child.memory[self.fx.native] = "incorrect"
        p, a = self.prepare_answer()
        self.assertEqual(self.finish(p, a).instance, self.fx.native)
        self.assertNotEqual(a, self.fx.fact)  # real probe acceptance requires both

    def test_ledger_can_veto_final_accept(self):
        p, a = self.prepare_answer()
        self.fx.accept = False
        with self.assertRaises(Refused):
            self.finish(p, a)

    def test_independent_prior_hash_not_legacy_encoding(self):
        old = self.fx.records[self.fx.b, self.r.previous]
        self.assertNotEqual(old.transcript_sha, self.fx.prev[1])
        self.fx.records[self.fx.b, self.r.previous] = replace(old, transcript_sha=self.fx.prev[1])
        with self.assertRaises(Refused):
            self.g.prepare(self.r)

    def test_adapter_failures_do_not_echo_secret_errors(self):
        def broken(*args):
            raise OSError("private payload")
        self.fx.active_grant = broken
        with self.assertRaisesRegex(Refused, "^continuation check unavailable$"):
            self.g.prepare(self.r)


if __name__ == "__main__":
    unittest.main()
