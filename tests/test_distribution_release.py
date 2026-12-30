"""Offline release guards: in-memory Git and ZIP, private synthetic queue."""
from contextlib import closing
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from autopilot import db_schema, task_journal, state_location, release
import release_pack as pack


class PackPrivacy(unittest.TestCase):
    def setUp(self):
        self.rev = "a" * 40
        self.blobs = {name: b"# benign\n" for name in pack.FILES}
        self.blobs["dot.py"] += f"# version='Dot Sandbox {pack.VERSION}'\n".encode()
        self.tree = sorted(self.blobs)
        self.enterContext(patch.object(pack, "git", side_effect=self.git))

    def git(self, *args):
        if args == ("cat-file", "-t", self.rev):
            return b"commit\n"
        if args[:2] == ("cat-file", "blob"):
            self.assertIn(args[2], pack.FILES)
            return self.blobs[args[2]]
        self.assertEqual(args, ("ls-tree", "-rz", self.rev, "--", *sorted(pack.FILES)))
        return b"".join(f"100644 blob {name}\t{name}\0".encode() for name in self.tree)

    def rejected(self):
        output = MagicMock()
        with self.assertRaises(ValueError) as err:
            pack.build(self.rev, output)
        self.assertNotIn("synthetic", str(err.exception).lower())
        output.mkdir.assert_not_called()

    def test_allowed_path_does_not_authorize_contact_or_private_home(self):
        for marker in (b"synthetic+demo@example.invalid", b"/home/synthetic/project",
                       b"/Users/synthetic/project", rb"C:\Users\synthetic\project",
                       b"+1 202 555 0100", b"prefix-sandbox@example.invalid"):
            with self.subTest(case=marker):
                self.blobs["NOTICE"] = b"Reviewed by " + marker + b"\n"
                self.rejected()

    def test_refuse_credentials_inside_allowed_sources(self):
        for marker in (b"sk-" + b"synthetic" * 4, b"-----BEGIN " + b"PRIVATE KEY-----",
                       b"Bearer " + b"synthetic" * 3, b"ghp_" + b"synthetic" * 4,
                       b'https://demo:synthetic@example.invalid',
                       b'BOT_TOKEN = "synthetic_mock_value"'):
            with self.subTest(case=marker):
                self.blobs["core.py"] = b"# " + marker + b"\n"
                self.rejected()

    def test_no_opaque_payload_in_text_allowlist(self):
        for marker in (b"\x00", b"\xff"):
            with self.subTest(case=marker):
                self.blobs["LICENSE"] = marker
                self.rejected()

    def test_invalid_source_diagnostic_stays_private(self):
        self.blobs["core.py"] = b"def synthetic_bad(:\n"
        self.rejected()

    def test_unexpected_tree_path_stays_private(self):
        self.tree.append("NOTICE/synthetic-file")
        self.rejected()

    def test_legacy_update_stays_separate_and_reproducible(self):
        self.assertFalse(any(n.startswith(("autopilot/", "bridge/")) for n in pack.FILES))
        self.assertNotIn("install-autopilot.sh", pack.FILES)
        self.assertTrue({"dot", "dot.py", "run.sh", "dot-sandbox", "core.py"} <= pack.FILES)
        self.blobs["dot.py"] += b"# sandbox@example.invalid\n"
        self.blobs["review.py"] += b"# fixture@example.invalid\n"
        self.blobs["NOTICE"] = b"$HOME/sample; $USER; @org/package; package@1.2.3; example.invalid\n"
        first = pack.archive(self.rev)
        self.tree.reverse()
        self.assertEqual(pack.archive(self.rev), first)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(archive.namelist(), sorted('cli040.py' if n == 'cli.py' else n for n in pack.FILES))
            self.assertEqual(archive.read("NOTICE"), self.blobs["NOTICE"])


class HistoryPrivacy(unittest.TestCase):
    def test_private_extension_names_do_not_escape_through_history(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).absolute()
        goal = "Correct the synthetic demo sum without changing its public API."
        tid = release.command("start", state_root=root, project="demo", goal=goal)["task_id"]
        private_kind = "PRIVATE_CONTACT_5550100"
        with closing(db_schema.connect(state_location.state_path(root))) as db:
            with task_journal.transaction(db):
                when = task_journal.history(db, tid)[-1].at_ms
                saved = task_journal.append_event(db, tid, private_kind, {"note": "private body"}, when)
            reply = release.command("history", state_root=root, task_id=tid)
            self.assertEqual(task_journal.history(db, tid)[-1], saved)
        for marker in (private_kind, "private body", goal, str(root)):
            self.assertNotIn(marker, json.dumps(reply))
        self.assertEqual(reply["events"][-1],
                         {"seq": saved.seq, "at_ms": saved.at_ms, "kind": "EXTENSION"})
        self.assertEqual(reply["events"][0]["kind"], "CREATED")
        self.assertIn("LOCAL_GOAL_PINNED", [e["kind"] for e in reply["events"]])
