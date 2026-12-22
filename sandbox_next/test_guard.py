"""Offline contract tests. The stub records admission; it executes no commands."""
import copy
from dataclasses import replace
import hashlib
import unittest

from sandbox_next.guard import Command, Denied, Operation, VerifiedAdmission, WorkerResult, dispatch


PIN = hashlib.sha256(b"pass\n").hexdigest()


def request():
    return dict(owner="owner1", actor="worker1", project="project1", task="task1",
                revision=2, operation="syntax_check", path="src/example.py")


def base_grant(req):
    return {**{k: req[k] for k in ("owner", "actor", "project", "task", "revision")},
            "expires": 101, "operations": ["syntax_check", "source_digest"],
            "paths": ["src/example.py"]}


class Port:
    def __init__(self):
        self.grant = base_grant(request())
        self.first = lambda ev: ev
        self.second = lambda ev: ev
        self.respond = lambda f, rc, out: WorkerResult(f, rc, out)
        self.inspections = 0
        self.submissions = 0
        self.commands = []
        self.saved_callback = None

    def observe(self, req):
        return VerifiedAdmission(req, copy.deepcopy(self.grant), 99, 17, "local-worker-1",
                                 "1" * 64, PIN, "2" * 64)

    def inspect(self, req):
        self.inspections += 1
        return self.first(self.observe(req))

    def submit_if_current(self, fence, authorize):
        self.submissions += 1
        self.saved_callback = authorize
        cmd = authorize(self.second(self.observe(fence.request)))
        self.commands.append(cmd)
        out = b"ok" if fence.request.operation is Operation.SYNTAX else PIN.encode("ascii")
        return self.respond(fence, 0, out)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.req = request()
        self.port = Port()

    def run_guard(self):
        return dispatch(self.req, worker=self.port)

    def test_syntax_uses_only_fixed_worker_command(self):
        receipt = self.run_guard()
        self.assertEqual(receipt.result, "ok")
        self.assertEqual((self.port.inspections, self.port.submissions), (1, 1))
        cmd, = self.port.commands
        self.assertIs(type(cmd), Command)
        self.assertEqual(cmd.argv[:7], ("/usr/bin/python3", "-I", "-S", "-B", "-W", "ignore", "-c"))
        self.assertEqual(cmd.argv[-2:], ("syntax_check", PIN))
        self.assertNotIn(self.req["path"], cmd.argv)
        self.assertEqual(cmd.environment, (("LC_ALL", "C"),))
        self.assertEqual(cmd.working_directory, "/work")
        self.assertEqual(cmd.fence.request.path, "src/example.py")

    def test_digest_of_approved_source(self):
        self.req["operation"] = "source_digest"
        self.assertEqual(self.run_guard().result, PIN)
        self.assertEqual(self.port.commands[0].argv[-2:], ("source_digest", PIN))

    def test_authorizes_both_string_and_integer_revisions_without_coercion(self):
        self.req["revision"] = "2"
        with self.assertRaises(Denied):
            self.run_guard()
        self.port.grant["revision"] = "2"
        self.assertEqual(self.run_guard().source_sha256, PIN)

    def test_unknown_request_fields_cannot_supply_process_settings(self):
        for name in ("argv", "args", "shell", "cwd", "env", "grant", "worker", "network", "stdin"):
            with self.subTest(field=name), self.assertRaises(Denied):
                dispatch({**self.req, name: "test"}, worker=self.port)
        self.assertEqual(self.port.inspections, 0)

    def test_operation_must_match_hard_allowlist(self):
        for op in ("", "syntax_check ", "unittest", "shell", "setup", ["compile"], None):
            with self.subTest(op=op), self.assertRaises(Denied):
                dispatch({**self.req, "operation": op}, worker=self.port)
        self.assertEqual(self.port.submissions, 0)

    def test_ambiguous_path_and_options_denied(self):
        for bad in ("/src/a.py", "src//a.py", "src/./a.py", "../a.py", "src\\a.py", "-x.py",
                    "dir/-a.py", "src/a.py ", "s\t/x.py", "z/a%2fother.py", ".git/a.py",
                    "nul.py", "COM1/a.py", "a../a.py", "é.py", "x:y.py", "a.py\0",
                    "x/*/a.py", "src/main.PY", "x/" * 17 + "a.py"):
            with self.subTest(path=bad), self.assertRaises(Denied):
                dispatch({**self.req, "path": bad}, worker=self.port)
        self.assertEqual(self.port.inspections, 0)

    def test_required_request_fields_and_exact_types(self):
        for key in self.req:
            altered = self.req.copy()
            del altered[key]
            with self.subTest(missing=key), self.assertRaises(Denied):
                dispatch(altered, worker=self.port)
        for k, v in (("actor", True), ("owner", ""), ("project", "x/y"), ("revision", True),
                     ("revision", -1), ("revision", 2.0), ("task", 7), ("path", None)):
            with self.subTest(key=k), self.assertRaises(Denied):
                dispatch({**self.req, k: v}, worker=self.port)
        self.assertEqual(self.port.inspections, 0)

    def test_grant_requires_exact_keys(self):
        for key in self.port.grant:
            altered = base_grant(self.req)
            del altered[key]
            with self.subTest(missing=key), self.assertRaises(Denied):
                dispatch(self.req, worker=self.with_grant(altered))
        with self.assertRaises(Denied):
            dispatch(self.req, worker=self.with_grant({**self.port.grant, "trusted": True}))

    def with_grant(self, grant):
        port = Port()
        port.grant = grant
        return port

    def test_every_identity_field_must_match(self):
        for k in ("owner", "actor", "project", "task", "revision"):
            self.port.grant = {**base_grant(self.req), k: "other"}
            with self.subTest(k=k), self.assertRaises(Denied):
                self.run_guard()
        self.assertEqual(self.port.submissions, 0)

    def test_scopes_are_literal_finite_and_unique(self):
        for k, v in (("paths", []), ("paths", ["src/other.py"]), ("paths", ["src/*.py"]),
                     ("paths", "src/example.py"), ("paths", ["src/example.py"] * 2),
                     ("operations", ["source_digest"]), ("operations", ["unittest"]),
                     ("operations", []), ("operations", ["syntax_check"] * 2)):
            self.port.grant = {**base_grant(self.req), k: v}
            with self.subTest(k=k, v=v), self.assertRaises(Denied):
                self.run_guard()
        self.assertEqual(self.port.submissions, 0)

    def test_expiry_and_utc_type_are_strict(self):
        for expires in (99, 98, 99.0, False, -1, 253402300800):
            self.port.grant["expires"] = expires
            with self.subTest(expires=expires), self.assertRaises(Denied):
                self.run_guard()
        self.assertEqual(self.port.submissions, 0)

    def test_expiry_at_entry_not_only_at_inspection(self):
        self.port.second = lambda ev: replace(ev, utc_seconds=101)
        with self.assertRaises(Denied):
            self.run_guard()
        self.assertEqual(self.port.commands, [])
        self.assertEqual(self.port.submissions, 1)

    def test_authority_clock_must_not_rollback(self):
        self.port.second = lambda ev: replace(ev, utc_seconds=98)
        with self.assertRaises(Denied):
            self.run_guard()
        self.assertEqual(self.port.commands, [])

    def test_updated_but_still_permitting_grant_requires_new_inspection(self):
        self.port.second = lambda ev: replace(ev, grant={**ev.grant, "expires": 150})
        with self.assertRaises(Denied):
            self.run_guard()
        self.assertEqual(self.port.commands, [])

    def test_durable_revocation_and_worker_snapshot_control_drift_deny(self):
        for field, new in (("worker_id", "worker2"), ("copy_sha256", "9" * 64),
                           ("source_sha256", "8" * 64), ("controls_sha256", "7" * 64),
                           ("fence_epoch", 18)):
            self.port.second = lambda ev: replace(ev, **{field: new})
            with self.subTest(k=field), self.assertRaises(Denied):
                self.run_guard()
        self.assertEqual(self.port.commands, [])

    def test_missing_or_unbound_evidence_never_dispatches(self):
        for change in (lambda ev: None, lambda ev: {}, lambda ev: replace(ev, fence_epoch=True),
                       lambda ev: replace(ev, source_sha256="A" * 64),
                       lambda ev: replace(ev, utc_seconds=False),
                       lambda ev: replace(ev, request=replace(ev.request, task="other")),
                       lambda ev: replace(ev, request=replace(ev.request, revision=2.0)),
                       lambda ev: replace(ev, request=replace(ev.request, operation="syntax_check"))):
            self.port.first = change
            with self.subTest(change=change), self.assertRaises(Denied):
                self.run_guard()
        self.assertEqual(self.port.submissions, 0)

    def test_no_hook_no_admission_even_with_apparent_success(self):
        self.port.submit_if_current = lambda fence, cb: WorkerResult(fence, 0, b"ok")
        with self.assertRaises(Denied):
            self.run_guard()

    def test_callback_single_use_and_no_reuse_after_return(self):
        self.run_guard()
        fence = self.port.commands[0].fence
        with self.assertRaises(Denied):
            self.port.saved_callback(self.port.observe(fence.request))

    def test_second_callback_aborts_even_if_adapter_swallows_denial(self):
        def twice(f, cb):
            cb(self.port.observe(f.request))
            with self.assertRaises(Denied):
                cb(self.port.observe(f.request))
            return WorkerResult(f, 0, b"ok")
        self.port.submit_if_current = twice
        with self.assertRaises(Denied):
            self.run_guard()

    def test_result_must_match_fence_and_bounded_exact_output(self):
        for answer in (lambda f, rc, out: WorkerResult(f, 1, out),
                       lambda f, rc, out: WorkerResult(f, False, out),
                       lambda f, rc, out: WorkerResult(f, 0, b"untrusted text"),
                       lambda f, rc, out: WorkerResult(f, 0, bytearray(out)),
                       lambda f, rc, out: WorkerResult(replace(f, fence_epoch=18), 0, out),
                       lambda f, rc, out: {"status": "ok"}):
            self.port.respond = answer
            with self.subTest(answer=answer), self.assertRaises(Denied):
                self.run_guard()

    def test_unknown_submission_never_retried_or_disclosed(self):
        def lost(*unused):
            raise OSError("private diagnostic")
        self.port.respond = lost
        with self.assertRaisesRegex(Denied, "^command denied$") as caught:
            self.run_guard()
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual(self.port.submissions, 1)

    def test_no_fallback_without_adapter(self):
        with self.assertRaises(Denied):
            dispatch(self.req, worker=None)
