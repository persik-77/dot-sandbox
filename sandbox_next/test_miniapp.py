"""Offline contract tests. Fake adapter only; this suite never grants approval."""
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import unittest

from sandbox_next.miniapp import MiniApp, Unavailable, project_core


def canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fixture():
    patch = "--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-x = 1\n+x = 'café <form>'\n"
    files = [dict(path="code.py", before="5"*64, after="6"*64)]
    return dict(schema="approval-miniapp/1", review_id="r-41", core_digest="1"*64,
                service="isolated-copy", grant=dict(owner="human", actor="worker", project="p",
                task="t", revision="4"*64, expires=300, operations=["read", "write"], paths=["code.py"]),
                patch=patch, patch_sha256=sha(patch.encode()), files=files, files_sha256=sha(canon(files)),
                checks=[dict(name="offline-tests", status="pass", suite_sha256="8"*64, evidence_sha256="7"*64, expected=9, passed=9)])


class BoundFake:
    def __init__(self):
        self.doc = fixture()
        self.offered = []
        self.pending = True
        self.authed = True
        self.reads = 0
        self.at_offer = lambda: None

    def current(self):
        self.reads += 1
        if not (self.authed and self.pending):
            raise ValueError("private diagnostic")
        return canon(self.doc)

    def offer(self, *, expected, decision):
        self.at_offer()
        if not self.authed or not self.pending or expected != canon(self.doc):
            return False
        self.pending = False
        self.offered.append((expected, decision))
        return True


class MiniAppTests(unittest.TestCase):
    def setUp(self):
        self.backend = BoundFake()
        self.now = 200
        self.app = MiniApp(enabled=True, backend=self.backend, clock=lambda: self.now)

    def intent(self, choice="approve"):
        return dict(fingerprint=self.app.view()["fingerprint"], decision=choice)

    def test_exact_display_and_canonical_utf8_fingerprint(self):
        v = self.app.view()
        self.assertEqual(v["review"], self.backend.doc)
        self.assertEqual(v["fingerprint"], sha(canon(fixture())))
        self.assertTrue(v["can_request_approval"])
        self.assertIn("café <form>", v["review"]["patch"])
        self.assertFalse(self.backend.offered)

    def test_default_and_nonliteral_enable_never_query(self):
        for app in (MiniApp(backend=self.backend), MiniApp(enabled=1, backend=self.backend),
                    MiniApp(enabled=True)):
            with self.assertRaises(Unavailable):
                app.view()
        self.assertEqual(self.backend.reads, 0)

    def test_each_choice_only_staged(self):
        for choice in ("approve", "deny"):
            with self.subTest(choice=choice):
                self.backend.pending = True
                self.assertEqual(self.app.propose(self.intent(choice)), {"state":"awaiting_owner_confirmation"})
                self.assertEqual(self.backend.offered[-1], (canon(fixture()), choice))

    def test_repeated_offer_rejected(self):
        body = self.intent()
        self.app.propose(body)
        with self.assertRaises(Unavailable):
            self.app.propose(body)
        self.assertEqual(len(self.backend.offered), 1)

    def test_client_identity_proof_or_content_not_accepted(self):
        for field in ("owner", "actor", "user", "authenticated", "grant", "patch", "initData", "proof", "core_digest"):
            with self.subTest(field=field), self.assertRaises(Unavailable):
                self.app.propose(dict(self.intent(), **{field:"x"}))
        self.assertFalse(self.backend.offered)

    def test_stale_display_rejected_for_all_bound_fields(self):
        changes = [("core_digest","2"*64),("review_id","r-new"),("service","other"),
                   ("revision","8"*64),("expires",301),("paths",["code.py","extra"]),
                   ("operations",["write"]),("project","p2"),("task","t2"),("owner","human2"),
                   ("actor","worker2"),("after","9"*64),("evidence_sha256","a"*64)]
        for field, value in changes:
            self.backend.doc = fixture()
            body = self.intent("deny")
            root = self.backend.doc
            target = root if field in root else (root["grant"] if field in root["grant"] else
                     root["files"][0] if field == "after" else root["checks"][0])
            target[field] = value
            with self.subTest(field=field), self.assertRaises(Unavailable):
                self.app.propose(body)
        self.assertFalse(self.backend.offered)

    def test_revised_patch_and_hash_require_new_view(self):
        old = self.intent()
        self.backend.doc["patch"] += "+# more\n"
        self.backend.doc["patch_sha256"] = sha(self.backend.doc["patch"].encode())
        with self.assertRaises(Unavailable):
            self.app.propose(old)

    def test_local_mutation_of_display_is_not_backend_authority(self):
        v = self.app.view()
        v["review"]["grant"]["owner"] = "forged"
        self.assertEqual(self.app.view()["review"]["grant"]["owner"], "human")
        with self.assertRaises(Unavailable):
            self.app.propose({"fingerprint":sha(canon(v["review"])), "decision":"approve"})

    def test_failed_or_unrun_checks_allow_deny_only(self):
        for status in ("fail", "not_run"):
            self.backend.pending = True
            check = self.backend.doc["checks"][0]
            check.update(status=status, passed=0 if status == "not_run" else 8, evidence_sha256=None if status == "not_run" else "0"*64)
            self.assertFalse(self.app.view()["can_request_approval"])
            with self.assertRaises(Unavailable):
                self.app.propose(self.intent())
            self.app.propose(self.intent("deny"))
        self.assertEqual([x[1] for x in self.backend.offered], ["deny","deny"])

    def test_expiry_exact_and_wrong_clock(self):
        for value in (300, 301, True, 200.0, -1):
            self.now = 200
            body = self.intent()
            self.now = value
            with self.subTest(value=value), self.assertRaises(Unavailable):
                self.app.propose(body)
        self.assertFalse(self.backend.offered)

    def test_permission_fields_required_and_scoped(self):
        mutations = [("paths",[]), ("paths",["code.py","code.py"]), ("paths",["../code.py"]),
                     ("paths",["absent"]), ("operations",["read"]), ("operations",["write","exec"]),
                     ("expires",True), ("owner","worker"), ("revision","A"*64)]
        for key, value in mutations:
            self.backend.doc = fixture()
            self.backend.doc["grant"][key] = value
            with self.subTest(key=key,value=value), self.assertRaises(Unavailable):
                self.app.view()
        self.backend.doc = fixture()
        del self.backend.doc["grant"]["actor"]
        with self.assertRaises(Unavailable):
            self.app.view()

    def test_invalid_checks_files_and_patch_fail_closed(self):
        d = fixture()
        for field,value in [("checks",[]),("checks",d["checks"]*2),("files",d["files"]*2),
                            ("files",[{"path":"code.py","before":None,"after":None}]),
                            ("checks",[{"name":"tests","status":"pass","evidence_sha256":None}]),
                            ("patch_sha256","0"*64),("review_id",""),("core_digest","NO")]:
            self.backend.doc = dict(d, **{field:value})
            with self.subTest(field=field), self.assertRaises(Unavailable):
                self.app.view()
        patch = "confusing\u202ediff"
        self.backend.doc = dict(d, patch=patch, patch_sha256=sha(patch.encode()))
        with self.assertRaises(Unavailable):
            self.app.view()

    def test_unknown_decision_or_bad_hash_do_not_read_authority(self):
        for body in ({}, {"decision":"approve","fingerprint":False}, {"decision":"apply","fingerprint":"f"*64},
                     {"decision":"deny","fingerprint":"A"*64}):
            with self.assertRaises(Unavailable):
                self.app.propose(body)
        self.assertEqual(self.backend.reads, 0)

    def test_unauthenticated_on_recheck(self):
        body = self.intent()
        self.backend.authed = False
        with self.assertRaisesRegex(Unavailable, "^Review unavailable; no confirmed decision.$"):
            self.app.propose(body)
        self.assertFalse(self.backend.offered)

    def test_adapter_closes_change_between_read_and_offer(self):
        self.backend.at_offer = lambda: self.backend.doc.update(review_id="r-next")
        with self.assertRaises(Unavailable):
            self.app.propose(self.intent())
        self.assertFalse(self.backend.offered)

    def test_nonliteral_ack_and_lost_ack_not_treated_as_success_or_retried(self):
        seen = []
        def offer(**_):
            seen.append(1)
            if len(seen) == 1:
                return 1
            raise RuntimeError("private status")
        self.backend.offer = offer
        for count in (1, 2):
            with self.assertRaises(Unavailable):
                self.app.propose(self.intent())
            self.assertEqual(len(seen), count)

    def test_bad_wire_data_rejected(self):
        raw = canon(fixture())
        for data in (b'{', raw.decode(), b'x'*524289, raw.replace(b'"owner":', b'"owner":"spoof","owner":'),
                     b'\xff', b'[]'):
            self.backend.current = lambda data=data: data
            with self.assertRaises(Unavailable):
                self.app.view()


class CoreProjectionTests(unittest.TestCase):
    def core(self):
        v = fixture()
        checks = [dict(name="offline-tests", suite_sha256="8"*64, report_sha256="7"*64, expected=9, passed=9,
                       revision=v["grant"]["revision"], patch_sha256=v["patch_sha256"], files_sha256=v["files_sha256"])]
        core = {k:v[k] for k in ("grant","service","patch","patch_sha256","files","files_sha256")}
        core.update(schema="private-owner-review/0.8.0-v1",instance="r-41",checks=checks)
        return core

    def test_exact_core_pin_projection(self):
        raw = canon(self.core())
        actual = json.loads(project_core(task="t", digest=sha(raw), document=raw, now=200))
        expected = fixture()
        expected["core_digest"] = sha(raw)
        self.assertEqual(actual, expected)

    def test_unsupported_core_fields_bad_pin_bad_task_or_noncanonical_rejected(self):
        raw = canon(self.core())
        for data, task, pin in [(raw,"other",sha(raw)), (raw,"t","3"*64), (raw+b" ","t",sha(raw+b" ")),
                                (canon(dict(self.core(),extra="hidden")),"t",None)]:
            with self.assertRaises(Unavailable):
                project_core(task=task, digest=pin or sha(data), document=data, now=200)

    def test_checks_must_match_exact_core_and_manifest(self):
        for field in ("revision","files_sha256","patch_sha256"):
            core = self.core()
            core["checks"][0][field] = "3"*64
            raw = canon(core)
            with self.assertRaises(Unavailable):
                project_core(task="t", digest=sha(raw), document=raw, now=200)
        for passed,expected in [(True,1), (10,9), (8,9), (0,0)]:
            core = self.core()
            core["checks"][0].update(passed=passed,expected=expected)
            raw = canon(core)
            with self.assertRaises(Unavailable):
                project_core(task="t",digest=sha(raw),document=raw,now=200)


    def test_out_of_order_core_evidence_is_not_silently_reordered(self):
        for part in ("files", "checks"):
            core = self.core()
            if part == "files":
                core["grant"]["paths"].append("a.py")
                core["files"].append(dict(core["files"][0], path="a.py"))
                core["files_sha256"] = sha(canon(core["files"]))
                core["checks"][0]["files_sha256"] = core["files_sha256"]
            else:
                core["checks"].append(dict(core["checks"][0], name="a"))
            raw = canon(core)
            with self.assertRaises(Unavailable):
                project_core(task="t", digest=sha(raw), document=raw, now=200)


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []

    def handle_starttag(self, tag, attrs):
        self.entries.append((tag, dict(attrs)))


class StaticPageTests(unittest.TestCase):
    def setUp(self):
        self.page = Path(__file__).with_name("miniapp.html").read_text(encoding="utf-8")
        parser = Tags()
        parser.feed(self.page)
        self.tags = parser.entries

    def test_actions_start_locked_and_review_starts_hidden(self):
        by_id = {a["id"]:a for t,a in self.tags if "id" in a}
        for key in ("deny","approve","confirm","back"):
            self.assertIn("disabled", by_id[key])
        self.assertIn("hidden", by_id["review"])
        self.assertEqual(by_id["status"]["role"], "status")

    def test_static_page_has_no_external_resources_or_client_identity(self):
        self.assertFalse(any("src" in a or "href" in a or t == "form" for t,a in self.tags))
        for marker in ("fetch(", "XMLHttpRequest", "innerHTML", "initDataUnsafe", "localStorage", "sendData("):
            self.assertNotIn(marker, self.page)
        self.assertIn("connect-src 'none'", self.page)
        self.assertIn("textContent = r.patch", self.page)
        self.assertIn("width=device-width", self.page)
        self.assertIn("mountApprovalReview", self.page)


if __name__ == "__main__":
    unittest.main()
