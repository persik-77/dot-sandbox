"""Disposable AI Playground fixture: test the coordinator without executing any code from files."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import unittest

from sandbox_next.repair import Denied, Edit, Gate, Plan, Verdict, canonical, digest, repair


AI = "playground.py"
TEST = "test_playground.py"
BEFORE = "    return total - earned"
AFTER = "    return total + earned"
WRONG = "    return total + 0"
SRC = "def add_points(total, earned):\n" + BEFORE + "\n"
SUITE = """import unittest
from playground import add_points

class Scores(unittest.TestCase):
    def test_gain(self):
        self.assertEqual(add_points(5, 2), 7)

    def test_zero(self):
        self.assertEqual(add_points(5, 0), 5)
"""
IDS = ("test_playground.Scores.test_gain", "test_playground.Scores.test_zero")


class LocalEditor:
    def __init__(self):
        self.edits = [Edit(2, BEFORE, AFTER)]
        self.calls = []

    def propose(self, source, failing_case, attempt):
        self.calls.append((source, failing_case, attempt))
        return self.edits[attempt - 1]


class OwnerFixture:
    """In-memory *owner* test double; no operating-system worker/isolation claim."""
    def __init__(self):
        self.original = {AI: SRC, TEST: SUITE}
        self.time = 10
        self.p = Plan(SRC.encode(), SUITE.encode(), digest(SRC.encode()), digest(SUITE.encode()),
                      IDS, IDS[0], "grant1", digest(b"synthetic immutable control manifest"))
        self.flag = ""
        self.cleaned = []
        self.pending = {}
        self.observed = {}
        self.tickets = []
        self.releases = []
        self.last = None
        self.launches = []
        self.saved_callback = None

    def clock(self):
        return self.time

    def plan(self, scope):
        if self.flag == "stopped":
            raise ValueError("private host detail")
        return self.p

    def gate(self, t):
        g = Gate(t, self.time, self.p.instance, self.p.controls, True, True, True, True)
        if self.flag in ("active", "disposable", "sanitized", "original_intact"):
            return replace(g, **{self.flag: False})
        if self.flag == "bool-ish":
            return replace(g, active=1)
        if self.flag == "other-instance":
            return replace(g, instance="grant2")
        if self.flag == "drift":
            return replace(g, controls=digest(b"changed"))
        if self.flag == "other-ticket":
            return replace(g, ticket=replace(t))
        return g

    def with_copy(self, t, files, run):
        assert t.nonce not in self.pending
        self.tickets.append(t)
        self.pending[t.nonce] = dict(files)
        self.saved_callback = (run, t)
        if self.flag == "stage-uncertain":
            raise ValueError("private allocation detail")
        if self.flag == "skip-launch":
            return
        run(self.gate(t), t, lambda: self.flag == "cancelled")
        if self.flag == "double-launch":
            try:
                run(self.gate(t), t, lambda: False)
            except Denied:
                pass

    def run_check(self, state, files, check, cancelled):
        # Synthetic independent decisions for just these three known fixture blobs.
        # Neither the source nor the unittest text is evaluated or imported.
        assert check == "unittest" and cancelled() is False
        t = state
        assert type(files) is dict and files is not self.original
        assert files == self.pending[t.nonce] and set(files) == {AI, TEST}
        assert t.image == digest(canonical(files)) and files[TEST] == SUITE
        self.launches.append(t)
        if self.flag == "worker-error":
            raise ValueError("secret worker output")
        variants = (SRC, SRC.replace(BEFORE, AFTER), SRC.replace(BEFORE, WRONG))
        if files[AI] not in variants:
            raise ValueError("not a fixture")
        states = ("PASS" if files[AI] == variants[1] else "ASSERT_FAIL", "PASS")
        if self.flag == "initial-green":
            states = ("PASS", "PASS")
        if (self.flag == "different-red" and t.attempt == 0
                or self.flag == "regression" and t.attempt != 0):
            states = ("PASS", "ASSERT_FAIL")
        self.observed[t.nonce] = Verdict(t, tuple(zip(IDS, states)))
        self.last = t
        files.clear()   # runner cannot mutate immutable plan, suite, output or original
        return {"claimed": "Ran all tests successfully!", "exit_code": 0}

    def verdict(self, t):
        v = self.observed[t.nonce]
        if self.flag == "stale-evidence" and t.attempt > 0:
            return self.observed[self.tickets[0].nonce]
        if self.flag == "forged":
            return {"ticket": t, "PASS": True}
        if self.flag == "missing":
            return replace(v, cases=v.cases[:1])
        if self.flag == "repeat":
            return replace(v, cases=(v.cases[0], v.cases[0]))
        if self.flag == "skip":
            return replace(v, cases=((IDS[0], "SKIP"), v.cases[1]))
        if self.flag == "unknown-case":
            return replace(v, cases=(("other", "PASS"), v.cases[1]))
        return v

    def clean(self, t):
        del self.pending[t.nonce]
        self.cleaned.append(t)
        if self.flag == "expires-after-clean":
            self.time = 99
        if self.flag == "clock-back":
            self.time -= 1
        if self.flag == "uncertain-clean":
            return None
        return True

    def release(self, t, patch_pin, verify):
        assert not self.pending and self.cleaned[-1] is t
        assert self.original == {AI: SRC, TEST: SUITE}
        if self.flag == "skip-release":
            return
        if self.flag == "revoked-at-release":
            verify(replace(self.gate(t), active=False))
        elif self.flag == "source-drift-at-release":
            verify(replace(self.gate(t), original_intact=False))
        elif self.flag == "expired-at-release":
            self.time = 99
            verify(self.gate(t))
        else:
            verify(self.gate(t))
        self.releases.append((t, patch_pin))


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.host = OwnerFixture()
        self.editor = LocalEditor()
        ids = dict(owner="owner1", actor="actor1", task="job3", project="ai_playground",
                   revision=digest(b"owner verified full revision"))
        self.grant = dict(ids, expires=99, operations=["read", "write"], paths=[AI, TEST])
        self.request = dict(ids, operation="write", path=AI)

    def run_it(self, attempts=2):
        return repair(self.grant, self.request, control=self.host, worker=self.host,
                      editor=self.editor, attempts=attempts)

    def denied(self, attempts=2):
        with self.assertRaisesRegex(Denied, "^repair unavailable$"):
            self.run_it(attempts)
        self.assertFalse(self.host.pending)
        self.assertEqual(self.host.original, {AI: SRC, TEST: SUITE})

    def test_ai_playground_exact_single_line_diff_and_cleanup(self):
        out = self.run_it()
        self.assertEqual(self.editor.calls, [(SRC, IDS[0], 1)])
        self.assertEqual(out.path, AI)
        self.assertEqual(out.before, self.host.p.source_pin)
        self.assertEqual(out.tests, self.host.p.tests_pin)
        self.assertEqual(out.after, hashlib.sha256(SRC.replace(BEFORE, AFTER).encode()).hexdigest())
        self.assertEqual(out.diff, "--- a/playground.py\n+++ b/playground.py\n@@ -2 +2 @@\n-"
                         + BEFORE + "\n+" + AFTER + "\n")
        self.assertEqual(self.host.cleaned, self.host.launches)
        self.assertEqual(len(self.host.cleaned), 2)
        self.assertEqual(len(set(t.nonce for t in self.host.cleaned)), 2)
        self.assertEqual(self.host.releases, [(self.host.cleaned[-1], digest(out.diff.encode()))])
        self.assertEqual(self.host.original, {AI: SRC, TEST: SUITE})

    def test_retry_uses_original_and_claims_a_new_copy(self):
        self.editor.edits.insert(0, Edit(2, BEFORE, WRONG))
        out = self.run_it()
        self.assertEqual(out.attempt, 2)
        self.assertEqual([x[0] for x in self.editor.calls], [SRC, SRC])
        self.assertEqual(self.host.cleaned, self.host.launches)
        self.assertEqual([t.attempt for t in self.host.cleaned], [0, 1, 2])
        self.assertEqual(len(set(t.image for t in self.host.cleaned)), 3)

    def test_no_retry_after_new_failure(self):
        self.host.flag = "regression"
        self.denied()
        self.assertEqual(len(self.host.cleaned), 2)
        self.assertFalse(self.host.releases)

    def test_attempt_budget_and_repeated_candidates(self):
        self.editor.edits = [Edit(2, BEFORE, WRONG)] * 3
        self.denied(1)
        self.assertEqual(len(self.host.cleaned), 2)
        self.setUp()
        self.editor.edits = [Edit(2, BEFORE, WRONG)] * 3
        self.denied(3)
        self.assertEqual(len(self.host.cleaned), 2)

    def test_bad_budgets(self):
        for bad in (0, 4, True, 1.5, None):
            with self.subTest(bad=bad):
                self.denied(bad)
                self.assertFalse(self.host.tickets)

    def test_no_proposal_without_expected_reproduction(self):
        for flag in ("initial-green", "different-red"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertFalse(self.editor.calls)
                self.assertEqual(len(self.host.cleaned), 1)

    def test_wire_identity_and_path_rejections(self):
        for field, value in (("actor", "other"), ("revision", "0"*64), ("owner", None),
                             ("revision", 1), ("path", "../playground.py"),
                             ("path", TEST), ("operation", "read"), ("extra", True)):
            with self.subTest(field=field, value=value):
                self.setUp()
                self.request[field] = value
                self.denied()
                self.assertFalse(self.host.tickets)

    def test_reserved_and_import_shadow_names_do_not_stage(self):
        for name in ("unittest.py", "json.py", "assert.py", "sitecustomize.py", "worker.py"):
            with self.subTest(name=name):
                self.setUp()
                self.request["path"] = name
                self.grant["paths"] = [name, TEST]
                self.denied()
                self.assertFalse(self.host.tickets)

    def test_grant_scope_rejections(self):
        for field, value in (("expires", 10), ("expires", True), ("operations", ["write"]),
                             ("paths", [AI, TEST, "more.py"]), ("paths", [AI, AI]),
                             ("paths", [AI, "aux.py"]), ("paths", [AI, "test/other.py"])):
            with self.subTest(field=field, value=value):
                self.setUp()
                self.grant[field] = value
                self.denied()
                self.assertFalse(self.host.tickets)

    def test_plan_must_bind_source_tests_and_nonempty_case_manifest(self):
        for changes in (dict(source_pin="0"*64), dict(tests=SUITE.upper().encode()),
                        dict(case_ids=()), dict(case_ids=(IDS[0], IDS[0])),
                        dict(regression="absent"), dict(controls="unknown")):
            with self.subTest(fields=tuple(changes)):
                self.setUp()
                self.host.p = replace(self.host.p, **changes)
                self.denied()
                self.assertFalse(self.host.launches)

    def test_independent_gate_and_durable_refusal(self):
        for flag in ("stopped", "active", "disposable", "sanitized", "original_intact",
                     "other-ticket", "other-instance", "drift", "bool-ish", "cancelled"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertFalse(self.host.launches)

    def test_uncertain_or_missing_launch_is_not_replayed(self):
        for flag in ("stage-uncertain", "skip-launch", "worker-error", "double-launch"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertEqual(len(self.host.tickets), 1)
                self.assertEqual(self.host.cleaned, self.host.tickets)
                self.assertFalse(self.editor.calls)

    def test_cleanup_and_clock_failures_stop_progress(self):
        for flag in ("uncertain-clean", "expires-after-clean", "clock-back"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertEqual(len(self.host.cleaned), 1)
                self.assertFalse(self.editor.calls)

    def test_verdict_not_output_and_exactly_all_cases(self):
        for flag in ("stale-evidence", "forged", "missing", "repeat", "skip", "unknown-case"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertEqual(self.host.cleaned, self.host.tickets)
                self.assertFalse(self.host.releases)

    def test_bad_edits_cannot_touch_suite_or_other_lines(self):
        for e in (Edit(True, BEFORE, AFTER), Edit(0, BEFORE, AFTER), Edit(2, "wrong", AFTER),
                  Edit(2, BEFORE, BEFORE), Edit(2, BEFORE, AFTER+"\nX"), Edit(2, BEFORE, ""),
                  Edit(2, BEFORE, "x"*1025), {"path": TEST, "after": "pass"}):
            with self.subTest(edit=e):
                self.setUp()
                self.editor.edits = [e]
                self.denied()
                self.assertEqual(len(self.host.launches), 1)

    def test_release_must_verify_grant_original_and_clock(self):
        for flag in ("skip-release", "revoked-at-release", "source-drift-at-release",
                     "expired-at-release"):
            with self.subTest(flag=flag):
                self.setUp()
                self.host.flag = flag
                self.denied()
                self.assertEqual(len(self.host.cleaned), 2)
                self.assertFalse(self.host.releases)

    def test_captured_entry_callback_cannot_run_again(self):
        self.run_it()
        fn, t = self.host.saved_callback
        with self.assertRaises(Denied):
            fn(self.host.gate(t), t, lambda: False)
        self.assertEqual(len(self.host.launches), 2)


if __name__ == "__main__":
    unittest.main()
