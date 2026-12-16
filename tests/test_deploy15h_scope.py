"""Offline pilot15h binding checks. No GUI, driver, command, or live approval."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock

from watcher import controller as c, coordinator as q, receiver_host, runner, transport


def sha(data):
    return hashlib.sha256(data).hexdigest()


class TestPilotScope(unittest.TestCase):
    def setUp(self):
        tree = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tree.cleanup)
        home = Path(tree.name)
        self.root, self.journal = home / "root", home / "journal"
        self.root.mkdir(mode=0o700)
        self.roots = {"3": self.root}
        self.challenge = b"ab" * 32 + b"\n"
        self.legacy = c.Task("3", 2, "writer", ("watcher/result.txt",),
                             int(time.time()) + 600, 90)
        self.slot = self.root / "AP100" / "pilot15h" / "2"
        self.out = self.slot / "out"
        self.out.mkdir(parents=True)
        (self.slot / "challenge").write_bytes(self.challenge)
        self.reviews = []

    def pilot(self):
        self.assertTrue(hasattr(c, "PilotTask"), "no challenge-bound pilot scope")
        return c.PilotTask(**asdict(self.legacy), project="pilot15h",
                           challenge_sha256=sha(self.challenge))

    def submit(self):
        (self.out / "START.txt").write_bytes(self.challenge)
        target = self.out / "files" / "watcher" / "result.txt"
        target.parent.mkdir(parents=True)
        target.write_bytes(sha(self.challenge).encode("ascii"))
        (self.out / "REPORT.md").write_bytes(b"synthetic exercise\n")
        (self.out / "DONE.txt").write_bytes(b"complete\n")

    def controller(self, task):
        def review(submission):
            self.reviews.append(submission)
            return c.Review("PASS")  # unit test of the scanner, not live verification

        return c.Controller(self.roots, (task,), self.journal, review=review)

    def test_domain_and_challenge_separate_approvals_and_journal(self):
        task = self.pilot()
        changed = replace(task, challenge_sha256=sha(self.challenge.rstrip()))
        self.assertEqual(set(asdict(self.legacy)), {
            "root", "slot", "author", "expected", "deadline", "timeout", "next_id", "cards"
        })
        old = ["integrate46r3/queue-v2", "3", 2, "writer", ["watcher/result.txt"],
               float(task.deadline), 90.0, None, []]
        self.assertEqual(q.approval_id(self.legacy),
                         sha(json.dumps(old, separators=(",", ":")).encode("ascii")))
        self.assertEqual(len({q.approval_id(t) for t in (task, changed, self.legacy)}), 3)
        c.initialize_journal(self.journal, self.roots, (task,))
        self.assertEqual((self.journal / "READY").read_bytes(), b"pilot15h:journal:1\n")
        for foreign in (self.legacy, changed):
            event, = self.controller(foreign).tick()
            self.assertEqual((event.status, event.code), ("HOLD", "ACCESS_ERROR"))
        self.assertFalse(self.reviews)

    def test_pilot_rejects_mixed_roots_paths_manifests_and_duplicate_challenges(self):
        task = self.pilot()
        for edit in (dict(project="integrate46r3"), dict(project="../pilot15h"),
                     dict(project="/tmp"), dict(root="4"), dict(slot=3),
                     dict(challenge_sha256="A" * 64), dict(challenge_sha256=None),
                     dict(expected=("watcher/other.txt",)), dict(cards=("card",)),
                     dict(next_id="third")):
            with self.subTest(edit=edit):
                bad = replace(task, **edit)
                with self.assertRaises(ValueError):
                    c.validate_plan(self.journal, self.roots, (bad,))
                with self.assertRaises(ValueError):
                    q.approval_id(bad)
        first = replace(task, slot=1, next_id="second")
        for other in (task, self.legacy):
            with self.assertRaises(ValueError):
                c.validate_plan(self.journal, self.roots, (first, other))
        with self.assertRaises(ValueError):
            c.validate_plan(self.journal, {**self.roots, "4": self.root.parent / "other"},
                            (task,))

    def test_legacy_tree_cannot_supply_a_current_result(self):
        task = self.pilot()
        c.initialize_journal(self.journal, self.roots, (task,))
        legacy = self.root / "AP100" / "integrate46r3" / "2" / "out"
        legacy.mkdir(parents=True)
        (legacy / "START.txt").write_bytes(b"2")
        (legacy / "DONE.txt").write_bytes(b"stale")
        controller = self.controller(task)
        self.assertEqual(controller.tick()[0].status, "WAITING")
        self.submit()
        self.assertEqual(controller.tick()[0].status, "DONE")
        self.assertEqual(self.controller(task).tick()[0].status, "DONE")
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.reviews[0].files["watcher/result.txt"],
                         sha(self.challenge).encode("ascii"))
        (self.out / "REPORT.md").write_text("edited after DONE", encoding="ascii")
        event, = self.controller(task).tick()
        self.assertEqual((event.status, event.code), ("HOLD", "CHANGED"))
        self.assertEqual(len(self.reviews), 1)

    def test_start_requires_challenge_including_trailing_newline(self):
        task = self.pilot()
        c.initialize_journal(self.journal, self.roots, (task,))
        self.submit()
        (self.out / "START.txt").write_bytes(self.challenge.rstrip())
        self.assertEqual(self.controller(task).tick()[0].status, "HOLD")
        self.assertFalse(self.reviews)

    def test_start_matching_changed_challenge_is_not_proof(self):
        task = self.pilot()
        c.initialize_journal(self.journal, self.roots, (task,))
        self.challenge = b"cd" * 32 + b"\n"
        (self.slot / "challenge").write_bytes(self.challenge)
        self.submit()
        event, = self.controller(task).tick()
        self.assertEqual((event.status, event.code), ("HOLD", "INVALID_SUBMISSION"))
        self.assertFalse(self.reviews)

    def test_challenge_replacement_after_start_invalidates_attempt(self):
        task = self.pilot()
        c.initialize_journal(self.journal, self.roots, (task,))
        (self.out / "START.txt").write_bytes(self.challenge)
        self.assertEqual(self.controller(task).tick()[0].status, "START")
        new = self.slot / "new"
        new.write_bytes(self.challenge)
        new.replace(self.slot / "challenge")
        event, = self.controller(task).tick()
        self.assertEqual((event.status, event.code), ("HOLD", "CHANGED"))
        self.assertFalse(self.reviews)

    def test_first_grant_cannot_be_used_as_direct_issue(self):
        task = replace(self.pilot(), slot=1, next_id="second")
        queue = self.root.parent / "queue"
        queue.mkdir(mode=0o700)
        db_path = queue / "coordinator.sqlite3"
        db_path.touch(mode=0o600)
        token = q.approval_id(task)
        with closing(sqlite3.connect(db_path)) as db:
            db.executescript(q.COORDINATOR_DDL)
            db.execute("INSERT INTO routes VALUES(?,?)", (token, task.author))
            db.execute("INSERT INTO approvals VALUES(?,?,?,?)",
                       (token, q.PROFILE, task.next_id, task.deadline))
            db.commit()
            bridge = q.SQLiteCoordinator(queue)
            self.assertTrue(bridge.admitted(task))
            self.assertFalse(bridge.issue(task, "c" * 64, "d" * 64))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone(), (0,))
        callbacks = runner.Runner((task,), bridge)
        self.assertIs(callbacks._trusted(task), task)
        self.assertIsNone(callbacks._trusted(replace(task, challenge_sha256="e" * 64)))

    def test_isolated_profile_checks_bytes_but_not_the_challenge_answer(self):
        task = self.pilot()
        for data, expected in ((sha(self.challenge).encode("ascii"), c.Review("PASS")),
                               (b"incorrect", c.Review("PASS")),
                               (b"bad\0", c.Review("FAIL", "CHECK_FAILED"))):
            with self.subTest(data_length=len(data)):
                files = {"watcher/result.txt": data}
                submission = c.Submission(task, c.snapshot_digest(files), files)
                frame = runner._payload(task, submission)
                self.assertEqual(runner._check(frame, 5), expected)

    def test_comparable_foreign_observation_never_authorizes_a_lane(self):
        lane = receiver_host.Lane("3", "window", "Chat", "Dot Sandbox 3")
        valid = transport.Snapshot(lane, "fixture", False, "", False, None)
        self.assertTrue(transport._snapshot(valid))
        driver = Mock(spec_set=["observe", "paste", "press_return"])
        for edit in (dict(dot="4"), dict(plugin="Dot Sandbox 30")):
            other = replace(valid, lane=replace(lane, **edit))
            self.assertEqual(other, replace(other, lane=replace(other.lane)))
            self.assertNotEqual(other, valid)
            self.assertFalse(transport._snapshot(other))
            with self.assertRaises(ValueError):
                transport.Transport(driver, other.lane, other.pin)
            driver.observe.return_value = other
            port = transport.Transport(driver, lane, valid.pin)
            self.assertFalse(receiver_host._ready(port.readiness(lane), lane))
        for edit in (dict(busy=0), dict(has_draft=0), dict(pin=None),
                     dict(lane=replace(lane, dot=3)),
                     dict(row=transport.Row(True, "id", "user", "text"))):
            malformed = replace(valid, **edit)
            self.assertNotEqual(malformed, valid)
            self.assertFalse(transport._snapshot(malformed))
            driver.observe.return_value = malformed
            port = transport.Transport(driver, lane, valid.pin)
            self.assertFalse(receiver_host._ready(port.readiness(lane), lane))
        driver.paste.assert_not_called()
        driver.press_return.assert_not_called()
