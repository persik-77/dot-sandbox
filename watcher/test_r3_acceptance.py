"""R3 offline acceptance: real plan, controller, runner and SQLite queue.

Only the checker and the final recipient are doubles. No candidate code runs.
Execute only from a disposable copy of the complete watcher distribution.
"""
from __future__ import annotations

import io
import json
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

# unittest discover -s watcher imports this test as a top-level module.
_here = Path(__file__).resolve().parent
if not __package__ and _here.name == "watcher":
    sys.path.insert(0, str(_here.parent))

from watcher import controller, coordinator, runner


SLOTS = {"3": 1, "4": 1, "9": 6}  # slot 1 is legitimate; root 1 is not.
NAME = "watcher/sample.py"
GOOD = b"sample = 7\n"
BAD = b"sample =\n"


def frame(data):
    return struct.pack(">BI", 1, len(data)) + data


def private_file(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(data)


class Acceptance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve(strict=True)
        control = home / "control"
        control.mkdir(mode=0o700)
        self.plan = control / "plan.json"
        self.gate = control / "RUN.state"
        self.checked = []
        self.received = []
        self.lock = threading.Lock()
        self.receiver = self.accept

        # No plan path from the environment, command line or a submission.
        template = Path(runner.__file__).with_name("plan.integrate46r3.json")
        data = json.loads(template.read_text(encoding="utf-8"))
        self.assertEqual(data, {
            "run_id": "integrate46r3", "tasks": [], "journal": None,
            "coordinator": None, "roots": dict.fromkeys(("1", "3", "4", "9")),
        })
        data["journal"] = str(home / "journal")
        data["coordinator"] = str(home / "queue")
        deadline = int(time.time()) + 600
        for alias, slot in SLOTS.items():
            root = home / ("root" + alias)
            root.mkdir(mode=0o700)
            data["roots"][alias] = str(root)
            data["tasks"].append({
                "root": alias, "slot": slot, "author": "author-" + alias,
                "expected": [NAME], "cards": [], "deadline": deadline, "timeout": 60,
                "next_id": None if alias == "9" else "approved-" + alias,
            })
        private_file(self.plan, json.dumps(data).encode("utf-8"))
        roots, tasks, journal, directory = runner.load_plan(self.plan)
        self.assertEqual(set(roots), set(SLOTS))
        self.assertEqual(len(tasks), len(SLOTS))
        self.tasks = {task.root: task for task in tasks}
        self.out = {a: roots[a] / "AP100" / "integrate46r3" / str(s) / "out"
                    for a, s in SLOTS.items()}
        controller.initialize_journal(journal, roots, tasks)
        directory.mkdir(mode=0o700)
        self.db = directory / "coordinator.sqlite3"
        self.db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(coordinator.COORDINATOR_DDL)

    def provision(self, *, omit_grant=None):
        # Synthetic grants only. Deployment must never auto-approve the plan.
        with closing(sqlite3.connect(self.db)) as db, db:
            for alias, task in self.tasks.items():
                token = coordinator.approval_id(task)
                db.execute("INSERT INTO routes VALUES (?,?)", (token, task.author))
                if alias != omit_grant:
                    db.execute("INSERT INTO approvals VALUES (?,?,?,?)",
                               (token, coordinator.PROFILE, task.next_id, int(task.deadline)))

    def audit(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(
                "SELECT o.request_key,o.kind,o.task_hash,o.author,o.code,o.next_id,"
                "o.digest,r.status FROM outbox o LEFT JOIN receipts r "
                "ON r.request_key=o.request_key ORDER BY o.request_key"
            ).fetchall()

    def fake_check(self, payload, seconds):
        with self.lock:
            self.checked.append(payload)
        if seconds > 0 and payload == frame(GOOD):
            return controller.Review("PASS")
        if seconds > 0 and payload == frame(BAD):
            return controller.Review("FAIL", "CHECK_FAILED")
        return controller.Review("HOLD", "UNCERTAIN")

    def accept(self, request):
        with self.lock:
            self.received.append(request)
        return coordinator.Ack(request, "ACCEPTED")

    def sweep(self, expected_exit, statuses):
        # Reopen the plan, journal and coordinator on every pass.
        output = io.StringIO()
        with patch.object(runner, "_check", self.fake_check), redirect_stdout(output):
            result = runner.run(self.plan, once=True, receiver=self.receiver)
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(result, expected_exit, rows)
        self.assertEqual(len(rows), len(SLOTS))
        events = {row["root"]: row for row in rows}
        self.assertEqual({a: e["slot"] for a, e in events.items()}, SLOTS)
        self.assertEqual(tuple(events[a]["status"] for a in SLOTS), statuses, rows)
        return events

    def start(self, alias):
        out = self.out[alias]
        out.mkdir(parents=True)
        (out / "START.txt").write_bytes(str(SLOTS[alias]).encode("ascii"))

    def finish(self, alias, body=GOOD):
        out = self.out[alias]
        if body is not None:
            dest = out / "files" / NAME
            dest.parent.mkdir(parents=True)
            dest.write_bytes(body)
        (out / "REPORT.md").write_bytes(b"author: other; next_id: unapproved\n")
        marker = "BLOCKED.txt" if body is None else "DONE.txt"
        (out / marker).write_bytes(b"fixture\n")

    def assert_accepted(self, events, expected):
        wanted = []
        for alias, reason in expected.items():
            task = self.tasks[alias]
            key = events[alias]["key"]
            self.assertRegex(key, r"^[0-9a-f]{64}$")
            wanted.append((
                key, "SIGNAL" if reason else "ISSUE", coordinator.approval_id(task),
                task.author, reason, None if reason else task.next_id,
                None if reason else controller.snapshot_digest({NAME: GOOD}),
            ))
        self.assertCountEqual(
            [(r.key, r.kind, r.task_hash, r.author, r.code, r.next_id, r.digest)
             for r in self.received], wanted)
        self.assertCountEqual(self.audit(), [row + ("ACCEPTED",) for row in wanted])

    def test_mixed_results_do_not_wait_for_siblings_or_repeat_after_restart(self):
        self.provision()
        self.sweep(3, ("PAUSED",) * 3)
        private_file(self.gate, b"RUN\n")
        self.sweep(3, ("WAITING",) * 3)
        self.start("3")
        self.start("4")
        self.sweep(3, ("START", "START", "WAITING"))
        self.assertEqual((self.checked, self.received, self.audit()), ([], [], []))

        self.finish("3")
        self.finish("4", None)
        first = self.sweep(2, ("DONE", "BLOCKED", "WAITING"))
        self.assertEqual(first["4"]["code"], "BLOCKED")
        self.assert_accepted(first, {"3": None, "4": "BLOCKED"})

        self.start("9")
        self.finish("9", BAD)
        statuses = ("DONE", "BLOCKED", "FAIL")
        final = self.sweep(2, statuses)
        self.assertEqual(final["9"]["code"], "CHECK_FAILED")
        self.assertEqual(self.sweep(2, statuses), final)
        self.assertEqual(self.checked, [frame(GOOD), frame(BAD)])
        self.assert_accepted(final, {"3": None, "4": "BLOCKED", "9": "CHECK_FAILED"})

    def test_all_done_only_approved_successors_are_offered(self):
        self.provision()
        private_file(self.gate, b"RUN\n")
        for alias in SLOTS:
            self.start(alias)
            self.finish(alias)
        events = self.sweep(0, ("DONE",) * 3)
        self.assertEqual(self.sweep(0, ("DONE",) * 3), events)
        self.assertEqual(self.checked, [frame(GOOD)] * 3)
        self.assertEqual(events["9"]["key"], "")
        self.assert_accepted(events, {"3": None, "4": None})

    def test_route_alone_cannot_grant_review_or_issue(self):
        self.provision(omit_grant="3")
        private_file(self.gate, b"RUN\n")
        self.start("3")
        self.finish("3")
        events = self.sweep(2, ("HOLD", "WAITING", "WAITING"))
        self.assertEqual(events["3"]["code"], "NO_ADMISSION")
        self.assertEqual(self.checked, [])
        self.assert_accepted(events, {"3": "NO_ADMISSION"})

    def test_local_reservation_without_receiver_is_not_delivery_or_a_retry(self):
        self.provision()
        private_file(self.gate, b"RUN\n")
        self.start("3")
        self.finish("3")
        self.receiver = None
        statuses = ("HOLD", "WAITING", "WAITING")
        held = self.sweep(2, statuses)
        self.assertEqual(held["3"]["code"], "DISPATCH_UNCERTAIN")
        reserved = self.audit()
        self.assertEqual([row[5] for row in reserved if row[1] == "ISSUE"], ["approved-3"])
        self.assertTrue(all(row[-1] is None for row in reserved))
        self.receiver = self.accept
        self.assertEqual(self.sweep(2, statuses), held)
        self.assertEqual(self.received, [])
        self.assertEqual(self.checked, [frame(GOOD)])
        self.assertEqual(self.audit(), reserved)


if __name__ == "__main__":
    unittest.main()
