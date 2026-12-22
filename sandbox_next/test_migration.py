"""Offline owner-adapter fixtures; never open files, sockets or a real profile."""
import hashlib
import unittest
from dataclasses import replace

from sandbox_next.migration import Held, MigrationPlanner, Observation, OwnerDecision


def pin(data):
    return hashlib.sha256(data).hexdigest()


class MockOwner:
    """Trusted side of the test; no install, grant or writer method."""
    def __init__(self):
        self.now = 100
        self.granted = True
        self.seen = 0
        self.approval = None
        self.after_decision = None
        self.expected_auth = None
        self.raw = (' {\r\n "notes":"älä muuta", "other":{"primary_transport":"coding-tools"},'
                    ' "primary_transport" : "coding-tools", "misc":1.00 }\r\n').encode()
        self.target = self.raw.replace(b' : "coding-tools"', b' : "native-mcp"')
        self.image = Observation(
            scope="", observed_at=0, epoch="a"*64, archive_id="backup01",
            archive_sha256=pin(self.raw), archived=self.raw, installed=self.raw,
            backup_verified=True, isolated_local_copy_verified=True, policy_verified=True,
            active_jobs=0, native_verified=True, coding_tools_verified=True,
            rollback_lineage_verified=False)
        self.overrides = {}

    def utc_now(self):
        return self.now

    def authorize_primary(self, g, r, now):
        return self.granted if (g, r, now) == self.expected_auth else False

    def observe(self, scope, now):
        self.seen += 1
        return replace(replace(self.image, scope=scope, observed_at=now), **self.overrides)

    def decision(self, scope, proposal):
        if self.after_decision is not None:
            self.after_decision()
        return self.approval


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.host = MockOwner()
        self.plan = MigrationPlanner(self.host, enable_planning=True)
        self.req = dict(owner="owner1", actor="planner", task="case1", project="demo",
                        revision="1"*64, operation="read", path="fixture/route.json")
        self.grant = {k: self.req[k] for k in ("owner", "actor", "task", "project", "revision")}
        self.grant.update(expires=200, operations=["read"], paths=["fixture/route.json"])
        self.host.expected_auth = (dict(self.grant), dict(self.req), self.host.now)

    def view(self, direction="forward"):
        return self.plan.preview(self.grant, self.req, direction)

    def review(self, preview):
        return self.plan.reviewed_plan(self.grant, self.req, preview)

    def simulate_owner_review(self, p):
        self.host.approval = OwnerDecision("owner1", "case1", p.proposal, 100, 150, True)

    def test_feature_disabled_by_default(self):
        for planner in (MigrationPlanner(self.host), MigrationPlanner(self.host, enable_planning=1)):
            with self.assertRaises(Held):
                planner.preview(self.grant, self.req, "forward")
        self.assertEqual(self.host.seen, 0)

    def test_preview_preserves_exact_source_and_unrelated_settings(self):
        original = self.host.image
        p = self.view()
        self.assertEqual((p.before, p.after, p.archive_sha256),
                         (pin(self.host.raw), pin(self.host.target), pin(self.host.raw)))
        self.assertEqual(p, self.view())
        self.assertNotIn("älä muuta", repr(p))
        self.assertNotIn("älä muuta", repr(original))
        self.assertIsNone(self.host.approval)
        self.assertIs(original, self.host.image)

    def test_explicit_owner_review_is_only_advisory(self):
        p = self.view()
        with self.assertRaisesRegex(Held, "confirmation"):
            self.review(p)
        self.simulate_owner_review(p)
        result = self.review(p)
        self.assertEqual(result.status, "OWNER_REVIEWED_PLAN_ONLY")
        self.assertEqual(result.preview, p)
        self.assertEqual(self.host.image.installed, self.host.raw)
        self.assertFalse(hasattr(self.plan, "apply"))

    def test_failed_native_check_holds_even_after_owner_review(self):
        p = self.view()
        self.simulate_owner_review(p)
        for value in (False, None, 1, "ready"):
            self.host.overrides = {"native_verified": value}
            with self.subTest(value=value), self.assertRaisesRegex(Held, "readiness"):
                self.review(p)

    def test_active_job_and_unknown_occupancy_hold_both_directions(self):
        for direction in ("forward", "rollback"):
            for count in (1, -1, None, False, 0.0, "0"):
                self.host.overrides = dict(active_jobs=count, rollback_lineage_verified=True,
                    installed=self.host.raw if direction == "forward" else self.host.target)
                with self.subTest(direction=direction, count=count), self.assertRaisesRegex(Held, "occupancy"):
                    self.view(direction)

    def test_rollback_restores_exact_archive_not_a_reconstructed_config(self):
        forward = self.view()
        self.simulate_owner_review(forward)
        self.host.overrides.update(installed=self.host.target, rollback_lineage_verified=True,
                                   native_verified=False)
        p = self.view("rollback")
        self.assertEqual(p.before, forward.after)
        self.assertEqual(p.after, forward.before)
        self.assertNotEqual(forward.proposal, p.proposal)
        with self.assertRaises(Held):
            self.review(p)  # forward confirmation cannot cover rollback
        self.simulate_owner_review(p)
        self.assertEqual(self.review(p).preview.after, pin(self.host.raw))
        self.assertEqual(self.host.overrides["installed"], self.host.target)

    def test_unrelated_native_or_failed_rollback_target_holds(self):
        for overrides in (dict(rollback_lineage_verified=False), dict(coding_tools_verified=None),
                          dict(installed=self.host.target+b" ")):
            self.host.overrides = dict(installed=self.host.target, rollback_lineage_verified=True)
            self.host.overrides.update(overrides)
            with self.subTest(overrides=tuple(overrides)), self.assertRaises(Held):
                self.view("rollback")

    def test_archive_or_current_config_mismatch(self):
        for overrides in (dict(archived=self.host.raw+b" "), dict(archive_sha256="X"*64),
                          dict(archive_id=""), dict(installed=self.host.raw+b" "),
                          dict(archived=bytearray(self.host.raw)), dict(installed=self.host.target)):
            self.host.overrides = overrides
            with self.subTest(changed=tuple(overrides)), self.assertRaises(Held):
                self.view()

    def test_missing_controls_or_stale_observation(self):
        for overrides in (dict(policy_verified=1), dict(isolated_local_copy_verified=False),
                          dict(backup_verified=None), dict(scope="1"*64), dict(observed_at=99),
                          dict(epoch="not-an-epoch")):
            self.host.overrides = overrides
            with self.subTest(changed=tuple(overrides)), self.assertRaises(Held):
                self.view()

    def test_explicit_owner_bound_to_exact_task_digest_and_time(self):
        p = self.view()
        self.simulate_owner_review(p)
        real = self.host.approval
        for changes in (dict(owner="planner"), dict(task="another"), dict(approved=1),
                        dict(approved=False), dict(proposal="b"*64), dict(approved_at=101),
                        dict(expires=100), dict(expires=201), dict(approved_at=False)):
            self.host.approval = replace(real, **changes)
            with self.subTest(changes=changes), self.assertRaises(Held):
                self.review(p)

    def test_changed_epoch_backup_and_tampered_preview(self):
        p = self.view()
        self.simulate_owner_review(p)
        for changes in (dict(epoch="e"*64), dict(archive_id="backup02")):
            self.host.overrides = changes
            with self.subTest(changes=changes), self.assertRaises(Held):
                self.review(p)
        self.host.overrides.clear()
        with self.assertRaises(Held):
            self.review(replace(p, before="7"*64))

    def test_revocation_remains_effective_in_fresh_planner(self):
        p = self.view()
        self.simulate_owner_review(p)
        self.host.granted = False
        for planner in (self.plan, MigrationPlanner(self.host, enable_planning=True)):
            with self.assertRaisesRegex(Held, "grant refused"):
                planner.reviewed_plan(self.grant, self.req, p)

    def test_job_arrives_during_decision(self):
        p = self.view()
        self.simulate_owner_review(p)
        self.host.after_decision = lambda: self.host.overrides.update(active_jobs=1)
        with self.assertRaisesRegex(Held, "occupancy"):
            self.review(p)

    def test_malformed_scope_or_write_operation(self):
        for changes in (dict(actor="other"), dict(task=""), dict(operation="write"),
                        dict(path="../fixture/route.json"), dict(revision="A"*64),
                        dict(path="route.json"), dict(extra=True)):
            r = dict(self.req, **changes)
            with self.subTest(changes=changes), self.assertRaises(Held):
                self.plan.preview(self.grant, r, "forward")
        for changes in (dict(expires=True), dict(operations=["write"]), dict(paths=[]),
                        dict(paths=["fixture/route.json"]*2), dict(operations=["read"]*2),
                        dict(expires=100)):
            with self.subTest(changes=changes), self.assertRaises(Held):
                self.plan.preview(dict(self.grant, **changes), self.req, "forward")
        self.assertEqual(self.host.seen, 0)

    def test_no_assumption_for_unknown_profile_or_selector(self):
        profiles = (b"", b"\xff", b"[]", b'{"transport":"coding-tools"}',
                    b'{"primary_transport":"native-mcp"}',
                    b'{"other":{"primary_transport":"coding-tools"}}',
                    b'{"primary_transport":"coding-tools","primary_transport":"coding-tools"}',
                    b'{"v":{"x":1,"x":2},"primary_transport":"coding-tools"}',
                    b'{"primary_transport":"coding-tools","v":NaN}',
                    b'{"primary_transport":"coding-tools","v":1e9999}',
                    br'{"primary_transport":"coding\u002dtools"}',
                    br'{"primary\u005ftransport":"coding-tools"}')
        for raw in profiles:
            self.host.overrides = dict(archived=raw, installed=raw, archive_sha256=pin(raw))
            with self.subTest(raw=raw), self.assertRaises(Held):
                self.view()

    def test_missing_or_unavailable_adapter_diagnostic_is_redacted(self):
        def bad(*_):
            raise Held("private-adapter-value")
        self.host.observe = bad
        with self.assertRaises(Held) as err:
            self.view()
        self.assertNotIn("private-adapter-value", str(err.exception))
        p = MigrationPlanner(None, enable_planning=True)
        with self.assertRaises(Held):
            p.preview(self.grant, self.req, "forward")


if __name__ == "__main__":
    unittest.main()
