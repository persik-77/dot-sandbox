"""Offline release composition. No daemon, live adapter or implicit permission.

The CLI records an inert goal and controls the local queue. A dispatcher still
needs to be connected explicitly; accepting a goal is not proof of execution.
The optional public Bridge is not the direct executor. Neither an HTTP reply
nor a task's claimed state is a verification receipt.
"""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

import core
import policy
from autopilot import transitions, db_schema, db_migrations, task_journal, action_reservations, task_ownership, direct_config, state_location, goal_parser
from autopilot.contracts import (
    Binding, CheckStatus, ConflictError, ContractError, State, canonical_json, digest, new_id,
)

__all__ = ("ReleaseError", "command", "public_bridge", "validated_report", "review_attempt")

_ID = re.compile(r"[0-9a-f]{32}")
_CONTROLS = ("pause", "resume", "cancel")
_READ = ("inspect", "history", "report")
_PIN = "LOCAL_GOAL_PINNED"
# Extension names are private metadata too, even when they look like enum names.
_PUBLIC_EVENTS = frozenset({
    "CREATED", "STATE_CHANGED", "OWNER_RECONCILED", "ATTEMPT_OPENED", "ATTEMPT_CLOSED",
    "LOCAL_CONTROL_CLAIMED", "LOCAL_CONTROL_RELEASED", _PIN,
    "R46_BOOKED", "R46_HOLD", "R46_RECEIPT", "R46_SAMPLE", "CHAT_CHECK_STARTED",
    "STAGE_HANDOFF_INTENT", "STAGE_HANDOFF_ACKNOWLEDGED", "STAGE_HANDOFF_NEEDS_INPUT",
    "DIRECT_DOT_OFFER_RESERVED", "DIRECT_DOT_RECEIPT_VERIFIED",
    "PROJECT_PIN", "PROJECT_INTENT", "PROJECT_ACK", "PROJECT_EXPORTED", "PROJECT_FAILED", "PROJECT_HOLD",
    "PROJECT_RECOVERED",
})
_UNAVAILABLE = "Local task state is unavailable or inconsistent. Check status before retrying."


class ReleaseError(ValueError):
    """Only public, fixed diagnostics may cross the command boundary."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def public_bridge(*, token: str, backend):
    """Explicit local opt-in. The caller supplies any authorized test backend."""
    from bridge import create_bridge
    return create_bridge(token=token, backend=backend)


def _report_evidence(directory: Path, binding: Binding):
    """Revalidate a frozen export against an independently supplied binding.

    This is a read-only coordinator API, not a way to set a task to COMPLETED.
    Keep the evidence private; public callers receive only the first projection.
    """
    if type(binding) is not Binding or not isinstance(directory, Path):
        raise ReleaseError("invalid", "An export and its current binding are required.")
    try:
        from autopilot.verify46 import validate_export
        record = validate_export(directory, binding=binding)
        expected = {"task_id": binding.task_id, "stage_id": binding.stage_id,
                    "attempt_id": binding.attempt_id, "status": CheckStatus.PASSED.value}
        if type(record) is not dict or any(
                type(record.get(k)) is not str or record[k] != v for k, v in expected.items()):
            raise ValueError
        return expected, record
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
        raise ReleaseError("unavailable", "No current verified export.") from None


def validated_report(directory: Path, *, binding: Binding) -> dict:
    """Return a safe projection of an independently bound, revalidated export."""
    return _report_evidence(directory, binding)[0]


def _review_local_pin(db, tid, events=None):
    """Match the current goal to its registration, never to an export-supplied path."""
    if events is None:
        events = task_journal.history(db, tid)
    path = next(Path(file) for _, name, file in db.execute("PRAGMA database_list")
                if name == "main")
    local = path.is_absolute() and path == state_location.state_path(path.parent.parent)
    if not any(e.kind in (_PIN, "LOCAL_CONTROL_CLAIMED", "LOCAL_CONTROL_RELEASED") for e in events):
        # A local task interrupted before its first claim is not a generic
        # runtime task. A missing registration must not waive its own check.
        if local:
            raise ConflictError("missing local registration")
        return None
    if (not _ID.fullmatch(tid) or not local or len(path.parts) < 4
            or any(p.is_symlink() for p in path.parents)):
        raise ConflictError("invalid local goal store")
    _private_directory(path.parent.parent)
    _private_directory(path.parent)
    _private_file(path)
    _, question = _metadata(path.parent, _row(db, tid), events)
    if question is not None:
        raise ConflictError("unanswered local goal")
    return next(e.payload for e in events if e.kind == _PIN)


def _review_scope(row, binding, record, job, events, pin):
    prepared = json.loads(row["binding_json"])
    stage = json.loads(row["spec_json"])
    config = direct_config.validate_config(json.loads(row["config_json"]))
    # Recheck the same local registration under the final writer lock.
    local = [e.payload for e in events if e.kind == _PIN]
    if pin is not None or local or any(e.kind == "LOCAL_CONTROL_CLAIMED" for e in events):
        settings = digest({"project": row["project"], "config": config})
        if (pin is None or local != [pin] or pin["settings_digest"] != settings
                or prepared.get("goal_digest", pin["goal_digest"]) != pin["goal_digest"]):
            raise ConflictError("local goal or settings changed")
    # The minimal A015 preparation binds a stage and plan. More specific
    # pins, when present, are additional constraints, not advisory metadata.
    pins = {**record["binding"], "baseline_digest": binding.baseline}
    if (prepared.get("plan_digest") != binding.plan_digest
            or prepared.get("stage_digest") != digest(stage)
            or any(prepared[k] != v for k, v in pins.items() if k in prepared)):
        raise ConflictError("preparation changed")
    # Only paths derived by validate_export from the exact patch are evidence.
    # An A032 workspace may be broader than this A025 stage.
    changed = record["changed_paths"]
    if (config["mode"] == "Research" or type(changed) is not list or not changed
            or changed != sorted(set(changed)) or not set(changed) <= set(stage["allowed_paths"])
            or set(stage["required_checks"]) != set(record["required"])):
        raise ConflictError("export outside the stage")
    # A restarted verifier may count from one, but cannot claim more
    # remaining attempts than the durable stage and profile permit.
    metadata = record["metadata"]
    limit = min(stage["max_attempts"], job["limits"]["attempts_per_stage"])
    if (metadata["attempt_number"] > row["number"]
            or metadata["max_attempts"] - metadata["attempt_number"] > limit - row["number"]):
        raise ConflictError("verification attempt budget changed")


def _review_receipt(db, ref, binding, metadata, events):
    receipt = action_reservations.lookup(db, ref["request_id"])
    if (not receipt or receipt["action"] != "execute" or receipt["status"] != "ACKNOWLEDGED"
            or receipt["attempt_id"] != binding.attempt_id
            or receipt["input_digest"] != ref["input_digest"]
            or receipt["result_digest"] != binding.patch_digest):
        raise ConflictError("unrelated acknowledgment")
    phase = next(e for e in reversed(events) if e.kind == "STATE_CHANGED")
    # A stop can be journalled before its corresponding state transition.
    if any(e.kind == "R46_HOLD" and e.seq > phase.seq for e in events):
        raise ConflictError("pending hold")
    booked = next(e for e in reversed(events) if e.kind == "R46_BOOKED")
    ack = next(e for e in reversed(events) if e.kind == "R46_RECEIPT")
    if (not booked.seq < ack.seq < phase.seq or booked.payload["ref"] != ref
            or ack.payload != {**ref, "result_digest": binding.patch_digest}
            or metadata["workspace_bytes"] > booked.payload["ceiling"]["workspace_bytes"]):
        raise ConflictError("not the current reservation")
    # Recovery can re-enter VERIFYING with identical attempt and patch IDs.
    # Fail closed on a pre-recovery run or an ambiguous same-ms restart.
    started = metadata["verified_at_ms"] - metadata["elapsed_ms"]
    restarted = any(e.kind == "STATE_CHANGED" and e.payload["to"] == "VERIFYING"
                    and ack.seq < e.seq < phase.seq for e in events)
    if started < phase.at_ms or (restarted and started == phase.at_ms):
        raise ConflictError("stale verification")


def review_attempt(supervisor, directory: Path, *, binding: Binding, now_ms: int) -> dict:
    """Cross-check a private export against the current metered attempt.

    Only for a trusted offline coordinator supplying the independently current
    binding, approved directory and Unix millisecond clock. For this release
    profile the execution ACK pins SHA-256 of the exact patch bytes. This is
    not a dispatch or completion gate and cannot change state.
    """
    from autopilot.runtime46 import Supervisor
    if type(supervisor) is not Supervisor or type(binding) is not Binding:
        raise ReleaseError("invalid", "A current supervised attempt is required.")
    if not callable(getattr(supervisor, "inspect_locked", None)):
        raise ReleaseError("unavailable", "The matching supervised runtime is required.")
    try:
        job = supervisor.inspect(now_ms=now_ms)
        ref = job["reference"]
        if (job["state"] != "VERIFYING" or not job["acknowledged"] or not ref
                or now_ms >= job["deadline_ms"]
                or any(ref[k] != getattr(binding, k) for k in ("task_id", "stage_id", "attempt_id"))):
            raise ConflictError("not a current verified attempt")
        db, fence = supervisor.db, supervisor.fence
        pin = _review_local_pin(db, binding.task_id)
        # Keep the slow export read outside the writer lock. Rebuild the
        # complete ledger in the same transaction as the final receipt,
        # scope and bounded (16 KiB) private goal check.
        report, record = _report_evidence(directory, binding)
        verified = record["metadata"]["verified_at_ms"]
        with task_journal.transaction(db):
            if verified >= job["deadline_ms"] or supervisor.inspect_locked(now_ms=now_ms) != job:
                raise ConflictError("reservation changed or expired")
            task_ownership.assert_fence(db, fence, max(now_ms, verified))
            row = db.execute(
                "SELECT t.project, t.config_json, a.number, a.binding_json, s.spec_json "
                "FROM tasks t JOIN attempts a USING(task_id) "
                "JOIN stages s USING(task_id, stage_id) "
                "WHERE t.task_id=? AND a.stage_id=? AND a.attempt_id=? "
                "AND t.state='VERIFYING' AND t.version=? "
                "AND a.status='OPEN' AND a.ended_ms IS NULL",
                (binding.task_id, binding.stage_id, binding.attempt_id, supervisor.version),
            ).fetchone()
            if not row:
                raise ConflictError("stale attempt")
            events = task_journal.history(db, binding.task_id)
            _review_scope(row, binding, record, job, events, pin)
            _review_receipt(db, ref, binding, record["metadata"], events)
            if _review_local_pin(db, binding.task_id, events) != pin:
                raise ConflictError("local registration changed during verification")
        return report
    except ReleaseError:
        raise
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RecursionError, StopIteration):
        raise ReleaseError("conflict", "Export does not match the active verification.") from None


def _clock():
    return time.time_ns() // 1_000_000


def _private_directory(path: Path):
    # Reviews must not create directories, even if a path goes missing.
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe state directory")


def _private_file(path: Path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise ValueError("unsafe state file")


@contextmanager
def _database(root: Path):
    """Trust only a private owner-controlled root, never a project path."""
    path = state_location.state_path(root)
    if any(p.is_symlink() for p in path.parents):
        raise ValueError("aliased state")
    core.private(root)
    core.private(path.parent)
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            _private_file(path.with_name(path.name + suffix))
        except FileNotFoundError:
            pass
    # SQLite would otherwise create a file according to the host's umask.
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    _private_file(path)
    with closing(db_schema.connect(path)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db_migrations.migrate(db)
        yield db, path.parent


@contextmanager
def _owner(db, tid):
    """One generation per local operation; never evict a running coordinator."""
    with task_journal.transaction(db):
        now = _clock()
        fence = task_ownership.claim(db, tid, new_id(), "local:" + tid, "queue:" + tid, now, 60_000)
        task_journal.append_event(db, tid, "LOCAL_CONTROL_CLAIMED", {"generation": fence.generation}, now)
    try:
        yield fence
    finally:
        with task_journal.transaction(db):
            now = _clock()
            task_ownership.release(db, fence, now)
            task_journal.append_event(db, tid, "LOCAL_CONTROL_RELEASED", {"generation": fence.generation}, now)


def _start(db, directory, project, parsed, config, plan=None):
    tid = new_id()
    # stage_handoff consumes strict direct_config config. Keep text OUT of config and journal.
    # An interrupted registration without its pin cannot be dispatched.
    goals = core.private(directory / "goals")
    goal = goals / (tid + ".txt")
    fd = os.open(goal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(parsed.text.encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    task_journal.create_task(db, tid, project, config, _clock())
    with _owner(db, tid) as fence:
        if parsed.question is not None:
            task_journal.transition(db, fence, 0, State.NEEDS_INPUT, {}, _clock())
        with task_journal.transaction(db):
            now = _clock()
            task_ownership.assert_fence(db, fence, now)
            task_journal.append_event(db, tid, _PIN, {
                "goal_digest": parsed.goal_digest,
                "settings_digest": digest({"project": project, "config": config}),
            }, now)
        if plan is not None:
            from autopilot.project_runner import pin
            pin(db, directory, tid, plan, fence)
    return tid


def _metadata(directory, row, events):
    config = direct_config.validate_config(json.loads(row["config_json"]))
    if canonical_json(config) != row["config_json"]:
        raise ValueError("unexpected configuration")
    pins = [e.payload for e in events if e.kind == _PIN]
    if len(pins) != 1:
        raise ValueError("incomplete goal registration")
    goals = directory / "goals"
    _private_directory(goals)
    goal = core.bounded_read(goals / (row["task_id"] + ".txt"), 16_384,
                             owner=os.getuid(), private_file=True)
    parsed = goal_parser.parse_goal(goal.decode("utf-8"))
    if (parsed.text.encode("utf-8") != goal or pins[0] != {
            "goal_digest": parsed.goal_digest,
            "settings_digest": digest({"project": row["project"], "config": config}),
    }):
        raise ValueError("goal or settings changed")
    return config, parsed.question


def _summary(row):
    if (not _ID.fullmatch(row["task_id"]) or not core.NAME.fullmatch(row["project"])
            or type(row["version"]) is not int or row["version"] < 0):
        raise ValueError("invalid task")
    return dict(task_id=row["task_id"], project=row["project"],
                state=State(row["state"]).value, version=row["version"])


def _row(db, tid):
    row = db.execute("SELECT task_id, project, state, version, config_json "
                     "FROM tasks WHERE task_id=?", (tid,)).fetchone()
    if row is None:
        raise ReleaseError("not_found", "Task not found in this local state root.")
    return row


def _control(db, directory, tid, action, expected=None):
    from autopilot.runtime46 import control
    row = _row(db, tid)
    if expected is not None and (row['project'],row['version']) != expected:
        raise ConflictError('project or task version changed')
    # Reject impossible controls without changing ownership or history; the
    # actual write is still versioned and fenced by runtime46.control.
    current = State(row["state"])
    if action == "resume":
        if current not in (State.PAUSED, State.RECOVERING):
            raise ConflictError("task is not paused")
    else:
        try:
            transitions.validate_transition(current, State.PAUSED if action == "pause" else State.CANCELLED, {})
        except ContractError:
            raise ConflictError("control refused") from None
    with _owner(db, tid) as fence:
        if action == "resume":
            _, question = _metadata(directory, row, task_journal.history(db, tid))
            if question is not None:
                raise ConflictError("unanswered question")
        try:
            return control(db, fence, row["version"], action, now_ms=_clock())
        except ContractError:
            raise ConflictError("control refused") from None


def _read(db, directory, tid, action, version):
    row = _row(db, tid)
    summary: dict = _summary(row)
    events = task_journal.history(db, tid)
    if version is not None and (type(version) is not int or row["version"] != version):
        raise ConflictError("version changed")
    if action in ("start", "inspect"):
        config, question = _metadata(directory, row, events)
        reason = {
            "NEEDS_INPUT": question or "Coordinator input is required.",
            "PAUSED": "Local task paused.", "CANCELLED": "Local task cancelled.",
            "RECOVERING": "Reconciliation is required before execution.",
            "CREATED": "Queued locally. No agent has been contacted.",
            "ANALYZING": "Awaiting an authorized coordinator.",
        }.get(row["state"])
        if row['state'] in ('CREATED', 'RUNNING') and any(
                e.kind == 'PROJECT_PIN' and e.payload.get('session') == 'mcp' for e in events):
            reason = 'Waiting for a Native MCP session. Use autopilot mcp TASK_ID as the client command.'
        holds = [e.payload.get('phase', '') for e in events if e.kind == 'PROJECT_HOLD']
        if holds and row['state'] == 'NEEDS_INPUT':
            reason = {'image': 'Check the pinned local image and Docker access before creating a new task.',
                      'isolation': 'The host did not prove the required isolation, limits or logging. '
                                   'Run projects STATE doctor IMAGE_ID.',
                      'runtime': 'Docker is unavailable or a leftover container could not be removed. '
                                 'No new attempt was started. Restore access, then use autopilot recover TASK_ID.',
                      'capacity': 'The host has less CPU or memory than the approved limits need. Nothing was started. '
                                  'Free resources and use autopilot recover TASK_ID, or approve a smaller profile.',
                      'conflict': 'Unrelated steps changed the same file in different ways. Nothing was dropped or '
                                  'exported. Create a new plan in which one step depends on the other.',
                      'limits': 'The container was stopped by its memory limit.',
                      'dependency': 'The verified result of an earlier step is missing or changed.',
                      'source': 'Check the selected paths and Git commit for drift.',
                      'grant': 'The grant is revoked, expired or no longer matches the source. '
                               'Issue a new grant and create a new task.'}.get(holds[-1],
                      'Inspect the last attempt and export before retrying. Do not resend an uncertain turn.')
        limits = direct_config.effective_limits(config["profile"], config["limits"])
        summary.update(config, limits=limits, reason=reason)
    elif action == "history":
        summary["events"] = [
            {"seq": e.seq, "at_ms": e.at_ms,
             "kind": e.kind if e.kind in _PUBLIC_EVENTS else "EXTENSION"}
            for e in events
        ]
    elif action == "report":
        # The local queue cannot authenticate artifacts on behalf of a runner.
        # Evidence from a completed attempt requires the separate binding API.
        attempted = db.execute("SELECT 1 FROM attempts WHERE task_id=? LIMIT 1", (tid,)).fetchone()
        attempted = attempted or any(e.kind == 'PROJECT_INTENT' for e in events)
        status = (CheckStatus.UNAVAILABLE if attempted or row["state"] == "COMPLETED"
                  else CheckStatus.NOT_RUN)
        summary["report"] = {"status": status.value,
                             "reason": "No independently verified export is attached."}
        if row['state'] == 'COMPLETED' and any(e.kind == 'PROJECT_PIN' for e in events):
            from autopilot.project_runner import verified
            if verified(directory, tid, events):
                summary['report'] = {'status': 'PASSED', 'reason': 'Verified local project export.'}
        if row['state'] == 'FAILED' and any(e.kind == 'PROJECT_FAILED' for e in events):
            summary['report'] = {'status': 'FAILED', 'reason': 'Required project checks failed.'}
    return summary


def _arguments(action, root, tid, project, goal, profile, mode):
    if (not isinstance(root, Path) or root.anchor != "/" or len(root.parts) < 2
            or ".." in root.parts or type(action) is not str):
        raise ValueError
    if action == "start":
        if tid is not None or type(project) is not str or not core.NAME.fullmatch(project):
            raise ValueError
        parsed = goal_parser.parse_goal(goal)
        policy.scan(parsed.text.encode("utf-8"))
        return parsed, direct_config.validate_config({"profile": profile, "mode": mode})
    if (goal is not None or project is not None or type(profile) is not str
            or type(mode) is not str or (profile, mode) != ("Standard", "Standard")):
        raise ValueError
    if action == "status":
        if tid is not None:
            raise ValueError
    elif action not in _READ + _CONTROLS or type(tid) is not str or not _ID.fullmatch(tid):
        raise ValueError
    return None, None


def command(action: str, *, state_root: Path, task_id: str | None = None,
            project: str | None = None, goal: str | None = None,
            profile: str = "Standard", mode: str = "Standard", plan=None, expected=None) -> dict:
    """Serve the existing CLI. An ok response confirms the local operation only."""
    try:
        parsed, config = _arguments(action, state_root, task_id, project, goal, profile, mode)
    except (TypeError, ValueError):
        raise ReleaseError("invalid", "Invalid local task arguments.") from None
    try:
        with _database(state_root) as (db, directory):
            version = None
            if action == "start":
                if plan is not None:
                    config = direct_config.validate_config(dict(config, limits={'time_s': plan['timeout'],
                        'attempts_per_stage': plan['attempts'], 'stages': 1, 'workspace_bytes': 4194304}))
                task_id = _start(db, directory, project, parsed, config, plan)
            elif action in _CONTROLS:
                version = _control(db, directory, task_id, action, expected)
            with task_journal.transaction(db):
                if action == "status":
                    rows = db.execute("SELECT task_id, project, state, version FROM tasks "
                                      "ORDER BY created_ms, rowid")
                    tasks = []
                    for row in rows:
                        task_journal.history(db, row["task_id"])
                        tasks.append(_summary(row))
                    return {"ok": True, "action": action, "tasks": tasks}
                return {"ok": True, "action": action,
                        **_read(db, directory, task_id, action, version)}
    except ReleaseError:
        raise
    except ConflictError:
        raise ReleaseError("conflict", "Control refused. Inspect current state and ownership.") from None
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, ImportError, RecursionError):
        raise ReleaseError("unavailable", _UNAVAILABLE) from None
