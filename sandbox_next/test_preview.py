"""Offline owner-adapter fixtures; no real approvals, projects or commands."""
from dataclasses import replace
import hashlib
import io
import json
import unittest

from sandbox_next.preview import Denied, OwnerDecision, confirmation_valid, digest, main, preview, render


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def scope(project, ops, paths, instance):
    rev = hashlib.sha256(encode({p: "a" * 64 for p in paths})).hexdigest()
    grant = dict(owner="example-owner", actor="example-actor", project=project, task="job",
                 revision=rev, expires=1090, operations=ops, paths=paths)
    return dict(grant=grant, current_revision=rev, instance=instance, excluded_paths=["private"])


def policy():
    return dict(primary=scope("code", ["read", "write"], ["src/main.py"], "grant-1"),
                external_context=None, commands=[], network=False, stop="owner-revoke",
                stopped=False, controls_verified=True, sanitized=True,
                workspace="local-disposable-copy",
                limits=dict(wall_seconds=30, cpu_seconds=20, memory_bytes=4096,
                            max_files=2, max_bytes=1024))


class ExampleAuthority:
    def __init__(self, state=None, decisions=None, revoked=None):
        self.state = policy() if state is None else state
        self.decisions = {} if decisions is None else decisions
        self.revoked = set() if revoked is None else revoked
        self.requests = []
        self.failure = None

    def current(self, task, now):
        if self.failure:
            raise RuntimeError(self.failure)
        return encode(self.state)

    def authorize(self, grant, request, now):
        self.requests.append(request.copy())
        groups = [self.state["primary"]]
        if self.state["external_context"] is not None:
            groups.append(self.state["external_context"])
        return any(g["grant"] == grant and g["instance"] not in self.revoked
                   for g in groups) and now < grant["expires"] and all(
            request[k] == grant[k] for k in ("owner", "actor", "task", "project", "revision")
        ) and request["path"] in grant["paths"] and request["operation"] in grant["operations"]

    def decision(self, task):
        return self.decisions.get(task)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.host = ExampleAuthority()

    def approve_fixture(self):
        data = preview(self.host, "job", 1000)
        self.host.decisions["job"] = OwnerDecision("example-owner", "job", 1000, 1002, digest(data))
        return data

    def test_complete_canonical_preview(self):
        data = preview(self.host, "job", 1000)
        doc = json.loads(data)
        self.assertEqual(data, encode(doc))
        self.assertEqual(doc["policy"], self.host.state)
        self.assertEqual(doc["alias"], "code")
        self.assertEqual(doc["ttl_seconds_at_preview"], 90)
        self.assertEqual(doc["write_paths"], ["src/main.py"])
        self.assertEqual(doc["read_paths"], ["src/main.py"])
        self.assertEqual([r["operation"] for r in self.host.requests], ["read", "write"])
        for request in self.host.requests:
            self.assertEqual(set(request), set("owner actor project task revision operation path".split()))
        self.assertIn(digest(data), render(data))

    def test_later_owner_confirmation_does_not_change_displayed_ttl(self):
        data = self.approve_fixture()
        self.assertTrue(confirmation_valid(self.host, "job", 1089))
        self.assertNotEqual(data, preview(self.host, "job", 1089))
        self.assertFalse(confirmation_valid(self.host, "job", 1090))

    def test_digest_alone_is_not_consent(self):
        data = preview(self.host, "job", 1000)
        render(data)
        self.assertFalse(confirmation_valid(self.host, "job", 1001))
        self.host.decisions["job"] = digest(data)
        self.assertFalse(confirmation_valid(self.host, "job", 1001))

    def test_owner_identity_and_decision_time_bound(self):
        self.approve_fixture()
        good = self.host.decisions["job"]
        for delta in (dict(owner="other"), dict(task="different"), dict(previewed_at=999),
                      dict(approved_at=999), dict(approved_at=1004), dict(digest="0" * 64),
                      dict(previewed_at=True), dict(approved_at=1002.0)):
            with self.subTest(delta=delta):
                self.host.decisions["job"] = replace(good, **delta)
                self.assertFalse(confirmation_valid(self.host, "job", 1003))

    def test_each_missing_value_denied(self):
        groups = [(), ("limits",), ("primary",), ("primary", "grant")]
        for group in groups:
            values = policy()
            for node in group:
                values = values[node]
            for key in values:
                with self.subTest(group=group, missing=key):
                    state = policy()
                    child = state
                    for node in group:
                        child = child[node]
                    del child[key]
                    with self.assertRaises(Denied):
                        preview(ExampleAuthority(state), "job", 1000)

    def test_revision_and_clock_drift_denied(self):
        self.approve_fixture()
        self.host.state["primary"]["current_revision"] = "b" * 64
        self.assertFalse(confirmation_valid(self.host, "job", 1003))
        self.host.state["primary"]["grant"]["revision"] = "b" * 64
        self.assertFalse(confirmation_valid(self.host, "job", 1003))
        with self.assertRaises(Denied):
            preview(self.host, "job", 1090)

    def test_same_grant_bytes_cannot_reuse_confirmation_after_reissue(self):
        self.approve_fixture()
        self.host.state["primary"]["instance"] = "grant-2"
        self.assertFalse(confirmation_valid(self.host, "job", 1003))

    def test_revocation_after_preview_survives_new_adapter_instance(self):
        self.approve_fixture()
        self.host.revoked.add("grant-1")
        other = ExampleAuthority(self.host.state, self.host.decisions, self.host.revoked)
        self.assertFalse(confirmation_valid(other, "job", 1003))
        with self.assertRaises(Denied):
            preview(other, "job", 1003)

    def test_path_exclusion_and_limits_drift(self):
        self.approve_fixture()
        for change in (lambda s: s["limits"].update(cpu_seconds=19),
                       lambda s: s["primary"].update(excluded_paths=["elsewhere"]),
                       lambda s: s["primary"]["grant"].update(paths=["src/extra.py"]),
                       lambda s: s["primary"]["grant"].update(operations=["read"]),
                       lambda s: s["primary"]["grant"].update(expires=2000)):
            self.host.state = policy()
            change(self.host.state)
            self.assertFalse(confirmation_valid(self.host, "job", 1003))

    def test_isolation_commands_network_stop_unknown_denied(self):
        cases = dict(stopped=True, stop="best-effort", sanitized=False, controls_verified=1,
                     workspace="original", commands=["run"], network=True, extra=False)
        for key, value in cases.items():
            state = policy()
            state[key] = value
            with self.subTest(key=key), self.assertRaises(Denied):
                preview(ExampleAuthority(state), "job", 1000)

    def test_limit_must_be_positive_exact_integer(self):
        for bad in (False, 0, -1, 1.0, "max", None, 2**53):
            self.host.state["limits"]["memory_bytes"] = bad
            with self.subTest(value=bad), self.assertRaises(Denied):
                preview(self.host, "job", 1000)

    def test_invalid_or_overlapping_paths_and_grants(self):
        for paths in (["../x"], ["a\\b"], ["a//b"], ["/host"], ["src/*"], ["a\nb"],
                      [], ["p", "p"], ["private/file"], ["private"]):
            self.host.state["primary"]["grant"]["paths"] = paths
            with self.subTest(paths=paths), self.assertRaises(Denied):
                preview(self.host, "job", 1000)
        self.host.state = policy()
        self.host.state["primary"]["grant"]["operations"] = ["read", "launch"]
        with self.assertRaises(Denied):
            preview(self.host, "job", 1000)

    def test_separate_secondary_read_grant_and_earliest_expiry(self):
        ext = scope("docs", ["read"], ["docs/info.txt"], "grant-ext")
        self.host.state["external_context"] = ext
        ext["grant"]["expires"] = 1010
        data = self.approve_fixture()
        self.assertEqual(json.loads(data)["ttl_seconds_at_preview"], 10)
        self.assertIn("docs/info.txt", render(data))
        self.assertTrue(confirmation_valid(self.host, "job", 1009))
        self.assertFalse(confirmation_valid(self.host, "job", 1010))
        self.host.revoked.add("grant-ext")
        self.assertFalse(confirmation_valid(self.host, "job", 1009))

    def test_secondary_cannot_expand_or_impersonate(self):
        for changes in (dict(project="code"), dict(owner="other"), dict(actor="other"),
                        dict(task="other"), dict(operations=["read", "write"])):
            ext = scope("docs", ["read"], ["info"], "grant-ext")
            ext["grant"].update(changes)
            self.host.state["external_context"] = ext
            with self.subTest(changes=changes), self.assertRaises(Denied):
                preview(self.host, "job", 1000)

    def test_partial_or_uncertain_authorization_is_denied(self):
        for verdict in (False, None, 1, "yes"):
            self.host.authorize = lambda g, r, n: True if r["operation"] == "read" else verdict
            with self.subTest(verdict=verdict), self.assertRaises(Denied):
                preview(self.host, "job", 1000)

    def test_duplicate_keys_oversize_and_wrong_type_rejected(self):
        data = self.approve_fixture()
        for raw in (data.replace(b'"alias":', b'"alias":"other","alias":', 1),
                    b"[" * 60000, b'{"a":NaN}', b"z" * 524289, b"\xff"):
            with self.assertRaises(Denied):
                render(raw)
        forged = json.loads(data)
        forged["write_paths"] = []
        with self.assertRaises(Denied):
            render(encode(forged))
        forged = json.loads(data)
        forged["ttl_seconds_at_preview"] = 90.0
        with self.assertRaises(Denied):
            render(encode(forged))

    def test_inspect_is_display_only_and_cannot_supply_trusted_adapter(self):
        data = self.approve_fixture()
        out = io.StringIO()
        err = io.StringIO()
        self.assertEqual(main(["inspect"], stdin=io.BytesIO(data), stdout=out, stderr=err), 0)
        self.assertIn("UNVERIFIED OFFLINE", out.getvalue())
        for args in (["show", "job"], ["check", "job"], ["approve", digest(data)]):
            self.assertEqual(main(args, stdin=io.BytesIO(data), stdout=out, stderr=err), 2)

    def test_host_cli_and_redacted_errors(self):
        out = io.StringIO()
        err = io.StringIO()
        kw = dict(authority=self.host, stdout=out, stderr=err, clock=lambda: 1003)
        self.assertEqual(main(["show", "job"], **kw), 0)
        self.assertIn("CURRENT OWNER-SIDE", out.getvalue())
        self.assertEqual(main(["check", "job"], **kw), 2)
        self.approve_fixture()
        self.assertEqual(main(["check", "job"], **kw), 0)
        self.host.failure = "private fixture diagnostic"
        self.assertEqual(main(["show", "job"], **kw), 2)
        self.assertNotIn(self.host.failure, out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
