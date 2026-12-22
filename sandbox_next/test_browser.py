"""Offline-only synthetic fixture: no Playwright, process, clock, file or UI calls."""
import asyncio
from dataclasses import replace
from hashlib import sha256
import unittest

from sandbox_next.browser import (AttachedBrowser, Case, Delta, Event, Pin, Refused, Scope,
                     Selector, canonical_digest, plan)


class FakeAuthority:
    def __init__(self):
        self.now = 100
        self.grants = {}
        self.spent = set()

    def utc_seconds(self):
        return self.now

    def active(self, owner, task, approval):
        return self.grants.get(approval)

    def claim_once(self, owner, task, turn, approval):
        k = owner, task, turn
        if k in self.spent or approval not in self.grants:
            return False
        self.spent.add(k)
        return True


class FakeLease:
    def __init__(self):
        self.value = "fixture-endpoint"

    def endpoint(self):
        return self.value


class FakePeer:
    def __init__(self, context):
        self.contexts = [context]
        self.connected = True

    def is_connected(self):
        return self.connected


class FakePage:
    def __init__(self):
        self.url = "fixture:page"
        self.closed = False

    def is_closed(self):
        return self.closed


class FakeDriver:
    def __init__(self):
        self.page = self.bound_page = FakePage()
        self.url = self.page.url
        self.context = object()
        self.peer = FakePeer(self.context)
        self.lease = FakeLease()
        self.attach_path = "fixture-private-profile"
        self.unique = True

    def matches(self):
        return self.unique


class Fixture:
    def __init__(self, pin, ns, baseline):
        self.current, self.ns, self.baseline = pin, ns, baseline
        self.calls = self.effects = 0
        self.modify = lambda e: e
        self.pre = self.post = lambda: None
        self.pause = None

    def pin(self):
        return self.current

    async def once(self, case, turn, boundary, observed):
        self.calls += 1
        a, b, c, d = self.ns
        emit = lambda k, t, v, base="": observed(self.modify(
            Event(k, turn, self.current, t, v, base)))
        emit("start", a, "", self.baseline)
        if self.pause:
            entered, resume = self.pause
            entered.set()
            await resume.wait()
        self.pre()
        boundary()
        self.effects += 1
        emit("input", b, case.prompt)
        emit("first", c, case.answer[:1])
        emit("terminal", d, case.answer)
        self.post()


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.a = FakeAuthority()
        self.scope = Scope("o", "a", "project", "task", "r1", "isolated/fixture")
        self.raw = FakeDriver()
        self.pin = Pin("profile1", "page1", "document1",
                       sha256(self.raw.url.encode()).hexdigest())
        self.case = Case("paired1", "a" * 64, "example fixture?", "résultat")
        self.b = Fixture(self.pin, (100, 120, 210, 230), self.case.baseline_sha256)
        self.d = Fixture(self.pin, (600, 650, 780, 820), self.case.baseline_sha256)
        async def run(raw, case, turn, boundary, observed):
            self.assertIs(raw, self.raw)
            await self.b.once(case, turn, boundary, observed)
        self.run_browser = run
        self.browser = self.wrap()
        self.s = Selector(authority=self.a, browser=self.browser, desktop=self.d)

    def wrap(self, cls=FakeDriver):
        return AttachedBrowser(self.raw, exact_driver_type=cls,
                               expected_path="fixture-private-profile", pin=self.pin,
                               witness=lambda d: self.b.pin(), single_turn=self.run_browser)

    def args(self, mode, turn=None, **changes):
        return dict(mode=mode, scope=self.scope, pin=self.pin, case=self.case,
                    turn=turn or mode) | changes

    def allow(self, args):
        pair, key = plan(**args)
        self.a.grants[key] = dict(owner="o", actor="a", project="project", task="task",
                                  revision="r1", expires=200, operations=["measure." + args["mode"]],
                                  paths=["isolated/fixture"])
        return key

    async def test_paired_observations(self):
        for mode in ("browser", "desktop"):
            args = self.args(mode)
            self.allow(args)
            result = await self.s.measure(**args)
            self.assertNotIn(self.case.prompt, repr(result))
        self.assertEqual(self.s.compare(browser_turn="browser", desktop_turn="desktop"),
                         Delta(-30, -40, -60, -90))
        self.assertEqual((self.b.effects, self.d.effects), (1, 1))

    async def test_explicit_mode_and_selected_source_only(self):
        for mode in ("auto", None, "Browser", "", False):
            with self.subTest(mode=mode), self.assertRaises(Refused):
                await self.s.measure(**self.args(mode))
        args = self.args("browser")
        self.allow(args)
        with self.assertRaises(Refused):
            await Selector(authority=self.a, desktop=self.d).measure(**args)
        self.assertEqual(self.d.calls, 0)
        self.assertFalse(self.a.spent)

    async def test_missing_scope_or_grant(self):
        args = self.args("browser")
        with self.assertRaises(Refused):
            await self.s.measure(**args)
        key = self.allow(args)
        original = self.a.grants[key]
        for field, value in (("actor", "other"), ("revision", "r2"), ("expires", True),
                             ("expires", 100), ("paths", ["isolated"]),
                             ("paths", ["isolated/fixture", "isolated/fixture"]),
                             ("operations", ["measure.desktop"])):
            self.a.grants[key] = original | {field: value}
            with self.subTest(field=field, value=value), self.assertRaises(Refused):
                await self.s.measure(**args)
        self.assertFalse(self.a.spent)
        self.assertEqual(self.b.calls, 0)

    async def test_pin_mismatch_at_selection(self):
        args = self.args("browser")
        self.allow(args)
        original = (self.raw.page, self.raw.lease, self.raw.peer)
        for attribute, bad in (("page", FakePage()), ("lease", FakeLease()),
                               ("peer", FakePeer(self.raw.context)), ("bound_page", None),
                               ("attach_path", None), ("unique", False), ("url", "fixture:other")):
            old = getattr(self.raw, attribute)
            setattr(self.raw, attribute, bad)
            with self.subTest(attribute=attribute), self.assertRaises(Refused):
                await self.s.measure(**args)
            setattr(self.raw, attribute, old)
        self.assertEqual((self.raw.page, self.raw.lease, self.raw.peer), original)
        self.assertEqual(self.b.calls + self.d.calls, 0)

    async def test_no_attach_simulation_on_other_driver(self):
        with self.assertRaises(Refused):
            self.wrap(object)
        self.raw.attach_path = None
        with self.assertRaises(Refused):
            self.wrap()

    async def test_revocation_at_boundary_and_restart(self):
        args = self.args("browser")
        key = self.allow(args)
        self.b.pre = lambda: self.a.grants.pop(key)
        with self.assertRaises(Refused):
            await self.s.measure(**args)
        fresh = Selector(authority=self.a, browser=self.browser, desktop=self.d)
        with self.assertRaises(Refused):
            await fresh.measure(**args)
        # Re-approving does not free the spent turn ID.
        self.allow(args)
        with self.assertRaises(Refused):
            await fresh.measure(**args)
        self.assertEqual((self.b.calls, self.b.effects, self.d.calls), (1, 0, 0))

    async def test_changed_document_at_boundary(self):
        args = self.args("browser")
        self.allow(args)
        self.b.pre = lambda: setattr(self.b, "current", replace(self.pin, document="other"))
        with self.assertRaises(Refused):
            await self.s.measure(**args)
        self.assertEqual((self.b.effects, self.d.calls), (0, 0))

    async def test_changed_after_terminal_is_not_verified(self):
        args = self.args("browser")
        self.allow(args)
        self.b.post = lambda: setattr(self.raw.peer, "connected", False)
        with self.assertRaises(Refused):
            await self.s.measure(**args)
        self.assertEqual(self.b.effects, 1)
        with self.assertRaises(Refused):
            self.s.compare(browser_turn="browser", desktop_turn="desktop")

    async def test_exact_input_prefix_final_tag_state_and_timing(self):
        cases = (("input", dict(value="not fixture")), ("first", dict(value="")),
                 ("first", dict(value="wrong")), ("terminal", dict(value="truncated")),
                 ("input", dict(turn="another")), ("input", dict(pin=replace(self.pin, page="other"))),
                 ("start", dict(baseline_sha256="b"*64)), ("input", dict(ns=90)),
                 ("first", dict(ns=True)), ("terminal", dict(kind="first")))
        for i, (phase, fields) in enumerate(cases):
            args = self.args("desktop", f"trial{i}")
            self.allow(args)
            self.d.modify = lambda e: replace(e, **fields) if e.kind == phase else e
            with self.subTest(i=i), self.assertRaises(Refused):
                await self.s.measure(**args)
        self.assertEqual(self.b.calls, 0)

    async def test_mismatched_comparison_and_wrong_arms(self):
        b = self.args("browser")
        d = self.args("desktop", case=replace(self.case, workload="other"))
        for args in (b, d):
            self.allow(args)
            await self.s.measure(**args)
        for x, y in (("browser", "desktop"), ("desktop", "browser"), ("absent", "desktop")):
            with self.subTest(x=x, y=y), self.assertRaises(Refused):
                self.s.compare(browser_turn=x, desktop_turn=y)

    async def test_missing_terminal_and_swallowed_failure(self):
        async def broken(case, turn, boundary, observed):
            observed(Event("start", turn, self.pin, 3, "", self.case.baseline_sha256))
            boundary()
            if turn == "poison":
                try:
                    boundary()
                except Refused:
                    pass
                for kind, value in (("input", case.prompt), ("first", "r"), ("terminal", case.answer)):
                    try:
                        observed(Event(kind, turn, self.pin, 5, value))
                    except Refused:
                        pass
        self.d.once = broken
        for turn in ("incomplete", "poison"):
            args = self.args("desktop", turn)
            self.allow(args)
            with self.assertRaises(Refused):
                await self.s.measure(**args)

    async def test_ambiguous_failure_redacted_no_retries(self):
        args = self.args("desktop", "uncertain")
        self.allow(args)
        def lost():
            raise Refused("potentially sensitive driver message")
        self.d.post = lost
        with self.assertRaisesRegex(Refused, "^measurement-unverified$"):
            await self.s.measure(**args)
        again = self.args("browser", "uncertain")
        self.allow(again)
        with self.assertRaises(Refused):
            await self.s.measure(**again)
        self.assertEqual((self.d.effects, self.b.calls), (1, 0))

    async def test_concurrent_attempt_rejected(self):
        args = self.args("desktop")
        b = self.args("browser")
        self.allow(args)
        self.allow(b)
        entered, resume = asyncio.Event(), asyncio.Event()
        self.d.pause = entered, resume
        first = asyncio.create_task(self.s.measure(**args))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            with self.assertRaises(Refused):
                await self.s.measure(**b)
        finally:
            resume.set()
            await first
        self.assertEqual(self.b.calls, 0)

    def test_exact_digest_and_invalid_path(self):
        self.assertEqual(canonical_digest({"z": 1, "a": "é"}),
                         sha256('{"a":"é","z":1}'.encode()).hexdigest())
        for path in ("../fixture", ".hidden", "/abs", "a//b", "a/../b", "a\\b"):
            with self.subTest(path=path), self.assertRaises(Refused):
                plan(**self.args("browser", scope=replace(self.scope, path=path)))


if __name__ == "__main__":
    unittest.main()
