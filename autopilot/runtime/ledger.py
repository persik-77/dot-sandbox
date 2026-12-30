"""Read and audit a single-owner slice of A012. No schema extensions."""

from dataclasses import dataclass
import json
import re

from autopilot.contracts import ConflictError, PolicyError, State, canonical_json, digest
from autopilot.action_reservations import lookup
from autopilot.direct_config import effective_limits, validate_config
from autopilot.plan_format import validate_plan


@dataclass(frozen=True, slots=True)
class Meter:
    """Upper bound when booking, then cumulative measurements for this action.

    Calls and bytes transferred are increments against the task. Workspace
    means peak total bytes occupied, NOT the additional bytes written.
    """

    tool_calls: int
    transfer_bytes: int
    workspace_bytes: int


def number(value):
    return type(value) is int and 0 <= value < 2**63


def sha(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None


def measure(value):
    if type(value) is not Meter:
        raise PolicyError("measurement unavailable")
    data = {key: getattr(value, key) for key in Meter.__slots__}
    if not all(number(v) for v in data.values()):
        raise PolicyError("invalid or unknown measurement")
    return data


def _object(raw):
    try:
        # A014 and A015 write canonical data. Reject duplicate fields and
        # type coercions rather than reading a more permissive interpretation.
        value = json.loads(raw)
        if type(value) is dict and canonical_json(value) == raw:
            return value
    except (ValueError, TypeError, RecursionError):
        pass
    raise ConflictError("invalid stored record")


def budget_window(job):
    config = validate_config(_object(job.config))
    limits = effective_limits(config["profile"], config["limits"])
    return limits, job.created + limits["time_s"] * 1000


def _attempts(db, task, job, now_ms, limits, resources):
    stages = {}
    for key, raw in db.execute(
        "SELECT stage_id,spec_json FROM stages WHERE task_id=? ORDER BY stage_id", (task,),
    ):
        spec = _object(raw)
        if spec.get("stage_id") != key or len(stages) >= limits["stages"]:
            raise PolicyError("stage identity or count outside limits")
        stages[key] = spec
    validate_plan({"version": 1, "task_id": task, "stages": list(stages.values())})
    opened = [e for e in job.events if e.kind == "ATTEMPT_OPENED"]
    attempts = {}
    counts = {}
    statuses = {}
    active = []
    for row in db.execute(
        "SELECT attempt_id,stage_id,number,binding_json,status,started_ms,ended_ms "
        "FROM attempts WHERE task_id=? ORDER BY stage_id,number", (task,),
    ):
        aid, stage, n, raw, status, start, end = row
        if stage not in stages or not number(n) or n != counts.get(stage, 0) + 1:
            raise ConflictError("invalid attempt sequence")
        spec = stages[stage]
        if n > min(spec["max_attempts"], limits["attempts_per_stage"]):
            raise PolicyError("attempt budget exhausted")
        counts[stage] = n
        if not number(start) or not job.created <= start <= now_ms:
            raise ConflictError("invalid attempt clock")
        if status == "OPEN" and end is None:
            active.append(aid)
        elif (status not in ("FAILED", "CANCELLED", "SUCCEEDED")
              or not number(end) or not start <= end <= now_ms):
            raise ConflictError("unreconciled or inconsistent attempt")
        binding = _object(raw)
        if (binding.get("task_id") != task or binding.get("stage_id") != stage
                or binding.get("attempt_id") != aid or binding.get("route", "direct") != "direct"
                or binding.get("stage_digest") != digest(spec)
                or not sha(binding.get("plan_digest"))):
            raise ConflictError("attempt binding changed")
        attempts[aid] = (stage, n, binding, start, end)
        statuses[aid] = status
    ids = [e.payload["attempt_id"] for e in opened]
    if (len(active) != 1 or len(ids) != len(attempts) or set(ids) != attempts.keys()
            or ids[-1] != active[0]):
        raise ConflictError("exactly one current journaled attempt required")
    # Replay in journal order, including attempts at identical timestamps.
    # A valid DAG alone does not establish that its dependencies actually ran.
    last_end = job.created
    binding = attempts[active[0]][2]
    prior = {}
    for event, aid in zip(opened, ids):
        stage, n, prepared, start, end = attempts[aid]
        if (start != event.at_ms or start < last_end or n != prior.get(stage, (0,))[0] + 1
                or prepared["plan_digest"] != binding["plan_digest"]):
            raise ConflictError("attempt order or plan mismatch")
        for dep in stages[stage]["dependencies"]:
            if dep not in prior or prior[dep][1] != "SUCCEEDED":
                raise PolicyError("dependency not completed before this attempt")
        prior[stage] = (n, statuses[aid])
        last_end = end
    if (binding.get("chat_key"), binding.get("workspace_key")) != resources:
        raise ConflictError("current owner has different resources")
    return stages, attempts, active[0]


def _audit_budget(db, task, limits, used):
    stored = {key: (cap, value) for key, cap, value in db.execute(
        "SELECT metric,limit_value,used_value FROM budgets WHERE task_id=?", (task,),
    )}
    expected = {} if not used else {key: (cap, used[key]) for key, cap in limits.items()}
    if stored != expected:
        raise ConflictError("missing, unknown or inconsistent budget accounting")


class Ledger:
    """Rebuild the action high-water marks; never turn a missing row into zero."""

    def __init__(self, db, fence, job, now_ms):
        self.task = task = fence.task_id
        self.job = job
        self.now = now_ms
        self.limits, self.expires = budget_window(job)
        limits = self.limits
        self.elapsed_s = (now_ms - job.created) // 1000
        owner = db.execute(
            "SELECT chat_key,workspace_key FROM owners WHERE task_id=?", (task,),
        ).fetchone()
        self.stages, self.attempts, self.aid = _attempts(
            db, task, job, now_ms, limits, tuple(owner),
        )
        self.stage, self.number, self.binding, _, _ = self.attempts[self.aid]
        self.context = digest([task, job.created, job.config, self.stages])
        self.used = {}
        self.book = None
        self.receipt = None
        self.samples = []
        self._audit(db)
        _audit_budget(db, task, limits, self.used)

    def totals(self, aid, ceiling, at_ms):
        used = {
            "time_s": (at_ms - self.job.created) // 1000,
            "stages": len(self.stages),
            "attempts_per_stage": max(self.used.get("attempts_per_stage", 0), self.attempts[aid][1]),
            "parallelism": 1,
            "tool_calls": self.used.get("tool_calls", 0) + ceiling["tool_calls"],
            "transfer_bytes": self.used.get("transfer_bytes", 0) + ceiling["transfer_bytes"],
            "workspace_bytes": max(self.used.get("workspace_bytes", 0), ceiling["workspace_bytes"]),
        }
        if (not ceiling["tool_calls"] or not ceiling["transfer_bytes"] or at_ms >= self.expires
                or any(used[k] > cap for k, cap in self.limits.items())):
            raise PolicyError("budget unavailable")
        return used

    def _audit(self, db):
        requests = {row[0] for row in db.execute(
            "SELECT r.request_id FROM requests r JOIN attempts a USING(attempt_id) "
            "WHERE a.task_id=?", (self.task,),
        )}
        pending = latest = last_sample = pending_hold = None
        phase = origin = State.CREATED
        current = None
        for event in self.job.events:
            payload = event.payload
            if event.kind == "STATE_CHANGED":
                phase = State(payload["to"])
                # Only a new PREPARING phase can open another attempt. A
                # resumed preparation must keep its original opening.
                if phase is State.PREPARING:
                    if origin is State.PREPARING:
                        pending_hold = None  # same opening, A014 checks its binding
                    else:
                        if pending_hold:
                            raise PolicyError("unreconciled stop on a previous attempt")
                        if current is not None:
                            ended = self.attempts[current][4]
                            if ended is None or ended > event.at_ms:
                                raise ConflictError("previous attempt still active")
                        current = None
                if phase is State.RUNNING:
                    if current is None:
                        raise ConflictError("running without preparation")
                    if pending_hold:
                        raise PolicyError("unreconciled preparation stop")
                if phase is State.VERIFYING:
                    if pending or not latest or latest["attempt_id"] != current:
                        raise ConflictError("verification without a current receipt")
                    if pending_hold and (not last_sample or last_sample.seq <= pending_hold.seq):
                        raise ConflictError("verification without a new recovery sample")
                    pending_hold = None
                if phase not in (State.PAUSED, State.RECOVERING, State.NEEDS_INPUT):
                    origin = phase
            elif event.kind == "ATTEMPT_OPENED":
                if phase is not State.PREPARING or current is not None:
                    raise ConflictError("attempt outside a fresh preparation")
                current = payload["attempt_id"]
            if not event.kind.startswith("R46_"):
                continue
            if current is None:
                raise ConflictError("runtime record without preparation")
            ended = self.attempts[current][4]
            if ended is not None and event.at_ms > ended:
                raise ConflictError("runtime record after attempt ended")
            if event.kind == "R46_BOOKED":
                ref = payload.get("ref", {})
                if (not isinstance(ref, dict) or type(ref.get("attempt_id")) is not str
                        or ref["attempt_id"] not in self.attempts):
                    raise ConflictError("unknown reserved attempt")
                aid = ref["attempt_id"]
                stage, _, binding, start, _ = self.attempts[aid]
                rid = ref.get("request_id")
                if (phase is not State.RUNNING or aid != current or pending
                        or type(rid) is not str or rid not in requests or event.at_ms < start):
                    raise ConflictError("ambiguous request history")
                row = lookup(db, rid)
                exact = {
                    "task_id": self.task, "stage_id": stage, "attempt_id": aid,
                    "request_id": rid, "input_digest": row["input_digest"],
                }
                ceiling = payload.get("ceiling")
                if (not isinstance(ceiling, dict) or set(ceiling) != set(Meter.__slots__)
                        or not all(number(v) for v in ceiling.values())):
                    raise ConflictError("invalid reservation ceiling")
                expected = {"ref": exact, "ceiling": ceiling, "context": self.context,
                            "binding": digest(binding)}
                if (payload != expected or row["attempt_id"] != aid or row["action"] != "execute"
                        or row["created_ms"] != event.at_ms or not sha(row["input_digest"])):
                    raise ConflictError("mismatched reservation")
                self.used = self.totals(aid, ceiling, event.at_ms)
                requests.remove(rid)
                pending = row, exact
                latest, last_sample = exact, None
                totals = {k: 0 for k in ceiling}
                if aid == self.aid:
                    self.book = event
            elif event.kind == "R46_RECEIPT":
                if not pending:
                    raise ConflictError("receipt without an open intent")
                row, ref = pending
                if (not last_sample or last_sample.seq + 1 != event.seq
                        or last_sample.at_ms != event.at_ms
                        or payload != {**ref, "result_digest": row["result_digest"]}
                        or not sha(row["result_digest"]) or row["status"] != "ACKNOWLEDGED"
                        or row["updated_ms"] != event.at_ms):
                    raise ConflictError("receipt does not match request")
                if ref["attempt_id"] == self.aid:
                    self.receipt = event
                pending = None
            elif event.kind == "R46_SAMPLE":
                # Verification and export are metered against the same
                # envelope even after the execution receipt has been saved.
                if (not latest or latest["attempt_id"] != current or event.at_ms >= self.expires
                        or payload.get("request_id") != latest["request_id"]
                        or set(payload) != {"request_id", "actual", "progress", "error"}):
                    raise ConflictError("sample outside a reservation")
                actual = payload["actual"]
                markers = [v for v in (payload["progress"], payload["error"]) if v is not None]
                if (not isinstance(actual, dict) or actual.keys() != ceiling.keys()
                        or len(markers) > 1 or not all(sha(v) for v in markers)
                        or not all(number(v) and totals[k] <= v <= ceiling[k]
                                   for k, v in actual.items())):
                    raise ConflictError("invalid historical measurement")
                totals, last_sample = actual, event
                if latest["attempt_id"] == self.aid:
                    self.samples.append(event)
            elif event.kind == "R46_HOLD" and payload.get("attempt_id") == current:
                pending_hold = event
            else:
                raise ConflictError("unknown or misplaced runtime record")
        if pending:
            row, ref = pending
            if (ref["attempt_id"] != self.aid or row["status"] != "INTENT"
                    or row["result_digest"] is not None or row["created_ms"] != row["updated_ms"]):
                raise ConflictError("unreconciled earlier intent")
        if requests:
            # This includes a prior A033 or foreign reservation. Do not mix
            # routes or claim unmeasured calls from another coordinator.
            raise ConflictError("request outside the runtime ledger")

    def debit(self, db, ceiling):
        used = self.totals(self.aid, ceiling, self.now)
        for key, cap in self.limits.items():
            db.execute(
                "INSERT INTO budgets(task_id,metric,limit_value,used_value) VALUES(?,?,?,?) "
                "ON CONFLICT(task_id,metric) DO UPDATE SET used_value=excluded.used_value",
                (self.task, key, cap, used[key]),
            ).fetchall()
        _audit_budget(db, self.task, self.limits, used)
