"""Synthetic, local-only checks for the fixed Dot 3 pilot. No driver or RUN."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path


class PilotTemplate(unittest.TestCase):
    def test_operator_has_no_private_defaults_or_custom_route(self):
        path = Path(__file__).resolve().parents[1] / "watcher/pilot15h.operator.example.json"
        pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=list)
        fields = {"root", "journal", "coordinator", "receiver_db", "lock_dir", "pin",
                  "window", "chat_title", "author", "deadline", "timeout", "expires",
                  "ready_timeout_ms", "send_timeout_ms", "confirm_timeout_ms"}
        self.assertEqual(len(pairs), len(fields))
        self.assertEqual(dict(pairs), dict.fromkeys(fields))


class PilotConfig(unittest.TestCase):
    def setUp(self):
        from watcher import config_live, pilot15h
        self.config, self.cli = config_live, pilot15h.main
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve(strict=True)
        self.root, self.private, locks, receiver = (
            home / name for name in ("root3", "private", "locks", "receiver"))
        for path in (self.root, self.private, locks, receiver):
            path.mkdir(mode=0o700)
        (self.root / "AP100").mkdir(mode=0o700)
        self.project = self.root / "AP100/pilot15h"
        self.operator = self.private / "operator.json"
        self.plan = self.private / "live.json"
        self.route = self.private / "receiver.json"
        self.gate = self.private / "RUN.state"
        self.db = receiver / "receiver.sqlite3"
        self.queue = home / "queue"
        self.journal = home / "journal"
        expiry = int(time.time()) + 600
        self.values = {
            "root": str(self.root), "journal": str(self.journal),
            "coordinator": str(self.queue), "receiver_db": str(self.db),
            "lock_dir": str(locks), "pin": "https://chatgpt.com/c/fixture",
            "window": "X11:101:123456:4321:Dot - Google Chrome", "chat_title": "Dot 3",
            "author": "author-3", "deadline": expiry + 60, "timeout": 120,
            "expires": expiry, "ready_timeout_ms": 15000, "send_timeout_ms": 15000,
            "confirm_timeout_ms": 15000,
        }
        self.write(self.operator, self.values)

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")
        path.chmod(0o600)

    def call(self, rc, action, *extra):
        path = self.operator if action == "--generate" else self.plan
        output = io.StringIO()
        with redirect_stdout(output):
            result = self.cli([action, str(path), *extra])
        self.assertEqual(result, rc, output.getvalue())
        self.assertNotIn(str(path.parent), output.getvalue())
        self.assertNotIn(self.values["pin"], output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["status"], "OK" if not rc else "HOLD")

    def test_two_distinct_inputs_only_and_hash_includes_lf(self):
        self.call(0, "--generate")
        cfg = self.config._read(self.plan, provisioning=True)
        self.assertEqual(cfg.project, "pilot15h")
        self.assertEqual(dict(cfg.roots), {"3": self.root})
        self.assertNotEqual(*cfg.challenges)
        self.assertEqual([task.next_id for task in cfg.tasks], ["pilot15h-2", None])
        for slot, task in enumerate(cfg.tasks, 1):
            item = self.project / str(slot)
            self.assertEqual({p.name for p in item.iterdir()}, {"TASK.md", "challenge"})
            self.assertEqual((task.root, task.slot), ("3", slot))
            data = (item / "challenge").read_bytes()
            self.assertRegex(data, rb"^[0-9a-f]{64}\n\Z")
            self.assertEqual(task.expected, ("watcher/result.txt",))
            self.assertEqual(task.challenge_sha256, hashlib.sha256(data).hexdigest())
            self.assertNotEqual(task.challenge_sha256, hashlib.sha256(data.rstrip()).hexdigest())
        mapping = json.loads(self.route.read_bytes())["mapping"]
        self.assertEqual(len(mapping), 1)
        self.assertEqual(mapping[0]["folder"], "AP100/pilot15h/2")
        self.assertFalse(any(p.exists() for p in (self.journal, self.queue, self.db, self.gate)))

    def test_reject_overrides_foreign_lanes_duplicates_and_unsafe_paths(self):
        for changed in ({"project": "any"}, {"folder": "AP100/integrate46r3/2"},
                        {"challenges": []}, {"expires": 1}, {"timeout": True},
                        {"ready_timeout_ms": False}, {"chat_title": "Dot Sandbox 4"},
                        {"chat_title": "Dot 8"}, {"pin": "https://chatgpt.com/c/test?x=1"},
                        {"window": "X11:0:0123:1234:Dot"},
                        {"root": str(self.root) + "/../root3"},
                        {"coordinator": str(self.journal)}, {"journal": str(self.root / "x")}):
            with self.subTest(field=next(iter(changed))):
                self.write(self.operator, {**self.values, **changed})
                self.call(2, "--generate")
                self.assertFalse(self.project.exists())
        self.operator.write_text('{"timeout": 1,' + json.dumps(self.values)[1:],
                                 encoding="utf-8")
        self.call(2, "--generate")
        self.assertFalse(self.project.exists())

    def test_reject_untrusted_mode_and_preexisting_project(self):
        self.operator.chmod(0o644)
        self.call(2, "--generate")
        self.operator.chmod(0o600)
        self.project.mkdir()
        (self.project / "old").write_bytes(b"untouched")
        self.call(2, "--generate")
        self.assertEqual((self.project / "old").read_bytes(), b"untouched")
        self.assertFalse(self.plan.exists())

    def test_symlink_never_followed(self):
        self.project.symlink_to(self.private, target_is_directory=True)
        self.call(2, "--generate")
        self.assertEqual(list(self.private.iterdir()), [self.operator])

    def test_approval_is_explicit_and_never_part_of_generate(self):
        self.call(2, "--generate", "--approve-two-tasks")
        self.call(0, "--generate")
        self.call(2, "--provision")
        self.call(2, "--provision", "--approve-two-tasks", "--other")
        self.call(2, "--check")
        self.assertFalse(any(p.exists() for p in (self.journal, self.queue, self.db, self.gate)))

    def test_no_downgrade_or_arbitrary_subfolder_mapping(self):
        self.call(0, "--generate")
        original = self.plan.read_bytes()
        for changed in ({"version": 1}, {"project": "integrate46r3"},
                        {"project": "../pilot15h"}, {"challenges": ["0" * 64] * 2},
                        {"receiver_config": str(self.private / "any.json")}):
            self.write(self.plan, {**json.loads(original), **changed})
            self.call(2, "--provision", "--approve-two-tasks")
        for changed in ({"slot": 2}, {"root": "4"}, {"expected": ["watcher/other.txt"]},
                        {"next_id": "job-3"}, {"cards": ["extra"]}):
            doc = json.loads(original)
            doc["tasks"][0].update(changed)
            self.write(self.plan, doc)
            self.call(2, "--provision", "--approve-two-tasks")
        self.plan.write_bytes(original)
        route = self.route.read_bytes()
        for folder in ("AP100/integrate46r3/2", "AP100/pilot15h/1", "AP100/other/2"):
            doc = json.loads(route)
            doc["mapping"][0]["folder"] = folder
            self.write(self.route, doc)
            self.call(2, "--provision", "--approve-two-tasks")
        self.assertFalse(any(p.exists() for p in (self.journal, self.queue, self.db, self.gate)))

    def test_verify_input_content_and_reject_early_output_before_grants(self):
        self.call(0, "--generate")
        for file in ("1/challenge", "2/TASK.md"):
            path = self.project / file
            original = path.read_bytes()
            path.write_bytes(original + b"altered")
            self.call(2, "--provision", "--approve-two-tasks")
            path.write_bytes(original)
        (self.project / "2/out").mkdir()
        self.call(2, "--provision", "--approve-two-tasks")
        self.assertFalse(any(p.exists() for p in (self.journal, self.queue, self.db, self.gate)))

    def test_existing_gate_denies_provisioning_even_if_paused(self):
        self.call(0, "--generate")
        self.gate.write_bytes(b"PAUSED\n")
        self.call(2, "--provision", "--approve-two-tasks")
        self.assertEqual(self.gate.read_bytes(), b"PAUSED\n")
        self.assertFalse(self.db.exists())

    def test_two_grants_no_run_no_reprovision_no_repair_of_revocation(self):
        self.call(0, "--generate")
        self.call(0, "--provision", "--approve-two-tasks")
        self.call(0, "--check")
        self.call(2, "--provision", "--approve-two-tasks")
        self.call(2, "--generate")
        queue = self.queue / "coordinator.sqlite3"
        with closing(sqlite3.connect(queue)) as db:
            rows = db.execute("SELECT next_id FROM approvals ORDER BY next_id").fetchall()
            self.assertEqual(rows, [(None,), ("pilot15h-2",)])
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone(), (0,))
            db.execute("DELETE FROM approvals WHERE next_id IS NULL")
            db.commit()
        self.call(2, "--check")
        with closing(sqlite3.connect(queue)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM approvals").fetchone(), (1,))
        self.assertFalse(self.gate.exists())


if __name__ == "__main__":
    unittest.main()
