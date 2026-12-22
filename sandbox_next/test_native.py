"""Offline contract tests. No process, workspace files, network or real native client."""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
import unittest

from sandbox_next.native import (Denied, Edit, Evidence, Hold, Intent, Lease, NativeCandidate,
                    Peer, Read, Write)


def sha(s):
    return sha256(s.encode("utf-8")).hexdigest()


def pin(d):
    return sha(json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False))


class WorkspaceDouble:
    """Matches the narrow 074 method shape, not a JSON-RPC server."""
    def __init__(self):
        self.task = "job7"
        self.recipient = "return-owner"
        self.binding = sha("native-approved-bytes")
        self.sealed = False
        self.tools = ["read_file", "write_file", "edit_file", "git_diff"]
        self.editable = frozenset({"alpha.py"})
        self.files = {"alpha.py": "# π\nx = 1\n"}
        self.calls = []
        self.failure = ""

    def call(self, name, args, cancelled, /):
        self.calls.append((name, dict(args)))
        if self.failure == "exception":
            raise ValueError("private diagnostic")
        if cancelled():
            raise ValueError("cancelled")
        p = args["path"]
        if name == "read_file":
            result = dict(path=p, content=self.files[p], sha256=sha(self.files[p]))
        else:
            assert self.files[p] and sha(self.files[p]) == args["sha256"]
            value = (args["content"] if name == "write_file" else
                     self.files[p].replace(args["before"], args["after"], 1))
            if self.failure != "not-applied":
                self.files[p] = value
            result = dict(sha256=sha(value), affected_files=[
                dict(path=p, operation="update", match_quality="exact")])
        if self.failure == "wrong-path":
            if name == "read_file":
                result["path"] = "elsewhere.py"
            else:
                result["affected_files"][0]["path"] = "elsewhere.py"
        if self.failure == "different-content":
            result["content"] = "different"
        if self.failure == "extra":
            result["authority"] = "verified"
        return result


class FixtureAuthority:
    """Independent owner pins supplied by the fixture; never authenticate an echo."""
    def __init__(self, durable, workspace):
        self.durable = durable
        self.workspace = workspace
        self.proof = None
        self.close_failure = False
        self.at_boundary = {}

    def current(self, lease, /):
        if self.durable['revoked'] or lease.workspace is not self.workspace:
            raise ValueError('inactive')
        return replace(self.proof, **self.at_boundary)

    @contextmanager
    def at_ingress(self, expected, /):
        if self.durable["revoked"] or self.proof is None or self.proof.intent != expected:
            raise ValueError("private diagnostic")
        yield Lease(self.proof, self.workspace)
        if self.close_failure:
            raise OSError("private diagnostic")


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.w = WorkspaceDouble()
        self.state = {"revoked": False}
        self.a = FixtureAuthority(self.state, self.w)
        self.peer = Peer("owner", "actor", "private-client", "channel-1")
        self.router = NativeCandidate(self.peer, self.a)
        self.identity = dict(owner="owner", actor="actor", project="project", task="job7",
                             revision=sha("project revision"))
        self.g = dict(self.identity, operations=["read", "write"], paths=["alpha.py"],
                      expires=100)
        self.r = dict(self.identity, operation="read", path="alpha.py")
        self.old = self.w.files["alpha.py"]
        self.approve("read_file", {"path": "alpha.py"}, self.old)

    def approve(self, tool, args, after, *, role="primary"):
        i = Intent(**self.identity, operation=self.r["operation"], path=self.r["path"],
                   peer=self.peer, grant_sha256=pin(self.g), expires=100, tool=tool,
                   call_sha256=pin(dict(name=tool, arguments=args)))
        self.a.proof = Evidence(i, role, "return-owner", sha("native-approved-bytes"),
                                sha(self.old), sha(after), sha("copy"), sha("controls"),
                                "2025-11-25", "ready", frozenset({tool}), 99)

    def dispatch(self, cmd=None):
        return self.router.dispatch(self.g, self.r, Read() if cmd is None else cmd)

    def denied(self, fn):
        before = len(self.w.calls)
        with self.assertRaisesRegex(Denied, "^native call refused$"):
            fn()
        self.assertEqual(len(self.w.calls), before)

    def write_fixture(self):
        self.r["operation"] = "write"
        new = "# λ\nx = 2\n"
        args = dict(path="alpha.py", content=new, operation_id="change-1", sha256=sha(self.old))
        self.approve("write_file", args, new)
        return Write(sha(self.old), new, "change-1"), args

    def test_scoped_read_native_contract(self):
        result = self.dispatch()
        self.assertEqual((result.tool, result.path, result.content, result.sha256),
                         ("read_file", "alpha.py", self.old, sha(self.old)))
        self.assertEqual(self.w.calls, [("read_file", {"path": "alpha.py"})])

    def test_write_exact_envelope_and_local_observation(self):
        cmd, args = self.write_fixture()
        result = self.dispatch(cmd)
        self.assertEqual(self.w.calls, [("write_file", args)])
        self.assertEqual(self.w.files["alpha.py"], cmd.content)
        self.assertEqual((result.sha256, result.content), (sha(cmd.content), None))

    def test_edit_exact_envelope(self):
        self.r["operation"] = "write"
        args = dict(path="alpha.py", sha256=sha(self.old), before="x = 1", after="x = 3",
                    operation_id="op.3")
        new = self.old.replace("1", "3")
        self.approve("edit_file", args, new)
        result = self.dispatch(Edit(args["sha256"], args["before"], args["after"], "op.3"))
        self.assertEqual((result.sha256, self.w.calls), (sha(new), [("edit_file", args)]))

    def test_readonly_secondary_needs_separate_registered_grant(self):
        self.g["project"] = self.r["project"] = self.identity["project"] = "secondary"
        self.g["operations"] = ["read"]
        self.denied(self.dispatch)  # primary approval cannot be reused
        self.approve("read_file", {"path": "alpha.py"}, self.old, role="secondary")
        self.assertEqual(self.dispatch().content, self.old)

    def test_secondary_cannot_have_write_capability(self):
        self.a.proof = replace(self.a.proof, role="secondary")
        self.denied(self.dispatch)
        cmd, _ = self.write_fixture()
        self.a.proof = replace(self.a.proof, role="secondary")
        self.denied(lambda: self.dispatch(cmd))

    def test_channel_actor_owner_binding(self):
        for field in ("client", "channel", "actor", "owner"):
            with self.subTest(field=field):
                self.router = NativeCandidate(replace(self.peer, **{field: "other"}), self.a)
                self.denied(self.dispatch)

    def test_wrong_owner_actor_project_task_revision(self):
        for field in self.identity:
            with self.subTest(field=field):
                request = dict(self.r, **{field: sha("new") if field == "revision" else "new"})
                self.denied(lambda: self.router.dispatch(self.g, request, Read()))

    def test_scope_and_noncanonical_or_extra_grant(self):
        for attrs in (dict(paths=["other.py"]), dict(paths=["alpha.py", "alpha.py"]),
                      dict(paths=["z.py", "alpha.py"]), dict(operations=["write"]),
                      dict(operations=["read", "run_check"]), dict(paths=["../alpha.py"]),
                      dict(expires=True), dict(extra=True), dict(revision="A"*64)):
            with self.subTest(attrs=attrs):
                self.denied(lambda: self.router.dispatch(dict(self.g, **attrs), self.r, Read()))

    def test_wide_tools_and_untrusted_fields_never_forwarded(self):
        for op in ("git_diff", "search_files", "run_check", "apply_patch", "return_result",
                   "get_media", "open", "list_files"):
            self.denied(lambda: self.router.dispatch(self.g, dict(self.r, operation=op), Read()))
        for req in (dict(self.r, phase="ready"), dict(self.r, client=self.peer.client),
                    dict(self.r, path="/alpha.py"), dict(self.r, path="alpha.py/../alpha.py")):
            self.denied(lambda: self.router.dispatch(self.g, req, Read()))
        for cmd in ({"name": "read_file"}, object(), Write(sha(self.old), "", "op")):
            self.denied(lambda: self.dispatch(cmd))

    def test_denies_missing_authority_or_readiness(self):
        saved = self.a.proof
        self.a.proof = None
        self.denied(self.dispatch)
        self.a.proof = saved
        for changes in (dict(phase="init"), dict(protocol="unknown"), dict(capabilities=frozenset()),
                        dict(copy_sha256=""), dict(controls_sha256=""), dict(utc=100),
                        dict(utc=True), dict(role="unknown"), dict(recipient="other"),
                        dict(native_grant_sha256=sha("else")), dict(source_sha256=sha("else")),
                        dict(after_sha256=sha("else"))):
            with self.subTest(changes=changes):
                self.a.proof = replace(saved, **changes)
                self.denied(self.dispatch)

    def test_boundary_recheck_for_expiry_rollback_controls_and_binding(self):
        for fields in (dict(utc=100), dict(utc=98), dict(utc=True), dict(phase='init'),
                       dict(controls_sha256=sha('changed')), dict(native_grant_sha256=sha('new'))):
            with self.subTest(fields=fields):
                self.a.at_boundary = fields
                self.denied(self.dispatch)

    def test_native_task_catalog_seal_and_binding(self):
        for field, value in (("binding", sha("other grant")), ("task", "job8"), ("sealed", True),
                             ("tools", ["git_diff"]), ("recipient", "stranger")):
            original = getattr(self.w, field)
            setattr(self.w, field, value)
            self.denied(self.dispatch)
            setattr(self.w, field, original)

    def test_revocation_survives_router_and_authority_reconstruction(self):
        self.assertEqual(self.dispatch().content, self.old)
        self.state["revoked"] = True
        fresh = FixtureAuthority(self.state, self.w)
        fresh.proof = self.a.proof
        self.router = NativeCandidate(self.peer, fresh)
        self.denied(self.dispatch)

    def test_edit_rejects_non_unique_overlap(self):
        self.old = self.w.files["alpha.py"] = "aaa"
        self.r["operation"] = "write"
        args = dict(path="alpha.py", sha256=sha("aaa"), before="aa", after="b", operation_id="op")
        self.approve("edit_file", args, "ba")
        self.denied(lambda: self.dispatch(Edit(sha("aaa"), "aa", "b", "op")))

    def test_write_binds_exact_bytes_id_and_compare_and_swap(self):
        cmd, args = self.write_fixture()
        for bad in (replace(cmd, content="other"), replace(cmd, operation_id="change-2"),
                    replace(cmd, source_sha256=sha("other")), replace(cmd, content="a"*32769)):
            self.denied(lambda: self.dispatch(bad))
        self.w.files["alpha.py"] = "drift"
        self.denied(lambda: self.dispatch(cmd))
        self.w.files["alpha.py"] = self.old
        self.w.editable = frozenset()
        self.denied(lambda: self.dispatch(cmd))

    def test_unapproved_or_misbound_write_digest(self):
        cmd, args = self.write_fixture()
        self.a.proof = replace(self.a.proof, after_sha256=sha("other"))
        self.denied(lambda: self.dispatch(cmd))

    def test_native_response_is_data_not_authority(self):
        for failure in ("wrong-path", "extra", "different-content", "exception"):
            with self.subTest(failure=failure):
                before = len(self.w.calls)
                self.w.failure = failure
                with self.assertRaisesRegex(Hold, "^native outcome requires reconciliation$"):
                    self.dispatch()
                self.assertEqual(len(self.w.calls), before + 1)

    def test_claimed_write_without_application_requires_hold(self):
        self.w.failure = "not-applied"
        cmd, _ = self.write_fixture()
        with self.assertRaises(Hold):
            self.dispatch(cmd)
        self.assertEqual((len(self.w.calls), self.w.files["alpha.py"]), (1, self.old))

    def test_uncertain_fence_exit_never_retries(self):
        self.a.close_failure = True
        cmd, _ = self.write_fixture()
        with self.assertRaises(Hold):
            self.dispatch(cmd)
        self.assertEqual((self.w.files["alpha.py"], len(self.w.calls)), (cmd.content, 1))


if __name__ == "__main__":
    unittest.main()
