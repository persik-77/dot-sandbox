"""Two-stage Dot 3 data pilot; Autopilot owns the gate and R5 owns delivery.

Version 2 is provisioned offline exactly once. Only an explicit operator
launch can instantiate the fixed driver. Trusted injected fixtures retain the
legacy contract for compatibility. No retries or synthetic acknowledgments.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import struct
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from autopilot import db_migrations, task_journal, stage_attempts, action_reservations, task_ownership, stage_selector
from autopilot.action_reservations import audit_request
from autopilot.contracts import CheckStatus, State, canonical_json, digest, new_id

from . import config_live, controller, coordinator, receiver_host, runner
from .transport import Transport


# This profile schedules verification of two *data* answers. It is not a
# repository build and it never invents a source commit, patch or test run.
# A030 owns stage selection; A014/A015 own state and attempts. The single
# external action requires a committed A016 reservation AND the existing
# R5 journal / controller / transport fences, including after process loss.
_PROJECT = "pilot15h"
_DB = "pilot15h.sqlite3"
_RESULT = "watcher/result.txt"
_PLAN = (
    stage_selector.Stage("first", (), ("first.sha256",), 1, True),
    stage_selector.Stage("second", ("first",), ("second.sha256",), 1, True),
)


def _require(condition):
    if not condition:
        raise ValueError("pilot evidence unavailable")


def _millis():
    return time.time_ns() // 1_000_000


def _profile(cfg):
    _require(cfg.project == _PROJECT and set(cfg.roots) == {"3"}
             and cfg.lane.dot == "3" and cfg.lane.plugin == "Dot Sandbox 3"
             and len(cfg.tasks) == len(cfg.challenges) == 2
             and len(set(cfg.challenges)) == 2 and cfg.tasks[0].next_id
             and cfg.tasks[1].next_id is None)
    for slot, task in enumerate(cfg.tasks, 1):
        _require(task.project == _PROJECT and (task.root, task.slot) == ("3", slot)
                 and task.expected == (_RESULT,) and not task.cards
                 and runner._hex(task.challenge_sha256)
                 and task.challenge_sha256 == cfg.challenges[slot - 1])


def _input(cfg, task, *, clean=False):
    with controller._directory(cfg.roots["3"]) as root, \
            controller._child(root, "AP100") as ap, \
            controller._child(ap, _PROJECT) as project, \
            controller._child(project, str(task.slot)) as folder:
        raw, stamp = controller._file(folder, "challenge", 4096)
        instruction, guide = controller._file(folder, "TASK.md", 65536)
        _require(raw and instruction and hashlib.sha256(raw).hexdigest() == task.challenge_sha256)
        if clean:
            try:
                os.stat("out", dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                with controller._child(folder, "out") as out:
                    _require(not controller._names(out, 0))
        return raw, stamp, guide


def _seed(cfg, task):
    root = cfg.roots["3"]
    with controller._directory(root) as folder:
        inode = controller._inode(os.fstat(folder))
    return controller._seed(root, task, inode), inode


def _binding(cfg):
    # Private v2 config bytes commit to both tasks, route and pin. Bind the
    # provisioned databases and source files as well, not only their paths.
    _profile(cfg)
    return {
        "profile": "pilot15h-sha256-v1",
        "policy": [p.hex() for p in cfg.policy],
        "stores": [receiver_host._identity(path) for path in (
            cfg.lock_dir / _DB, cfg.receiver_db, cfg.coordinator / "coordinator.sqlite3")],
        "stages": [asdict(stage) for stage in _PLAN],
        "sources": [(_seed(cfg, task)[0], *_input(cfg, task)[1:]) for task in cfg.tasks],
    }


@contextmanager
def _connect(cfg):
    path = cfg.lock_dir / _DB
    identity = receiver_host._identity(path)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        try:
            sidecar.lstat()
        except FileNotFoundError:
            continue
        receiver_host._identity(sidecar)
    # mode=rw is deliberate: opening a missing state file must never reset it.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.25,
                                 isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        _require(db.execute("PRAGMA trusted_schema").fetchone() == (0,))
        db_migrations._require_safe_connection(db)
        _require(receiver_host._identity(path) == identity)
        yield db
        _require(receiver_host._identity(path) == identity)


def _audit_cycle(db, cfg, task_id):
    """Match complete pilot checkpoints, not unrelated events in the same DB.

    A014 owns the state graph. The pilot also owns the order and exact
    bindings of its extension events. Never promote a partial checkpoint
    to permission to observe, acknowledge or check another answer.
    """
    state, created, updated = db.execute(
        "SELECT state,created_ms,updated_ms FROM tasks WHERE task_id=?", (task_id,)
    ).fetchone()
    history = task_journal.history(db, task_id)
    _require(history and history[-1].at_ms <= _millis()
             and all(a.at_ms <= b.at_ms for a, b in zip(history, history[1:])))
    events = iter(history)
    changed = created

    def take(kind):
        event = next(events, None)
        _require(event is not None and event.kind == kind)
        return event

    def move(target):
        nonlocal changed
        event = take("STATE_CHANGED")
        _require(event.payload["to"] == target)
        changed = event.at_ms
        return changed

    def opening(stage, status):
        prepared = move("PREPARING")
        attempt = _attempt(db, task_id, stage, status)
        started, ended = db.execute(
            "SELECT started_ms,ended_ms FROM attempts WHERE attempt_id=?", (attempt,)
        ).fetchone()
        opened = take("ATTEMPT_OPENED")
        _require(opened.payload == {"attempt_id": attempt}
                 and prepared <= started <= opened.at_ms)
        move("RUNNING")
        return attempt, ended

    def checked(index, attempt, ended):
        verifying = move("VERIFYING")
        check = take("CHECKED")
        payload = check.payload
        _require(verifying <= ended <= check.at_ms
                 and runner._hex(payload.get("evidence_digest"))
                 and payload == {"attempt_id": attempt,
                                 "check_id": _PLAN[index].required_checks[0],
                                 "evidence_digest": payload["evidence_digest"]})
        answer = hashlib.sha256(cfg.tasks[index].challenge_sha256.encode("ascii")).hexdigest()
        _require(db.execute("SELECT name,digest,path FROM artifacts WHERE attempt_id=?",
                            (attempt,)).fetchall() == [("answer", answer, _RESULT)])

    _require(take("CREATED").at_ms == created)
    if state in ("CREATED", "FAILED"):
        if state == "FAILED":
            move("FAILED")
        for table in ("attempts", "requests", "artifacts"):
            _require(not db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone())
    else:
        status = {"RUNNING": "OPEN", "NEEDS_INPUT": "UNKNOWN", "COMPLETED": "SUCCEEDED"}
        _require(state in status)
        _require(db.execute("SELECT COUNT(*) FROM attempts").fetchone() == (2,))
        _require(db.execute("SELECT COUNT(*) FROM artifacts").fetchone()
                 == (2 if state == "COMPLETED" else 1,))
        move("ANALYZING")
        move("PLANNING")
        checked(0, *opening(_PLAN[0], "SUCCEEDED"))
        attempt, ended = opening(_PLAN[1], status[state])
        [(request_id,)] = db.execute("SELECT request_id FROM requests").fetchall()
        row = audit_request(db, request_id)
        issued = take("ISSUE_RESERVED")
        _require(row["action"] == "ISSUE" and row["attempt_id"] == attempt
                 and changed <= row["created_ms"] <= issued.at_ms
                 and issued.payload == {"request_id": request_id, "input_digest": row["input_digest"]})
        last = issued.at_ms
        if row["status"] == "ACKNOWLEDGED":
            ack = take("ISSUE_CONFIRMED")
            _require(last <= row["updated_ms"] <= ack.at_ms
                     and ack.payload == {"request_id": request_id,
                                         "receipt_digest": row["result_digest"]})
            last = ack.at_ms
        if state == "COMPLETED":
            _require(row["status"] == "ACKNOWLEDGED")
            checked(1, attempt, ended)
            move("COMPLETED")
        elif state == "NEEDS_INPUT":
            stopped = move("NEEDS_INPUT")
            _require(last <= ended <= stopped)
    _require(next(events, None) is None and updated == changed)


def _validate(db, cfg):
    db_migrations._validate_v1(db)
    binding = _binding(cfg)
    task_id = digest(binding)
    _require(db.execute("SELECT task_id,project,config_json FROM tasks").fetchall()
             == [(task_id, _PROJECT, canonical_json(binding))])
    _require(db.execute("SELECT task_id,stage_id,spec_json FROM stages ORDER BY stage_id")
             .fetchall() == [(task_id, s.stage_id, canonical_json(asdict(s))) for s in _PLAN])
    _audit_cycle(db, cfg, task_id)
    return task_id


def check_provision(cfg) -> bool:
    """Check schema, journal and plan identity; no approval or UI access."""
    try:
        with _connect(cfg) as db:
            db.execute("BEGIN")
            _validate(db, cfg)
        return True
    except Exception:
        return False


def _cold(cfg, *, grants):
    _profile(cfg)
    try:
        cfg.gate.lstat()
    except FileNotFoundError:
        pass
    else:
        _require(receiver_host._identity(cfg.gate, config=True)
                 and runner._control_bytes(cfg.gate, 16) == b"PAUSE\n")
    for task in cfg.tasks:
        _input(cfg, task, clean=True)
        with controller._locked(cfg.journal, task, _seed(cfg, task)[0]) as log:
            _require(log.state == controller._State())
    host = receiver_host.ReceiverHost(cfg.receiver_config, cfg.receiver_db, None)
    bridge = coordinator.SQLiteCoordinator(cfg.coordinator, receiver=host)
    route = host._routes[coordinator.approval_id(cfg.tasks[0])]
    with host._db(write=False) as registry:
        _require(not registry.execute("SELECT 1 FROM intents LIMIT 1").fetchone())
    with bridge._db() as db:
        _require(not any(db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()
                         for table in ("outbox", "issue_windows", "receipts")))
        for table in ("routes", "approvals"):
            expected = 2 if grants else 0
            _require(db.execute("SELECT COUNT(*) FROM " + table).fetchone() == (expected,))
        if grants:
            for task in cfg.tasks:
                # The two grants are provisioned with the exact operator expiry.
                _require(bridge._approval(db, task, coordinator.approval_id(task)) == route.expires)
    _require(route.folder == "AP100/pilot15h/2" and route.lane == cfg.lane
             and route.expires > time.time())


def provision(cfg) -> None:
    """Once only, inside the operator's separate offline provisioning step."""
    _cold(cfg, grants=False)
    with controller._directory(cfg.lock_dir) as folder:
        controller._private(os.fstat(folder), directory=True)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                os.stat(_DB + suffix, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ValueError("preexisting Autopilot sidecar")
        controller._create(folder, _DB, b"")
        os.fsync(folder)
        with _connect(cfg) as db:
            db_migrations.migrate(db)
            binding = _binding(cfg)
            task_id = digest(binding)
            task_journal.create_task(db, task_id, _PROJECT, binding, _millis())
            with task_journal.transaction(db):
                db.executemany("INSERT INTO stages VALUES(?,?,?)",
                               [(task_id, s.stage_id, canonical_json(asdict(s))) for s in _PLAN])
            _validate(db, cfg)
        os.fsync(folder)


def _pristine(cfg):
    """Cold state and empty Autopilot ledger must describe the same series."""
    _cold(cfg, grants=True)
    with _connect(cfg) as db:
        db.execute("BEGIN")
        task_id = _validate(db, cfg)
        _require(db.execute("SELECT state,version FROM tasks").fetchall()
                 == [(State.CREATED.value, 0)] and len(task_journal.history(db, task_id)) == 1)
        for table in ("attempts", "requests", "artifacts", "decisions", "owners"):
            _require(not db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone())


def preflight(path: Path) -> bool:
    """Pristine series only, no RUN, reservations, driver or transport."""
    try:
        cfg = config_live.load_config(path)
        controls = (path, cfg.receiver_config)
        identities = tuple(receiver_host._identity(p, config=True) for p in controls)
        _pristine(cfg)
        probe, _ = _sealed(b"pilot15h")
        # This is not a review, approval or driver check. Fail before manual
        # assignment if the trusted isolated checker cannot run on this host.
        frame = struct.pack(">BI", runner._KINDS[".txt"], len(probe)) + probe
        check = runner._check(frame, runner.WALL_SECONDS)
        _require(type(check) is controller.Review and check == controller.Review("PASS"))
        # The worker may block. Unchanged config bytes alone say nothing about
        # expiry, revocation, activation or new state while it was running.
        # Revalidate once, never retry the worker or reuse a previous result.
        _require(config_live.load_config(path) == cfg)
        _pristine(cfg)
        return (config_live.load_config(path) == cfg
                and tuple(receiver_host._identity(p, config=True) for p in controls) == identities)
    except Exception:
        return False


@contextmanager
def _mutation(cfg):
    # Fencing here covers local state changes only. The distinct, process-wide
    # lane lease remains held across external operations, including timeouts.
    with _connect(cfg) as db, task_journal.transaction(db):
        task_id = _validate(db, cfg)
        fence = task_ownership.claim(db, task_id, new_id(), "dot3", _PROJECT, _millis(), 30000)
        yield db, fence
        _audit_cycle(db, cfg, task_id)
        _require(digest(_binding(cfg)) == task_id)
        task_ownership.release(db, fence, _millis())


def _move(db, fence, target, **facts):
    version, = db.execute("SELECT version FROM tasks WHERE task_id=?", (fence.task_id,)).fetchone()
    task_journal.transition_locked(db, fence, version, target, facts, _millis())


def _sealed(body):
    """Stop writers to our detached verification object, NOT the external out/.

    Require a kernel-enforced read-only seal before checking any evidence.
    A declared DONE, a file mode, or a quiet directory is not this proof.
    """
    fd = os.memfd_create("pilot15h", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        _require(os.write(fd, body) == len(body))
        mask = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, mask)
        seals = fcntl.fcntl(fd, fcntl.F_GET_SEALS)
        _require(seals & mask == mask)
        frozen = os.pread(fd, len(body) + 1, 0)
        _require(frozen == body)
        return frozen, seals
    finally:
        os.close(fd)


@dataclass(frozen=True)
class _Evidence:
    key: str
    seal: str
    snapshot: str
    artifact: str
    seals: int

    @property
    def stopped(self):
        return bool(self.seals & fcntl.F_SEAL_WRITE)

    @property
    def frozen(self):
        mask = fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL
        return self.seals & mask == mask


def _evidence(cfg, task):
    seed, inode = _seed(cfg, task)
    sample = controller._scan(cfg.roots["3"], task, inode)
    _require(sample.marker == "DONE" and sample.submission is not None)
    files = sample.submission.files
    _require(tuple(files) == (_RESULT,) and len(files[_RESULT]) == 64)
    body, seals = _sealed(files[_RESULT])
    raw = _input(cfg, task)[0]
    _require(body == hashlib.sha256(raw).hexdigest().encode("ascii")
             and body == task.challenge_sha256.encode("ascii")
             and controller.snapshot_digest({_RESULT: body}) == sample.submission.digest)
    key = controller._sha(controller._json([seed, sample.seal, "dispatch"]))
    return _Evidence(key, sample.seal, sample.submission.digest,
                     hashlib.sha256(body).hexdigest(), seals)


def _start(db, fence, stage, previous, allowed):
    task_id = fence.task_id
    _require(allowed is True and not stage_attempts.attempt_history(db, task_id, stage.stage_id))
    state = State(db.execute("SELECT state FROM tasks").fetchone()[0])
    decision = stage_selector.next_stage(_PLAN, {"first": previous, "second": None},
                                state=state, approved_for=stage.stage_id)
    _require(decision.action is stage_selector.Action.START and decision.stage_id == stage.stage_id
             and decision.number == 1)
    approval = dict(approval_required=stage.approval_required, approved=allowed)
    _move(db, fence, State.PREPARING, next_stage_ready=decision.action is stage_selector.Action.START,
          **approval)
    binding = {"task_id": task_id, "stage_id": stage.stage_id}
    attempt = stage_attempts.begin_attempt(db, task_id, stage.stage_id, binding, _millis())
    task_journal.append_event(db, task_id, "ATTEMPT_OPENED", {"attempt_id": attempt}, _millis())
    _move(db, fence, State.RUNNING, **approval)
    return attempt


def _attempt(db, task_id, stage, status):
    row, = stage_attempts.attempt_history(db, task_id, stage.stage_id)
    attempt = row["attempt_id"]
    _require(row["number"] == 1 and row["status"] == status
             and row["binding_json"] == canonical_json({
                 "task_id": task_id, "stage_id": stage.stage_id, "attempt_id": attempt})
             and (row["ended_ms"] is None) == (status == "OPEN"))
    return attempt


def _finish(db, fence, stage, evidence):
    task_id = fence.task_id
    attempt = _attempt(db, task_id, stage, "OPEN")
    _move(db, fence, State.VERIFYING, writers_stopped=evidence.stopped, frozen=evidence.frozen)
    stage_attempts.finish_attempt(db, attempt, "SUCCEEDED", _millis())
    db.execute("INSERT INTO artifacts VALUES(?,?,?,?)",
               (attempt, "answer", evidence.artifact, _RESULT))
    task_journal.append_event(db, task_id, "CHECKED", {
        "attempt_id": attempt, "evidence_digest": digest(asdict(evidence)),
        "check_id": stage.required_checks[0],
    }, _millis())


def _verified(db, task_id, stage, evidence):
    attempt = _attempt(db, task_id, stage, "SUCCEEDED")
    artifact = db.execute("SELECT name,digest,path FROM artifacts WHERE attempt_id=?",
                          (attempt,)).fetchall()
    checked = [e.payload for e in task_journal.history(db, task_id)
               if e.kind == "CHECKED" and e.payload.get("attempt_id") == attempt]
    current = (artifact == [("answer", evidence.artifact, _RESULT)] and
               checked == [{"attempt_id": attempt, "evidence_digest": digest(asdict(evidence)),
                            "check_id": stage.required_checks[0]}])
    _require(current)
    return stage_selector.Attempt(stage.stage_id, attempt, 1, "SUCCEEDED", current,
                        ((stage.required_checks[0], CheckStatus.PASSED),))


def _intent(task_id, first, attempt):
    # The R5 receiver's exact ISSUE key commits to the series and first seal.
    return digest([task_id, attempt, "ISSUE", first.key, first.snapshot])


def _request(db, task_id, first, *, completed=False):
    _verified(db, task_id, _PLAN[0], first)
    attempt = _attempt(db, task_id, _PLAN[1], "SUCCEEDED" if completed else "OPEN")
    request_id, = db.execute("SELECT request_id FROM requests").fetchone()
    _require(db.execute("SELECT COUNT(*) FROM requests").fetchone() == (1,))
    row = action_reservations.lookup(db, request_id)
    _require(row["action"] == "ISSUE" and row["attempt_id"] == attempt
             and row["input_digest"] == _intent(task_id, first, attempt))
    journal = task_journal.history(db, task_id)
    reserved = [event.payload for event in journal if event.kind == "ISSUE_RESERVED"]
    confirmed = [event.payload for event in journal if event.kind == "ISSUE_CONFIRMED"]
    _require(reserved == [{"request_id": request_id, "input_digest": row["input_digest"]}])
    if row["status"] == "INTENT":
        _require(not confirmed and row["result_digest"] is None)
    else:
        _require(row["status"] == "ACKNOWLEDGED" and runner._hex(row["result_digest"])
                 and confirmed == [{"request_id": request_id,
                                    "receipt_digest": row["result_digest"]}])
    return row


class _Pilot:
    """The service checks immutable answers only; the operator starts task 1."""

    def __init__(self, cfg, bridge, callbacks):
        self.cfg, self.bridge, self.callbacks = cfg, bridge, callbacks
        self.fresh = self.ack = self.final_review = None
        with _connect(cfg) as db:
            db.execute("BEGIN")
            self.task_id = _validate(db, cfg)

    def review(self, submission):
        started = time.monotonic()
        task = submission.task
        if task not in self.cfg.tasks:
            return controller.Review("HOLD", "NO_ADMISSION")
        if (set(submission.files) != {_RESULT}
                or submission.files[_RESULT] != task.challenge_sha256.encode("ascii")):
            return controller.Review("FAIL", "CHECK_FAILED")
        # No syntax-only PASS can start the next stage. Conversely, an exact
        # hash does not waive the existing isolated R5 check or either grant.
        result = self.callbacks.review(submission)
        if result != controller.Review("PASS"):
            return result
        evidence = _evidence(self.cfg, task)
        _require(evidence.snapshot == submission.digest)
        if task == self.cfg.tasks[1]:
            # Controller still has to recheck the full seal, the START budget
            # and PAUSE, then durably close this review. A local checker PASS
            # is not permission to commit Autopilot COMPLETED before that.
            _require(self.ack is not None and self.final_review is None
                     and submission.remaining is not None and not self.callbacks._paused())
            self.final_review = evidence, started + min(task.timeout, submission.remaining)
            return result
        with _mutation(self.cfg) as (db, fence):
            _require(fence.task_id == self.task_id and not self.callbacks._paused())
            request_id = self._first(db, fence, evidence)
        # Publish the single permission only *after* COMMIT. It is never
        # reconstructed on restart; only observation of PENDING is allowed.
        self.fresh = request_id
        return result

    def _first(self, db, fence, evidence):
        first, second = self.cfg.tasks
        _input(self.cfg, second, clean=True)
        _require(db.execute("SELECT state,version FROM tasks").fetchall()
                 == [(State.CREATED.value, 0)])
        _require(not db.execute("SELECT 1 FROM attempts LIMIT 1").fetchone()
                 and not db.execute("SELECT 1 FROM requests LIMIT 1").fetchone())
        _move(db, fence, State.ANALYZING)
        _move(db, fence, State.PLANNING)
        _start(db, fence, _PLAN[0], None, self.bridge.admitted(first))
        _finish(db, fence, _PLAN[0], evidence)
        previous = _verified(db, self.task_id, _PLAN[0], evidence)
        attempt = _start(db, fence, _PLAN[1], previous, self.bridge.admitted(second))
        commitment = _intent(self.task_id, evidence, attempt)
        request_id, fresh = action_reservations.reserve(db, attempt, "ISSUE", commitment, _millis())
        _require(fresh is True)
        task_journal.append_event(db, self.task_id, "ISSUE_RESERVED", {
            "request_id": request_id, "input_digest": commitment,
        }, _millis())
        return request_id

    def permit(self, request, *, issue):
        """Check A016 again at the actual port. No write-capable recovery."""
        _require(self.cfg.tasks[0].next_id == request.next_id and request.kind == "ISSUE"
                 and request.task_hash == coordinator.approval_id(self.cfg.tasks[0]))
        if issue:
            _input(self.cfg, self.cfg.tasks[1], clean=True)
        first = _evidence(self.cfg, self.cfg.tasks[0])
        _require((request.key, request.digest) == (first.key, first.snapshot))
        with _connect(self.cfg) as db:
            db.execute("BEGIN")
            _require(_validate(db, self.cfg) == self.task_id
                     and db.execute("SELECT state FROM tasks").fetchone() == ("RUNNING",))
            row = _request(db, self.task_id, first)
            _require(row["status"] == "INTENT" and row["result_digest"] is None
                     and (not issue or row["request_id"] == self.fresh))

    def accepted(self, key, receipt):
        first = _evidence(self.cfg, self.cfg.tasks[0])
        _require(first.key == key and runner._hex(receipt))
        with _connect(self.cfg) as db:
            db.execute("BEGIN")
            _require(_validate(db, self.cfg) == self.task_id)
            state, = db.execute("SELECT state FROM tasks").fetchone()
            _require(state in ("RUNNING", "COMPLETED"))
            row = _request(db, self.task_id, first, completed=state == "COMPLETED")
        if row["status"] == "INTENT":
            _require(state == "RUNNING" and row["result_digest"] is None)
            # A crash can leave R5 DONE and an accepted receipt before A016
            # committed its ACK. Read that exact proof again under the queue
            # writer lock. No UI call or new permission on this recovery path.
            task, second = self.cfg.tasks
            token = coordinator.approval_id(second)
            with self.bridge._db(write=True) as queue, _mutation(self.cfg) as (db, fence):
                _require(fence.task_id == self.task_id and not self.callbacks._paused()
                         and _request(db, self.task_id, first) == row
                         and self.bridge._approval(queue, second, token) is not None
                         and _accepted_locked(queue, self.bridge, self.bridge._receiver,
                                              task, key, first.snapshot) == receipt)
                action_reservations.acknowledge(db, row["request_id"], row["input_digest"], receipt, _millis())
                task_journal.append_event(db, self.task_id, "ISSUE_CONFIRMED", {
                    "request_id": row["request_id"], "receipt_digest": receipt,
                }, _millis())
                _require(not self.callbacks._paused()
                         and self.bridge._approval(queue, second, token) is not None)
        else:
            _require(row["status"] == "ACKNOWLEDGED" and row["result_digest"] == receipt)
        if state == "RUNNING":
            _require(not self.callbacks._paused() and self.bridge.admitted(self.cfg.tasks[1]))
        self.ack = receipt
        self.fresh = None

    def _second(self, db, fence, evidence):
        first, second = self.cfg.tasks
        previous = _evidence(self.cfg, first)
        row = _request(db, self.task_id, previous)
        _require(row["status"] == "ACKNOWLEDGED" and self.ack == row["result_digest"]
                 and self.ack == _accepted(self.bridge, self.bridge._receiver, first,
                                            previous.key, previous.snapshot))
        _finish(db, fence, _PLAN[1], evidence)
        # Re-open both sources and exact manifests, re-seal and independently
        # recompute the two answers. No result or status comes from REPORT.
        replay = tuple(_evidence(self.cfg, t) for t in (first, second))
        verified = {s.stage_id: _verified(db, self.task_id, s, e)
                    for s, e in zip(_PLAN, replay, strict=True)}
        decision = stage_selector.next_stage(_PLAN, verified, state=State.VERIFYING)
        _require(decision.action is stage_selector.Action.ALL_VERIFIED)
        checks = tuple(c for stage in _PLAN for c in stage.required_checks)
        results = dict(pair for a in verified.values() for pair in a.results)
        current = digest(_binding(self.cfg)) == self.task_id
        _move(db, fence, State.COMPLETED,
              approval_required=_PLAN[1].approval_required, approved=self.bridge.admitted(second),
              # This fixed data pilot has independent machine checks, not a
              # human-review stage. Never manufacture a reviewed decision.
              cancelled=self.callbacks._paused(), review_required=False,
              writers_stopped=all(e.stopped for e in replay), frozen=all(e.frozen for e in replay),
              binding_current=current and all(a.binding_current for a in verified.values()),
              source_unchanged=current, protected_unchanged=current,
              scope_valid=all(t.expected == (_RESULT,) and not t.cards for t in (first, second)),
              suite_valid=set(results) == set(checks), replay_passed=replay == (previous, evidence),
              artifacts_valid=db.execute("SELECT COUNT(*) FROM artifacts").fetchone() == (2,),
              all_stages_done=decision.action is stage_selector.Action.ALL_VERIFIED,
              required_checks=checks, results=results)

    def complete(self):
        # Consume only the fresh check from this tick. After a crash, journal
        # DONE alone cannot recreate it: only an existing COMPLETED is audited.
        pending, self.final_review = self.final_review, None
        if pending is not None:
            evidence, cutoff = pending
            task = self.cfg.tasks[1]
            seed, _ = _seed(self.cfg, task)
            with controller._locked(self.cfg.journal, task, seed) as log:
                _require(log.state.phase == "DONE" and log.state.seal == evidence.seal
                         and log.state.first is not None)
                with _mutation(self.cfg) as (db, fence):
                    _require(fence.task_id == self.task_id and not self.callbacks._paused()
                             and time.monotonic() < cutoff)
                    self._second(db, fence, evidence)
                    _require(self.bridge.admitted(task) and not self.callbacks._paused()
                             and log.state.first <= time.time() < min(
                                 task.deadline, log.state.first + task.timeout)
                             and time.monotonic() < cutoff)
        with _connect(self.cfg) as db:
            db.execute("BEGIN")
            _require(_validate(db, self.cfg) == self.task_id
                     and db.execute("SELECT state FROM tasks").fetchone() == ("COMPLETED",))
            first, second = (_evidence(self.cfg, t) for t in self.cfg.tasks)
            row = _request(db, self.task_id, first, completed=True)
            _require(row["status"] == "ACKNOWLEDGED" and row["result_digest"] == self.ack
                     and self.ack == _accepted(self.bridge, self.bridge._receiver,
                                               self.cfg.tasks[0], first.key, first.snapshot))
            _verified(db, self.task_id, _PLAN[1], second)

    def stop(self):
        # A terminal refusal is not permission to repair or to re-book. Keep
        # unresolved reservations intact for manual reconciliation.
        with _connect(self.cfg) as db:
            db.execute("BEGIN")
            _require(_validate(db, self.cfg) == self.task_id)
            state, = db.execute("SELECT state FROM tasks").fetchone()
        if state not in ("CREATED", "RUNNING"):
            return
        with _mutation(self.cfg) as (db, fence):
            _require(fence.task_id == self.task_id
                     and db.execute("SELECT state FROM tasks").fetchone() == (state,))
            if state == "RUNNING":
                attempt = _attempt(db, self.task_id, _PLAN[1], "OPEN")
                stage_attempts.finish_attempt(db, attempt, "UNKNOWN", _millis())
                _move(db, fence, State.NEEDS_INPUT)
            elif state == "CREATED":
                _move(db, fence, State.FAILED)


class _Busy(Exception):
    pass


def _check_lock(path, fd):
    held = os.fstat(fd)
    if (not stat.S_ISREG(held.st_mode) or held.st_uid != os.geteuid()
            or stat.S_IMODE(held.st_mode) != 0o600 or held.st_nlink != 1
            or not os.path.samestat(held, path.lstat())):
        raise ValueError("unsafe lane lock")


@contextmanager
def _lane_lock(directory: Path):
    # All processes for this lane must use the same private lock directory,
    # even with different receiver DBs. Never unlink or truncate a lock file.
    path = directory / "dot3.lock"
    with controller._directory(directory) as parent:
        info = os.fstat(parent)
        if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
                or not os.path.samestat(info, directory.lstat())):
            raise ValueError("unsafe lock directory")
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, 0o600, dir_fd=parent)
        try:
            _check_lock(path, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise _Busy from exc
            _check_lock(path, fd)
            yield path, fd
        finally:
            # No LOCK_UN: a timed-out R5 worker can still own a duplicate.
            os.close(fd)


class _LeasedPort:
    """Keep the lane locked until even an over-budget port call has returned."""

    def __init__(self, fd, port):
        self._fd = fd
        self._port = port
        self.issuing = threading.Event()
        self.pilot = None
        self._guard = threading.Lock()

    def close(self):
        with self._guard:
            self._fd = -1  # stop a late worker before the caller closes its fd

    def _invoke(self, operation, *args, issuing=False):
        with self._guard:
            fd = os.dup(self._fd)
        try:
            if issuing:
                # The dispatch guard checks the second grant before entering
                # the port AND when the driver asks allowed() at each action.
                self.issuing.set()
                call = coordinator._OFFER.get()
                if call is None or call.allowed() is not True:
                    raise ValueError("inactive issue")
            return operation(*args)
        finally:
            if issuing:
                self.issuing.clear()
            os.close(fd)

    def readiness(self, lane):
        return self._invoke(self._port.readiness, lane, issuing=True)

    def send(self, lane, text):
        return self._invoke(self._port.send, lane, text, issuing=True)

    def confirm(self, request, lane, text, message_id):
        if self.pilot is not None:
            self.pilot.permit(request, issue=False)
        return self._invoke(self._port.confirm, request, lane, text, message_id)


def _accepted(bridge, host, task, key, expected=None):
    """DONE alone cannot authorize slot 2 after loss/replacement of either DB.

    Match the complete immutable ISSUE and the receiver's R5 binding, including
    both DB identities, configuration bytes, digest and original time window.
    This is an audit of a past ACK, NOT a new approval or an attempt to deliver.
    """
    with bridge._db() as db:
        return _accepted_locked(db, bridge, host, task, key, expected)


def _accepted_locked(db, bridge, host, task, key, expected):
    token = coordinator.approval_id(task)
    row = db.execute(
        "SELECT o.digest,w.opened,w.started,w.deadline,w.cutoff FROM outbox o "
        "JOIN receipts r USING(request_key) JOIN issue_windows w USING(request_key) "
        "WHERE o.request_key=? AND o.task_hash=? AND o.author=? AND o.next_id=? "
        "AND o.kind='ISSUE' AND o.code IS NULL AND r.status='ACCEPTED' AND w.revoked=0 "
        "AND typeof(o.created)='integer' AND o.created=CAST(w.opened AS INTEGER) "
        "AND typeof(r.created)='integer' AND r.created>=o.created AND r.created<w.deadline "
        "AND w.deadline<=w.grant_expires AND w.deadline<=? "
        "AND NOT EXISTS (SELECT 1 FROM outbox WHERE kind='SIGNAL' AND task_hash=?)",
        (key, token, task.author, task.next_id, task.deadline, token)
    ).fetchone()
    if (row is None or not runner._hex(row[0])
            or (expected is not None and row[0] != expected)):
        return None
    request = coordinator.Request(key, "ISSUE", token, task.author, None,
                                  task.next_id, row[0])
    source = bridge._source(coordinator._Window(*row[1:]))
    with host._db(write=False) as registry:
        proof = registry.execute(
            "SELECT message_id FROM intents WHERE request_key=? AND task_hash=? "
            "AND next_id=? AND digest=? AND binding=? AND state='CONFIRMED'",
            host._keys(request, source)
        ).fetchone()
    if proof is not None and coordinator._identifier(proof[0]):
        return digest([asdict(request), source, proof[0]])
    return None


def _session(path, cfg, lock_path, fd, port, once):
    policy_id = receiver_host._identity(path, config=True)
    first, second = cfg.tasks
    host = receiver_host.ReceiverHost(cfg.receiver_config, cfg.receiver_db, port)
    bridge = coordinator.SQLiteCoordinator(cfg.coordinator, receiver=host, successor=second)
    token = coordinator.approval_id(first)
    route = host._routes.get(token)
    if (config_live.load_config(path) != cfg or host._confirm_s is None
            or len(host._routes) != 1 or route is None or route.lane != cfg.lane
            or route.author != first.author or route.next_id != first.next_id
            or route.folder != f"AP100/{cfg.project}/{second.slot}"):
        raise ValueError("different receiver binding")

    def verify():
        _check_lock(lock_path, fd)
        host._verify()
        if receiver_host._identity(path, config=True) != policy_id:
            raise ValueError("policy changed")

    def paused():
        try:
            verify()
            receiver_host._identity(cfg.gate, config=True)
            if runner._control_bytes(cfg.gate, 16) != b"RUN\n":
                return True
            if port.issuing.is_set():
                if not bridge.admitted(second):
                    return True
                if port.pilot is not None:
                    offer = coordinator._OFFER.get()
                    if offer is None:
                        return True
                    port.pilot.permit(offer.request, issue=True)
            return False
        except (OSError, ValueError):
            return True

    callbacks = runner.Runner(cfg.tasks, bridge, paused=paused)
    pilot = None
    if cfg.project == _PROJECT:
        pilot = port.pilot = _Pilot(cfg, bridge, callbacks)
    # A single multi-task tick would also scan 2 after a failure or PENDING.
    # A one-task tick per stage keeps all journal fences and dispatch scopes.
    stages = [
        controller.Controller(cfg.roots, (task,), cfg.journal,
                              review=pilot.review if pilot else callbacks.review,
                              dispatch=callbacks.dispatch, notify=callbacks.notify,
                              max_workers=1)
        for task in cfg.tasks
    ]
    last = {}
    while True:
        verify()
        for stage in stages:
            if pilot:
                pilot.final_review = None
            event, = stage.tick(paused=paused)
            if event.status == "DONE":
                try:
                    if event.slot == first.slot:
                        expected = _evidence(cfg, first).snapshot if pilot else None
                        receipt = _accepted(bridge, host, first, event.key, expected)
                        _require(receipt)
                        if pilot:
                            pilot.accepted(event.key, receipt)
                    elif pilot:
                        pilot.complete()
                except Exception:
                    event = controller.Event(event.root, event.slot, "HOLD",
                                             "DISPATCH_UNCERTAIN", event.key)
            if last.get(event.slot) != event:
                print(json.dumps(asdict(event)), flush=True)
                last[event.slot] = event
            if event.status != "DONE":
                break
        else:
            return 0
        pending = event.status == "HOLD" and event.code == "DISPATCH_PENDING"
        if event.status in {"HOLD", "FAIL", "BLOCKED"} and not pending:
            if pilot:
                pilot.stop()
            return 2
        if once:
            return 2 if pending else 3
        # The next R5 tick may only reconcile one durable PENDING, never resend.
        time.sleep(min(0.5, cfg.timeout_ms / 4000) if pending else 0.5)


def run(config_path: Path, *, driver=None, once: bool = False, operator: bool = False) -> int:
    """0 both DONE; 2 HOLD/failure (including PENDING once); 3 incomplete/busy."""
    try:
        if (type(once) is not bool or type(operator) is not bool
                or operator != (driver is None)):
            return runner._hold()
        path = Path(config_path)
        cfg = config_live.load_config(path)
        first, second = cfg.tasks
        if (cfg.lane.dot != "3" or cfg.lane.plugin != "Dot Sandbox 3"
                or set(cfg.roots) != {"3"} or cfg.gate != path.with_name("RUN.state")
                or (first.root, first.slot, second.root, second.slot) != ("3", 1, "3", 2)
                or not first.next_id or second.next_id is not None or not cfg.pin):
            return runner._hold()
        if cfg.project == _PROJECT:
            _profile(cfg)
        elif operator or cfg.project != controller.PROJECT or cfg.challenges:
            return runner._hold()
        with _lane_lock(cfg.lock_dir) as (lock_path, fd):
            if operator:
                # A path alone never creates an active port. Fixed import;
                # no driver names, commands or capability flags from config.
                receiver_host._identity(cfg.gate, config=True)
                _require(runner._control_bytes(cfg.gate, 16) == b"RUN\n"
                         and check_provision(cfg))
                from .driver import Driver
                driver = Driver(cfg.lane, cfg.pin)
            transport = Transport(driver, cfg.lane, cfg.pin, timeout_ms=cfg.timeout_ms)
            port = _LeasedPort(fd, transport)
            try:
                return _session(path, cfg, lock_path, fd, port, once)
            finally:
                port.close()
    except _Busy:
        print(json.dumps(asdict(controller.Event("3", 1, "BUSY"))), flush=True)
        return 3
    except Exception:
        # Never log operator inputs, private paths, raw exceptions or chat text.
        return runner._hold()


if __name__ == "__main__":
    # The only operator CLI lives in watcher.launch.
    raise SystemExit(runner._hold())
