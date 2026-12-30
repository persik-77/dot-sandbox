"""One offline action envelope. A receipt only allows independent verification."""

from dataclasses import dataclass
import sqlite3

from autopilot import stage_attempts, action_reservations
from autopilot.contracts import (
    ConflictError, ContractError, Fence, PolicyError, State, canonical_json, digest,
)
from autopilot.task_journal import append_event, transaction, transition, transition_locked

from .controls import snapshot
from .ledger import Ledger, Meter, measure, number, sha


# These failures leave a durable hold; ordinary resume cannot clear one.
_HARD = frozenset({
    "time_exhausted", "unmeasured", "overrun", "no_progress", "same_error", "sample_limit",
})
_FAULTS = frozenset({
    "pre_send", "ack_lost", "mcp_lost", "docker_stopped", "authorization_lost",
    "process_stopped", "quota", "verification_failed", "export_failed",
})
_WAIT = (State.PAUSED, State.NEEDS_INPUT, State.RECOVERING)


def _record(db, ledger, kind, payload):
    """Match the stored event to our input, not just to another mutable row."""
    posted = append_event(db, ledger.task, kind, payload, ledger.now)
    tail = db.execute(
        "SELECT seq,kind,at_ms,payload_json FROM events "
        "WHERE task_id=? ORDER BY seq DESC LIMIT 1", (ledger.task,),
    ).fetchone()
    if tail is None or tuple(tail) != (posted.seq, kind, ledger.now, canonical_json(payload)):
        raise ConflictError("runtime journal write changed")


def _hold(ledger):
    latest = hard = None
    version = 0
    for event in ledger.job.events:
        if event.kind == "STATE_CHANGED":
            version = event.payload["version"]
        if event.kind != "R46_HOLD":
            continue
        p = event.payload
        if (set(p) != {"version", "attempt_id", "binding_digest", "reason"}
                or not number(p["version"]) or p["version"] != version
                or type(p["reason"]) is not str or p["reason"] not in _FAULTS | _HARD
                or type(p["attempt_id"]) is not str or p["attempt_id"] not in ledger.attempts
                or p["binding_digest"] != digest(ledger.attempts[p["attempt_id"]][2])):
            raise ConflictError("invalid checkpoint")
        if p["reason"] in _HARD:
            # Even a failed PAUSED edge must leave the entire task stopped.
            if p["attempt_id"] != ledger.aid:
                raise PolicyError("unresolved hard stop on a previous attempt")
            hard = hard or p
        if p["attempt_id"] == ledger.aid:
            latest = p
    return hard or latest


def _approved(ledger, approved_plan_digest):
    required = (any(stage["approval_required"] for stage in ledger.stages.values())
                or ledger.binding.get("approval_required", False) is not False)
    if required or approved_plan_digest is not None:
        if not sha(approved_plan_digest) or approved_plan_digest != ledger.binding["plan_digest"]:
            raise PolicyError("trusted plan approval required")
    return {"approval_required": True, "approved": True} if required else {"approval_required": False}


def _sample(ledger, meter, progress, error):
    """Check cumulative observations, not heartbeats. Only novel evidence counts."""
    if ledger.now >= ledger.expires:
        return "time_exhausted"
    if len(ledger.samples) >= 4096:
        return "sample_limit"
    try:
        actual = measure(meter)
    except PolicyError:
        return "unmeasured"
    booked = ledger.book
    ceiling = booked.payload["ceiling"]
    seen = set()
    # Pauses consume wall time but do not require a tool to make progress.
    # A fresh verification phase gets its own watchdog, not a new task budget.
    last = booked.at_ms
    if ledger.job.state is State.VERIFYING:
        last = next(e.at_ms for e in reversed(ledger.job.events) if e.kind == "STATE_CHANGED")
    previous = ledger.samples[-1].payload["actual"] if ledger.samples else {k: 0 for k in ceiling}
    if any(v < previous[k] for k, v in actual.items()):
        return "unmeasured"
    if any(v > ceiling[k] for k, v in actual.items()):
        return "overrun"
    if ((progress is not None and not sha(progress)) or (error is not None and not sha(error))
            or (progress is not None and error is not None)):
        raise ContractError("invalid evidence digest")
    previous_error = None
    repeats = 0
    current = {"request_id": booked.payload["ref"]["request_id"], "actual": actual,
               "progress": progress, "error": error}
    # A heartbeat never extends the idle window. Never reuse an earlier hash
    # (including A, B, A) to suppress the watchdog.
    idle_ms = min(60_000, ledger.limits["time_s"] * 1000)
    observations = [(e.at_ms, e.payload) for e in ledger.samples] + [(ledger.now, current)]
    for at, row in observations:
        if ledger.job.state not in _WAIT and at - last >= idle_ms:
            return "no_progress"
        marker, issue = row.get("progress"), row.get("error")
        if marker is not None and sha(marker) and marker not in seen:
            seen.add(marker)
            last, repeats, previous_error = max(at, last), 0, None
        if issue is not None:
            repeats = repeats + 1 if issue == previous_error else 1
            previous_error = issue
            if repeats >= 3:
                return "same_error"
    return current


def _receipt(ledger, receipt):
    ref = ledger.book.payload["ref"]
    if (type(receipt) is not dict or not all(type(k) is str and type(v) is str
                                            for k, v in receipt.items())
            or not sha(receipt.get("result_digest"))):
        return None
    expected = {**ref, "result_digest": receipt["result_digest"]}
    if receipt != expected or ledger.receipt and ledger.receipt.payload != expected:
        return None
    return expected


@dataclass(frozen=True)
class Supervisor:
    """One trusted coordinator's current A014 version, never an execution port.

    Rebuild with the returned version after a transition. A successful reserve
    returns a fresh reference, not a transport: the caller must already have
    validated preparation, scope, approvals, dependencies and independent hard
    metering. Never derive proofs, clocks, costs or fault codes from agent text.
    """

    db: sqlite3.Connection
    fence: Fence
    version: int

    def _read(self, now_ms):
        job = snapshot(self.db, self.fence, self.version, now_ms)
        return Ledger(self.db, self.fence, job, now_ms)

    def inspect(self, *, now_ms):
        """Read a detached, non-authorizing reference even after loss of an ACK."""
        with transaction(self.db):
            return self.inspect_locked(now_ms=now_ms)

    def inspect_locked(self, *, now_ms):
        """Same audit inside the caller's A014 writer transaction; no commit."""
        if not self.db.in_transaction:
            raise ConflictError("inspection requires a transaction")
        ledger = self._read(now_ms)
        stop = _hold(ledger)
        return {
            "state": ledger.job.state.value, "version": self.version,
            "reference": dict(ledger.book.payload["ref"]) if ledger.book else None,
            "acknowledged": ledger.receipt is not None,
            "limits": dict(ledger.limits), "deadline_ms": ledger.expires,
            "reserved": dict(ledger.used), "elapsed_s": ledger.elapsed_s,
            "last_checkpoint": stop["reason"] if stop else None,
        }

    def reserve(self, input_digest, ceiling: Meter, *, now_ms, approved_plan_digest=None):
        """Commit a unique A016 request and charge its entire envelope, never refund.

        Include read-only reconciliation and writer shutdown in the envelope.
        The task clock runs from creation, including downtime and pauses.
        """
        with transaction(self.db):
            return self._reserve_locked(input_digest, ceiling, now_ms, approved_plan_digest)

    def _reserve_locked(self, input_digest, ceiling, now_ms, approved_plan_digest):
        if not self.db.in_transaction:
            raise ConflictError("reservation requires a transaction")
        if not sha(input_digest):
            raise ContractError("invalid input digest")
        bound = measure(ceiling)
        ledger = self._read(now_ms)
        if ledger.job.state is not State.RUNNING or ledger.book:
            raise ConflictError("not a fresh running attempt")
        stop = _hold(ledger)
        if stop and (stop["version"] == self.version or stop["reason"] in _HARD):
            raise PolicyError("unresolved checkpoint")
        _approved(ledger, approved_plan_digest)
        ledger.debit(self.db, bound)
        rid, fresh = action_reservations.reserve(self.db, ledger.aid, "execute", input_digest, now_ms)
        if not fresh:
            raise ConflictError("reconcile the original reservation")
        ref = {"task_id": ledger.task, "stage_id": ledger.stage, "attempt_id": ledger.aid,
               "request_id": rid, "input_digest": input_digest}
        _record(self.db, ledger, "R46_BOOKED", {
            "ref": ref, "ceiling": bound, "context": ledger.context,
            "binding": digest(ledger.binding),
        })
        if self._read(now_ms).book is None:
            raise ConflictError("intent not durable")
        return ref

    def reserve_prepared(
        self, input_digest, ceiling: Meter, *, binding_digest, now_ms, available,
        approved_plan_digest=None,
    ):
        """Commit RUNNING, its single intent and the debit together.

        Prefer this to entering RUNNING separately. The coordinator must
        independently recheck the A015 binding and availability. On failure
        no new edge, request or debit survives. After a lost commit response
        inspect the journal first: never treat a prior intent as a new grant.
        Returns (committed_version, reference). Does not contact a sender.
        """
        with transaction(self.db):
            prepared = self._read(now_ms)
            stop = _hold(prepared)
            if (prepared.job.state is not State.PREPARING or prepared.book
                    or available is not True or not sha(binding_digest)
                    or binding_digest != digest(prepared.binding)
                    or stop and (stop["version"] == self.version or stop["reason"] in _HARD)):
                raise PolicyError("fresh preparation proof required")
            approval = _approved(prepared, approved_plan_digest)
            version = transition_locked(self.db, self.fence, self.version, State.RUNNING,
                                        approval, now_ms)
            running = Supervisor(self.db, self.fence, version)
            ref = running._reserve_locked(input_digest, ceiling, now_ms, approved_plan_digest)
            booked = running._read(now_ms)
            if (booked.context != prepared.context or digest(booked.binding) != binding_digest
                    or not booked.book or booked.book.payload["ref"] != ref):
                raise ConflictError("preparation changed while reserving")
        return version, ref

    def cancel_unsubmitted(self, binding_digest, *, now_ms, writers_stopped, no_submission):
        """Manually close a legacy RUNNING pre_send hold, never resume it.

        Both proofs must come from the trusted coordinator, not agent text.
        An intent, unknown outcome or mismatched attempt must be reconciled
        separately. No retries, budget refunds, new grants or success states.
        """
        with transaction(self.db):
            ledger = self._read(now_ms)
            stop = _hold(ledger)
            paused = ledger.job.state is State.PAUSED
            if (ledger.job.origin is not State.RUNNING
                    or ledger.job.state not in (State.RUNNING, State.PAUSED)
                    or ledger.book or ledger.receipt or not stop or stop["reason"] != "pre_send"
                    or stop["version"] != self.version - int(paused)
                    or not sha(binding_digest) or binding_digest != digest(ledger.binding)
                    or writers_stopped is not True or no_submission is not True):
                raise PolicyError("unsubmitted attempt not established")
            version = transition_locked(self.db, self.fence, self.version,
                                        State.CANCELLED, {}, now_ms)
            stage_attempts.finish_attempt(self.db, ledger.aid, "CANCELLED", now_ms)
            _record(self.db, ledger, "UNSUBMITTED_CANCELLED", {
                "attempt_id": ledger.aid, "binding_digest": binding_digest, "version": version,
            })
            final = snapshot(self.db, self.fence, version, now_ms)
            row = self.db.execute(
                "SELECT status,ended_ms,binding_json FROM attempts WHERE attempt_id=? "
                "AND task_id=? AND NOT EXISTS (SELECT 1 FROM requests WHERE attempt_id=?)",
                (ledger.aid, ledger.task, ledger.aid),
            ).fetchone()
            if (final.state is not State.CANCELLED or not row
                    or tuple(row) != ("CANCELLED", now_ms, canonical_json(ledger.binding))):
                raise ConflictError("cancellation did not persist")
        return version

    def _persist_stop(self, ledger, reason):
        _record(self.db, ledger, "R46_HOLD", {
            "version": self.version, "attempt_id": ledger.aid,
            "binding_digest": digest(ledger.binding), "reason": reason,
        })

    def _move(self, ledger, target, **facts):
        # A014 owns each state + event transaction. If a process stops after
        # committing a hold or receipt but before the edge, the metadata still
        # prevents a new booking. Recovery must recheck the same inputs.
        version = self.version
        state = ledger.job.state
        if state is target:
            return version
        if state in (State.PAUSED, State.NEEDS_INPUT):
            version = transition(self.db, self.fence, version, State.RECOVERING, {}, ledger.now)
            state = State.RECOVERING
        if state is State.RECOVERING and target not in _WAIT:
            facts["reconciled"] = True
        return transition(self.db, self.fence, version, target, facts, ledger.now)

    def checkpoint(self, reason, *, now_ms):
        """Record a fixed supervisor fault before pausing; never log exception text."""
        if type(reason) is not str or reason not in _FAULTS:
            raise ContractError("unknown fault")
        with transaction(self.db):
            ledger = self._read(now_ms)
            state = ledger.job.state
            stop = _hold(ledger)
            if stop and stop["reason"] in _HARD:
                raise PolicyError("hard runtime stop")
            if state not in (State.PREPARING, State.RUNNING, State.VERIFYING):
                raise ConflictError("not an active phase")
            if reason == "pre_send" and ledger.book:
                raise ConflictError("committed intent requires reconciliation")
            if reason == "ack_lost" and (not ledger.book or ledger.receipt):
                raise ConflictError("no open intent")
            if reason in ("verification_failed", "export_failed") and state is not State.VERIFYING:
                raise ConflictError("not verifying")
            self._persist_stop(ledger, reason)
        target = State.NEEDS_INPUT if reason == "ack_lost" else State.PAUSED
        return self._move(ledger, target)

    def resume_preparation(self, binding_digest, *, now_ms, available, approved_plan_digest=None):
        """Recover only a known, unsubmitted PREPARING attempt, without reopening it."""
        with transaction(self.db):
            ledger = self._read(now_ms)
            stop = _hold(ledger)
            if (ledger.job.origin is not State.PREPARING
                    or ledger.job.state not in (State.PAUSED, State.RECOVERING)
                    or ledger.book or available is not True or ledger.now >= ledger.expires
                    or not sha(binding_digest) or binding_digest != digest(ledger.binding)
                    or stop and stop["reason"] in _HARD):
                raise PolicyError("preparation not reconciled")
            approval = _approved(ledger, approved_plan_digest)
        return self._move(ledger, State.PREPARING, resume_existing_attempt=True, **approval)

    def observe(self, actual: Meter, *, now_ms, progress_digest=None, error_digest=None):
        """Meter an active step; omitting evidence is a heartbeat, not progress."""
        with transaction(self.db):
            ledger = self._read(now_ms)
            stop = _hold(ledger)
            eligible = (State.VERIFYING if ledger.receipt else State.RUNNING)
            if (ledger.job.state is not eligible or not ledger.book
                    or stop and (stop["version"] == self.version or stop["reason"] in _HARD)):
                raise ConflictError("no measurable active reservation")
            sample = _sample(ledger, actual, progress_digest, error_digest)
            if type(sample) is dict:
                _record(self.db, ledger, "R46_SAMPLE", sample)
                return self.version
            self._persist_stop(ledger, sample)
        return self._move(ledger, State.PAUSED)

    def _acknowledge(self, ledger, confirmed):
        if ledger.receipt:
            return
        action_reservations.acknowledge(self.db, confirmed["request_id"], confirmed["input_digest"],
                         confirmed["result_digest"], ledger.now)
        _record(self.db, ledger, "R46_RECEIPT", confirmed)
        if not self._read(ledger.now).receipt:
            raise ConflictError("receipt not durable")

    def reconcile(
        self, receipt, actual: Meter, *, now_ms, available, writers_stopped, frozen,
    ):
        """Consume a trusted read-only lookup, never call a sender or issue a new ID.

        Receipt = exact original reference plus result_digest. Require fresh
        independent availability, stopped-writer and frozen-snapshot proofs for
        this reference. A verified receipt is NOT success or an export proof.
        On interrupted verification/export, return only to fresh verification.
        Meter readings are independent evidence. Missing proofs or a conflicting
        replay cannot discard usage or suppress a hard stop.
        """
        with transaction(self.db):
            ledger = self._read(now_ms)
            stop = _hold(ledger)
            if (not ledger.book or ledger.job.origin not in (State.RUNNING, State.VERIFYING)
                    or ledger.job.state not in (State.RUNNING, *_WAIT)):
                raise ConflictError("no eligible reservation")
            if stop and stop["reason"] in _HARD:
                raise PolicyError("hard runtime stop")
            confirmed = _receipt(ledger, receipt)
            conflicting = ledger.receipt is not None and confirmed is None
            sample = _sample(ledger, actual, None, None)
            if type(sample) is str:
                self._persist_stop(ledger, sample)
                target = State.PAUSED if confirmed else State.NEEDS_INPUT
            else:
                _record(self.db, ledger, "R46_SAMPLE", sample)
                if conflicting:
                    target = None  # never mark a committed ACK as lost
                elif not confirmed:
                    self._persist_stop(ledger, "ack_lost")
                    target = State.NEEDS_INPUT
                elif available is not True or writers_stopped is not True or frozen is not True:
                    target = None  # commit the high-water mark, never the ACK
                else:
                    self._acknowledge(ledger, confirmed)
                    target = State.VERIFYING
        # Reject the replay only after committing its independent meter evidence.
        if conflicting:
            raise ConflictError("receipt conflicts with prior acknowledgement")
        if target is None:
            raise PolicyError("availability or writer proof unavailable")
        if target is State.VERIFYING:
            return self._move(ledger, target, writers_stopped=True, frozen=True)
        return self._move(ledger, target)
