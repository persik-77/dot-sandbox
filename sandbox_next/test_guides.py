"""Offline checks for the optional guide. No host adapter or project is touched."""
import hashlib
import io
import json
import unittest

from sandbox_next import guides


def invoke(*args):
    out, err = io.StringIO(), io.StringIO()
    rc = guides.main(args, stdout=out, stderr=err)
    return rc, out.getvalue(), err.getvalue()


class GuideTests(unittest.TestCase):
    def test_exact_source_and_after_bytes(self):
        proposal = guides.demo()["proposal"]
        h = lambda b: hashlib.sha256(b).hexdigest()
        self.assertEqual(proposal["before_sha256"], h(b"MESSAGE = 'Hello'\n"))
        self.assertEqual(proposal["after_sha256"], h(b"MESSAGE = 'Hello, Playground!'\n"))
        self.assertEqual(proposal["diff"],
                         "--- a/examples/greeting.py\n+++ b/examples/greeting.py\n"
                         "@@ -1 +1 @@\n-MESSAGE = 'Hello'\n+MESSAGE = 'Hello, Playground!'\n")
        self.assertEqual(proposal["status"], "UNVERIFIED")
        self.assertEqual(proposal["tests"], "NOT_RUN")
        self.assertIs(proposal["applied_to_original"], False)

    def test_public_preview_is_canonical_not_permission(self):
        rc, output, err = invoke("preview-json")
        self.assertEqual((rc, err), (0, ""))
        doc = json.loads(output)
        canonical = json.dumps(doc, ensure_ascii=False, allow_nan=False, sort_keys=True,
                               separators=(",", ":"))
        self.assertEqual(output, canonical + "\n")
        run = guides.demo()
        self.assertEqual(run["preview_sha256"], hashlib.sha256(canonical.encode()).hexdigest())
        self.assertEqual(run["owner_approval"], "NONE")
        self.assertEqual(run["live_actions"], 0)
        self.assertEqual(doc["ttl_seconds_at_preview"], 60)
        self.assertIsNone(doc["policy"]["external_context"])
        self.assertFalse(doc["policy"]["network"])
        self.assertEqual(doc["policy"]["commands"], [])
        self.assertEqual(doc["read_paths"], ["examples/greeting.py"])

    def test_snapshot_identity_covers_exact_manifest(self):
        source_hash = hashlib.sha256(b"MESSAGE = 'Hello'\n").hexdigest()
        manifest = ('{"examples/greeting.py":"' + source_hash + '"}').encode()
        revision = hashlib.sha256(manifest).hexdigest()
        primary = guides.preview_document()["policy"]["primary"]
        self.assertEqual(primary["current_revision"], revision)
        self.assertEqual(primary["grant"]["revision"], revision)

    def test_two_runs_are_identical_and_have_isolated_state(self):
        first = invoke("demo", "--json")
        self.assertEqual((first[0], first[2]), (0, ""))
        altered = guides.demo()
        altered["preview"]["policy"]["primary"]["grant"]["operations"].append("execute")
        altered["cases"].clear()
        self.assertEqual(invoke("demo", "--json"), first)
        self.assertEqual(json.loads(first[1]), guides.demo())

    def test_documented_case_table(self):
        self.assertEqual(guides.demo()["cases"], {
            "listed-read": "FIXTURE_MATCH", "listed-write-on-copy": "FIXTURE_MATCH",
            "unlisted-read": "DENY_SCOPE", "secondary-without-grant": "DENY_BINDING",
            "expired-at-boundary": "DENY_TIME", "unknown-controls": "DENY_CONTROLS",
            "revoked": "DENY_REVOKED_OR_UNKNOWN",
        })

    def classify(self, req=None, **controls):
        return guides._lesson_result(guides._request("read") if req is None else req,
                                     **{"now": guides._at(), "controls": True,
                                        "revoked": False, **controls})

    def test_grant_binding_and_scope(self):
        req = guides._request("write")
        for field in ("owner", "actor", "project", "task", "revision"):
            with self.subTest(field=field):
                self.assertEqual(self.classify({**req, field: "another"}), "DENY_BINDING")
        for field, value in (("path", "../examples/greeting.py"), ("operation", "exec"),
                             ("path", "examples//greeting.py"), ("path", "/examples/greeting.py")):
            with self.subTest(field=field, value=value):
                self.assertEqual(self.classify({**req, field: value}), "DENY_SCOPE")

    def test_missing_extra_and_wrong_typed_inputs(self):
        req = guides._request("read")
        for key in req:
            with self.subTest(key=key):
                self.assertEqual(self.classify({k: v for k, v in req.items() if k != key}),
                                 "DENY_INPUT")
        for obj in ([], {**req, "approved": True}, {**req, "owner": ["example-owner"]}):
            self.assertEqual(self.classify(obj), "DENY_INPUT")

    def test_time_and_unknown_controls(self):
        t = guides._at()
        self.assertEqual(self.classify(now=t + 59), "FIXTURE_MATCH")
        for bad in (t - 1, t + 60, t + 61, True, float(t), None):
            self.assertEqual(self.classify(now=bad), "DENY_TIME")
        for unverified in (False, None, 1, "true"):
            self.assertEqual(self.classify(controls=unverified), "DENY_CONTROLS")
        for uncertain in (True, None, 0, "false"):
            self.assertEqual(self.classify(revoked=uncertain), "DENY_REVOKED_OR_UNKNOWN")

    def test_single_chapters_and_full_transcript(self):
        rc, all_text, err = invoke("tutorial")
        self.assertEqual((rc, err), (0, ""))
        for n in range(1, 5):
            rc, chapter, err = invoke("tutorial", str(n))
            self.assertEqual((rc, err), (0, ""))
            _, body = chapter.split("\n\n", 1)
            self.assertTrue(body.startswith(f"{n}. "))
            self.assertIn(body.strip(), all_text)
        self.assertEqual(invoke("demo")[1], all_text)

    def test_cli_rejects_bad_inputs_without_echoing(self):
        for args in (("tutorial", "0"), ("tutorial", "01"), ("tutorial", "5"),
                     ("demo", "--project", "private-value"), ("apply", "private-value"),
                     ("preview-json", "--file", "private-value"), ("--live",)):
            with self.subTest(args=args):
                rc, out, err = invoke(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertNotIn("private-value", err)
                self.assertIn("Unsupported option", err)

    def test_no_args_only_displays_help(self):
        rc, out, err = invoke()
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(invoke("--help")[1], out)
        self.assertNotIn("FIXTURE_MATCH", out)


if __name__ == "__main__":
    unittest.main()
