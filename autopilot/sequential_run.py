"""Offline, single-owner orchestration of a pre-analysed sequential plan (A036).

Construct a Scenario from trusted configuration and a detached A025 plan or stages.
Call run_sequential again on the *same* instance to supply a pending Decision
or read a result. The in-memory event log is not a durable outbox. The ports
model local operations; this module does not send, run or interpret agent text.
For live use a coordinator must supply durable fencing, reservations, authentic
proofs and resource accounting. A digest binds data, not the caller's authority.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import re
from types import MethodType

from autopilot.contracts import Binding, CheckStatus, ContractError, State, digest
from autopilot.transitions import validate_transition
from autopilot.direct_config import effective_limits, validate_config
from autopilot.goal_parser import ParsedGoal, parse_goal
from autopilot.plan_format import PLAN_VERSION, plan_digest
from autopilot.stage_graph import validate_dependencies
from autopilot.stage_selector import Action, Attempt, Stage, next_stage
from autopilot.executor_contract import stage_scope


__all__ = (
    "ScenarioError", "DecisionError", "Decision", "Request", "Ports",
    "Scenario", "run_sequential",
)


class ScenarioError(ContractError):
    """Invalid or inconsistent task, plan, limits, port configuration or invocation."""


class DecisionError(ScenarioError):
    """A trusted caller's decision is missing its exact pending challenge or boolean."""


@dataclass(frozen=True, slots=True)
class Decision:
    """Trusted coordinator decision, bound to one plan or one verified candidate."""

    challenge: str
    accepted: bool


@dataclass(frozen=True, slots=True)
class Request:
    """Detached action input. A reply must echo every field in reference()."""

    action: str
    task_id: str
    stage_id: str
    attempt_id: str
    request_id: str
    input_digest: str
    data: dict = field(repr=False)

    def reference(self) -> dict:
        return {
            "task_id": self.task_id, "stage_id": self.stage_id,
            "attempt_id": self.attempt_id, "request_id": self.request_id,
            "input_digest": self.input_digest,
        }

    def execution_context(self) -> dict:
        """Project an execute request onto A031's preparation fields.

        The outer local request is not an A016 reservation. A031 must still
        bind its own input, policy, budget and fresh grant independently.
        """
        _require(self.action == "execute"
                 and self.input_digest == digest([self.action, self.attempt_id, self.data]),
                 "Expected an unchanged execution request")
        return {
            "task_id": self.task_id, "stage_id": self.stage_id,
            "attempt_id": self.attempt_id, "number": self.data["number"],
            "workspace_id": self.data["workspace_id"],
            "source_commit": self.data["source_commit"],
            "plan_digest": self.data["plan_digest"],
        }


@dataclass(frozen=True, slots=True)
class Ports:
    """Synchronous local ports; only guard may grant an action (literal True).

    guard reserves its budget, including read-only lookup and mandatory fencing
    for execute. False or an unmeasurable budget stops work. Prepare attests
    isolation and source/parent identity. Execute supplies next_state and
    result_digest, never completion evidence. On lost reply, lookup receives
    the original request once. Freeze independently stops writers and identifies
    the candidate and patch. Verify proves the binding, cumulative checks,
    suite and replay. Export attests the three artifact hashes. Each operation
    returns a plain dict; inputs are snapshots and replies need exact types.

    In addition to Request.reference(), the required reply fields are:
    * prepare: workspace_id, source_commit, baseline_digest, parent_digest,
      isolated, scope_valid. Each attempt gets its own workspace.
    * execute/lookup: next_state (A009 State), result_digest; None means
      there is no receipt. A034's execution_receipt() has this exact shape
      for a fresh collection on this reference. Never substitute a handoff
      or submission acknowledgment. A reply is never a completion decision.
    * freeze: writers_stopped, frozen, candidate_digest, patch_digest.
    * verify: binding_digest, results (check ID -> A009 CheckStatus), tests_digest,
      test_count, skipped_count, criteria_met, binding_current, source_unchanged,
      scope_valid, protected_unchanged, suite_valid, replay_passed.
    * export: binding_digest, binding_current, artifacts_valid, artifacts
      (changes.patch, tests.log, result.json -> SHA-256).
    All proofs are literal booleans. Hashes are lowercase hex.
    """

    guard: Callable[[Request], bool]
    prepare: Callable[[Request], dict]
    execute: Callable[[Request], dict | None]
    lookup: Callable[[Request], dict | None]
    freeze: Callable[[Request], dict]
    verify: Callable[[Request], dict]
    export: Callable[[Request], dict]


_STAGE_FIELDS = (
    "stage_id", "goal", "dependencies", "allowed_paths", "expected_results",
    "required_checks", "completion_criteria", "max_attempts", "approval_required",
)
_PROOFS = (
    "binding_current", "source_unchanged", "scope_valid",
    "protected_unchanged", "suite_valid", "replay_passed",
)
_GRANTS = (("read", "readable"), ("edit", "editable"), ("create", "creatable"))
_WAIT = (State.APPROVAL_REQUIRED, State.REVIEW_REQUIRED)
_STOP = (State.CANCELLED, State.FAILED, State.PAUSED, State.NEEDS_INPUT, State.COMPLETED)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ScenarioError(message)


def _shape(raw: object, names: tuple[str, ...]) -> None:
    _require(type(raw) is dict and all(type(k) is str for k in raw)
             and raw.keys() == set(names), "Missing, extra or invalid fields")


def _text(value: object, *, identifier: bool = False) -> str:
    _require(type(value) is str and bool(value.strip()) and "\x00" not in value,
             "Expected nonblank text")
    if identifier:
        _require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", value) is not None,
                 "Invalid identifier")
    return value


def _sha(value: object) -> str:
    _require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
             "Expected a lowercase SHA-256 digest")
    return value


def _flag(value: object) -> bool:
    _require(type(value) is bool, "Expected a boolean decision or proof")
    return value


def _items(raw: object, *, empty: bool = False, ids: bool = False,
           ordered: bool = False) -> tuple[str, ...]:
    _require(type(raw) is list or type(raw) is tuple, "Expected a list or tuple")
    items = tuple(_text(item, identifier=ids) for item in raw)
    _require((empty or bool(items)) and len(items) == len(set(items)),
             "Empty or duplicate entries")
    return items if ordered else tuple(sorted(items))


def _access(raw: dict, mode: str) -> dict:
    names = ("mode", "readable", "editable", "creatable", "protected")
    if type(raw) is dict and all(type(k) is str for k in raw) and "readonly_verified" in raw:
        names += ("readonly_verified",)
    _shape(raw, names)
    _require(_text(raw["mode"]) == mode, "Access mode differs from configuration")
    return {
        "mode": mode,
        **{key: _items(raw[key], empty=True) for key in names[1:5]},
        "readonly_verified": _flag(raw.get("readonly_verified", False)),
    }


def _order(
    stages: object, task_id: str, catalog: tuple, policy: dict, limits: dict,
) -> tuple[tuple[dict, ...], str]:
    # The full A025 document retains its declared array order for approval.
    # A legacy bare list has no document identity; bind a deterministic v1
    # plan in the same dependency-first order as the local scheduler.
    document = type(stages) is dict
    if document:
        _shape(stages, ("version", "task_id", "stages"))
        _require(type(stages["version"]) is int and stages["version"] == PLAN_VERSION
                 and _text(stages["task_id"], identifier=True) == task_id,
                 "Unexpected plan version or task")
        stages = stages["stages"]
    _require((type(stages) is tuple or type(stages) is list)
             and 0 < len(stages) <= limits["stages"], "Invalid stage count")
    pending = {}
    for raw in stages:
        _shape(raw, _STAGE_FIELDS)
        name = _text(raw["stage_id"], identifier=True)
        _require(name not in pending, "Duplicate stage ID")
        attempts = raw["max_attempts"]
        _require(type(attempts) is int and 1 <= attempts <= limits["attempts_per_stage"],
                 "Invalid attempt limit")
        checks = _items(raw["required_checks"], ids=True, ordered=True)
        _require(set(checks) <= set(catalog), "Unknown mandatory check")
        pending[name] = {
            "stage_id": name, "goal": _text(raw["goal"]),
            "dependencies": _items(raw["dependencies"], empty=True, ids=True, ordered=True),
            "allowed_paths": _items(raw["allowed_paths"], empty=True, ordered=True),
            "expected_results": _items(raw["expected_results"], ordered=True),
            "required_checks": checks,
            "completion_criteria": _items(raw["completion_criteria"], ordered=True),
            "max_attempts": attempts, "approval_required": _flag(raw["approval_required"]),
        }

    order = validate_dependencies({k: stage["dependencies"] for k, stage in pending.items()})
    bound = plan_digest({
        "version": PLAN_VERSION, "task_id": task_id,
        "stages": [pending[k] for k in (pending if document else order)],
    })
    ordered = []
    for key in order:
        stage = pending[key]
        scope = stage_scope(stage["allowed_paths"], policy, mode=policy["mode"])
        grants = {field: tuple(scope[op]) for op, field in _GRANTS}
        ordered.append(stage | {"grants": grants})
    return tuple(ordered), bound


class _Halt(Exception):
    def __init__(self, state: State, reason: str):
        self.state = state
        self.reason = reason


class Scenario:
    """One local, non-reentrant execution. Inputs are copied before the first port.

    Supply the whole A025 document in stages to retain its exact A025/A029
    digest, even for forward references. Bare lists retain deterministic
    ordering and are bound as an ordered v1 plan. Stage grants come only
    from the trusted A018 policy, checks from the trusted catalog. A required
    decision in any stage gates the whole plan. The scheduler uses the smallest
    ready stage ID. Earlier checks and criteria are reverified on each candidate.
    """

    def __init__(
        self, task_id: str, goal: str | ParsedGoal, stages: list | tuple | dict, ports: Ports, *,
        source_commit: str, baseline_digest: str, image_id: str, verifier_digest: str,
        policy: dict, check_catalog: list | tuple, config: Mapping,
        approval_required: bool, review_required: bool,
    ):
        _require(type(ports) is Ports and all(
            callable(getattr(ports, name)) for name in Ports.__slots__
        ), "Missing scenario port")
        same_method = (type(ports.execute) is MethodType and type(ports.verify) is MethodType
                       and ports.execute.__self__ is ports.verify.__self__
                       and ports.execute.__func__ is ports.verify.__func__)
        _require(ports.execute is not ports.verify and not same_method,
                 "An independent verifier is required")
        self._ports = ports
        self._id = _text(task_id, identifier=True)
        _require(type(source_commit) is str and bool(source_commit.strip("0")) and
                 re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", source_commit) is not None,
                 "Expected a full source commit SHA")
        try:
            settings = validate_config(config)
            limits = effective_limits(settings["profile"], settings["limits"])
            access = _access(policy, settings["mode"])
            catalog = _items(check_catalog, ids=True)
            self._stages, bound_plan = _order(stages, self._id, catalog, access, limits)
            # Raw and parsed callers must obey the same A021 gate. Never
            # clear an outstanding question on a supplied ParsedGoal.
            supplied = goal if type(goal) is ParsedGoal else None
            parsed = parse_goal(supplied.text if supplied is not None else goal)
            self._needs_input = (parsed.question is not None
                                 or supplied is not None and supplied.question is not None)
            goal = parsed.text
            self._approval = _flag(approval_required) or any(
                stage["approval_required"] for stage in self._stages
            )
            self._review = _flag(review_required)
            self._context = {
                "task_id": self._id, "goal": _text(goal), "source_commit": source_commit,
                "baseline_digest": _sha(baseline_digest), "image_id": _text(image_id),
                "verifier_digest": _sha(verifier_digest),
                "plan_digest": bound_plan,
                "policy_digest": digest([settings, limits, access, catalog,
                                         self._approval, self._review]),
                "mode": settings["mode"], "route": settings["route"], "limits": limits,
            }
            self._identity = digest(self._context)
        except ScenarioError:
            raise
        except ContractError:
            raise ScenarioError("Invalid configuration, policy or plan encoding") from None
        self._state = State.CREATED
        self._reason = "created"
        self._events = []
        self._completed = []
        self._workspaces = set()
        self._tried_trees = set()
        self._approved = self._reviewed = self._busy = False
        self._challenge = None
        self._stage_id = self._attempt_id = None
        self._parent = baseline_digest
        self._artifacts = {}
        self._verified = None
        self._record("CREATED")

    def snapshot(self) -> dict:
        """Return detached metadata only; no goal, paths or untrusted port messages."""
        return {
            "task_id": self._id, "source_commit": self._context["source_commit"],
            "plan_digest": self._context["plan_digest"], "state": self._state,
            "reason": self._reason, "challenge": self._challenge,
            "completed_stages": tuple(self._completed),
            "events": tuple(deepcopy(self._events)), "artifacts": dict(self._artifacts),
        }

    def _record(self, kind: str, **fields) -> None:
        self._events.append({
            "seq": len(self._events) + 1, "state": self._state, "kind": kind,
            "stage_id": self._stage_id, "attempt_id": self._attempt_id, **fields,
        })

    def _move(self, target: State, reason: str, **facts) -> None:
        validate_transition(self._state, target, {
            "approval_required": self._approval, "approved": self._approved,
            "review_required": self._review, "reviewed": self._reviewed, **facts,
        })
        self._state, self._reason = target, reason
        self._record("TRANSITION", reason=reason)

    def _invoke(self, request: Request) -> dict | None:
        action = request.action
        # The execute reservation includes stopping writers, even on an
        # ambiguous reply. No new productive operation can skip its own guard.
        if action != "freeze":
            try:
                allowed = self._ports.guard(deepcopy(request))
            except Exception:
                allowed = False
            if allowed is not True:
                target = State.FAILED if self._state is State.REVIEW_REQUIRED else State.PAUSED
                raise _Halt(target, "guard_refused")
        self._record("INTENT", action=action, request_id=request.request_id,
                     input_digest=request.input_digest)
        try:
            reply = getattr(self._ports, action)(deepcopy(request))
        except Exception:
            reply = None
        if action == "execute" and reply is None:
            self._record("LOOKUP", request_id=request.request_id)
            try:
                reply = self._ports.lookup(deepcopy(request))
            except Exception:
                reply = None
        return reply

    def _call(self, action: str, data: dict, fields: tuple[str, ...]) -> dict:
        payload = {**self._context, **data}
        input_digest = digest([action, self._attempt_id, payload])
        request = Request(action, self._id, self._stage_id, self._attempt_id,
                          digest([self._identity, action, self._attempt_id, input_digest]),
                          input_digest, payload)
        reply = self._invoke(request)
        ref = request.reference()
        try:
            _shape(reply, (*ref, *fields))
            for key, expected in ref.items():
                _require(type(reply[key]) is str and reply[key] == expected, "Wrong receipt")
            values = {key: reply[key] for key in fields}
            # Accept exact builtin values and the two A009 enum types only.
            for key, value in values.items():
                if key == "results":
                    _shape(value, data["required_checks"])
                    _require(all(type(v) is CheckStatus for v in value.values()),
                             "Invalid verification status")
                    values[key] = {check: value[check] for check in data["required_checks"]}
                elif key == "artifacts":
                    names = ("changes.patch", "tests.log", "result.json")
                    _shape(value, names)
                    values[key] = {name: _sha(value[name]) for name in names}
                elif key == "next_state":
                    _require(type(value) is State and value in (
                        State.VERIFYING, State.CANCELLED, State.FAILED, State.NEEDS_INPUT,
                    ), "Invalid execution outcome")
                elif key.endswith("_digest"):
                    _sha(value)
                elif key in ("workspace_id", "source_commit"):
                    _text(value, identifier=True)
                elif key in ("test_count", "skipped_count"):
                    _require(type(value) is int and 0 <= value < 2**63, "Invalid test count")
                else:
                    _flag(value)
            receipt = digest([ref, values])
        except ContractError:
            target = State.NEEDS_INPUT if action == "execute" else State.FAILED
            raise _Halt(target, action + "_invalid_or_missing") from None
        self._record("ACKNOWLEDGED", action=action, request_id=request.request_id,
                     input_digest=input_digest, receipt_digest=receipt,
                     result_digest=values.get("result_digest"))
        return values

    def _attempt(self, stage: dict, number: int, repair: dict, checks: tuple) -> dict:
        inputs = {
            "stage": stage, "number": number, "parent_digest": self._parent,
            "repair": repair, "required_checks": checks,
        }
        prepared = self._call("prepare", inputs, (
            "workspace_id", "source_commit", "baseline_digest", "parent_digest",
            "isolated", "scope_valid",
        ))
        workspace = prepared["workspace_id"]
        if (not prepared["isolated"] or not prepared["scope_valid"]
                or workspace in self._workspaces
                or prepared["source_commit"] != self._context["source_commit"]
                or prepared["baseline_digest"] != self._context["baseline_digest"]
                or prepared["parent_digest"] != self._parent):
            raise _Halt(State.FAILED, "invalid_workspace")
        self._workspaces.add(workspace)
        self._move(State.RUNNING, "running")
        work = {**inputs, "workspace_id": workspace}
        dispatch = {**work, "reserved_actions": ("execute", "lookup", "freeze")}
        try:
            execution = self._call("execute", dispatch, ("next_state", "result_digest"))
        except _Halt as stop:
            if stop.state is not State.NEEDS_INPUT:
                raise
            execution = None

        # Even cancellation or a lost dispatch reply must close the write side.
        try:
            frozen = self._call("freeze", {**work, "execution": execution}, (
                "writers_stopped", "frozen", "candidate_digest", "patch_digest",
            ))
            if not frozen["writers_stopped"] or not frozen["frozen"]:
                raise _Halt(State.FAILED, "candidate_not_frozen")
        except _Halt:
            if execution is None or execution["next_state"] is State.NEEDS_INPUT:
                raise _Halt(State.NEEDS_INPUT, "dispatch_and_freeze_unconfirmed") from None
            raise
        if execution is None:
            raise _Halt(State.NEEDS_INPUT, "dispatch_unconfirmed")
        if execution["next_state"] is not State.VERIFYING:
            raise _Halt(execution["next_state"], "execution_stopped")
        candidate = frozen["candidate_digest"]
        # A -> B -> A is still a repeated failed candidate within this
        # stage. A different stage may legitimately keep the same tree.
        tree = (self._stage_id, candidate)
        if repair and tree in self._tried_trees:
            raise _Halt(State.FAILED, "repair_unchanged")
        self._tried_trees.add(tree)
        writable = stage["grants"]["editable"] or stage["grants"]["creatable"]
        if not writable and candidate != self._parent:
            raise _Halt(State.FAILED, "read_only_modified")
        self._move(State.VERIFYING, "verifying", writers_stopped=frozen["writers_stopped"],
                   frozen=frozen["frozen"])
        binding = Binding(
            task_id=self._id, stage_id=self._stage_id, attempt_id=self._attempt_id,
            source_commit=prepared["source_commit"], baseline=prepared["baseline_digest"],
            image_id=self._context["image_id"], plan_digest=self._context["plan_digest"],
            policy_digest=self._context["policy_digest"], checks_digest=digest(checks),
            verifier_digest=self._context["verifier_digest"], candidate_digest=candidate,
            patch_digest=frozen["patch_digest"],
        )
        binding_data = asdict(binding)
        bound = {
            "workspace_id": workspace, "binding": binding_data,
            "binding_digest": digest(binding_data), "result_digest": execution["result_digest"],
            "required_checks": checks, "stages": self._stages[:len(self._completed) + 1],
        }
        proof = self._call("verify", bound, (
            "binding_digest", "results", "tests_digest", "test_count", "skipped_count",
            "criteria_met", *_PROOFS,
        ))
        if (proof["binding_digest"] != bound["binding_digest"]
                or proof["test_count"] == 0 or proof["skipped_count"] != 0
                or not all(proof[k] for k in _PROOFS if k != "replay_passed")):
            raise _Halt(State.FAILED, "verification_invalid")
        self._record("CHECKS", results=proof["results"], test_count=proof["test_count"],
                     tests_digest=proof["tests_digest"], binding_digest=bound["binding_digest"])
        self._parent = candidate
        return {**bound, "proof": proof, "writers_stopped": frozen["writers_stopped"],
                "frozen": frozen["frozen"]}

    def _execute_plan(self) -> None:
        # A030 sees the complete frontier, including failed attempts. It
        # selects at most one step; A011 and the port guards still decide
        # whether that step may run. A plan decision applies to all stages.
        plan = tuple(Stage(
            step["stage_id"], step["dependencies"], step["required_checks"],
            step["max_attempts"], self._approval,
        ) for step in self._stages)
        latest = {step.stage_id: None for step in plan}
        checks = set()
        repair = {}
        retry_for = None
        while True:
            pos = len(self._completed)
            stage = self._stages[pos] if pos < len(plan) else None
            choice = next_stage(
                plan, latest, state=self._state, retry_for=retry_for,
                approved_for=stage["stage_id"] if self._approved and stage else None,
            )
            if choice.action is Action.ALL_VERIFIED:
                _require(stage is None and self._verified is not None, "Incomplete plan")
                break
            if choice.action is Action.STOP and choice.reason == "ATTEMPTS_EXHAUSTED":
                raise _Halt(State.FAILED, "attempts_exhausted")
            expected = Action.RETRY if repair else Action.START
            _require(stage is not None and choice.stage_id == stage["stage_id"]
                     and choice.action is expected and type(choice.number) is int,
                     "Preparation was not authorized")
            self._stage_id = choice.stage_id
            number = choice.number
            self._attempt_id = digest([self._identity, self._stage_id, number])
            checks.update(stage["required_checks"])
            self._move(State.PREPARING, "repair" if repair else "preparing",
                       next_stage_ready=choice.action is Action.START,
                       retry_authorized=choice.action is Action.RETRY)
            verified = self._attempt(stage, number, repair, tuple(sorted(checks)))
            proof = verified["proof"]
            statuses = proof["results"]
            if any(status not in (CheckStatus.PASSED, CheckStatus.FAILED)
                   for status in statuses.values()):
                raise _Halt(State.FAILED, "mandatory_check_unconfirmed")
            failed = tuple(key for key, status in statuses.items() if status is CheckStatus.FAILED)
            if not failed and (not proof["criteria_met"] or not proof["replay_passed"]):
                raise _Halt(State.FAILED, "criteria_or_replay_failed")
            # A regression in *any* cumulative check fails this attempt,
            # even if this stage's own checks all passed.
            latest[self._stage_id] = Attempt(
                self._stage_id, self._attempt_id, number, "FAILED" if failed else "SUCCEEDED",
                binding_current=proof["binding_current"], results=tuple(statuses.items()),
            )
            if failed:
                retry_for = self._attempt_id
                repair = {"failed_checks": failed, "tests_digest": proof["tests_digest"]}
                continue
            retry_for, repair = None, {}
            self._completed.append(self._stage_id)
            self._record("STAGE_VERIFIED", binding_digest=verified["binding_digest"])
            self._verified = verified

        if self._review:
            self._wait(State.REVIEW_REQUIRED, "review_required", self._verified)
        else:
            self._finish()

    def _finish(self) -> None:
        verified = self._verified
        proof = verified["proof"]
        exported = self._call("export", verified,
                              ("binding_digest", "binding_current", "artifacts_valid", "artifacts"))
        artifacts = exported["artifacts"]
        if (not exported["artifacts_valid"] or not exported["binding_current"]
                or exported["binding_digest"] != verified["binding_digest"]
                or artifacts["changes.patch"] != verified["binding"]["patch_digest"]
                or artifacts["tests.log"] != proof["tests_digest"]):
            raise _Halt(State.FAILED, "export_invalid")
        self._move(
            State.COMPLETED, "completed", cancelled=False,
            writers_stopped=verified["writers_stopped"], frozen=verified["frozen"],
            artifacts_valid=exported["artifacts_valid"],
            all_stages_done=len(self._completed) == len(self._stages),
            required_checks=verified["required_checks"], results=proof["results"],
            **{name: proof[name] for name in _PROOFS},
        )
        self._artifacts = artifacts

    def _wait(self, target: State, reason: str, evidence: object) -> None:
        self._challenge = digest([self._identity, target, evidence])
        self._move(target, reason)

    def _run(self, decision: Decision | None, cancel: bool) -> None:
        if decision is not None:
            if (self._state not in _WAIT or type(decision) is not Decision
                    or type(decision.challenge) is not str or decision.challenge != self._challenge
                    or type(decision.accepted) is not bool or cancel):
                raise DecisionError("No matching pending decision")
        if cancel and self._state not in (State.CANCELLED, State.FAILED, State.COMPLETED):
            self._challenge = None
            self._move(State.CANCELLED, "cancelled")
            return
        if self._state in _STOP:
            return
        if self._state is State.CREATED:
            self._move(State.ANALYZING, "analysis_bound")
            if self._needs_input:
                self._move(State.NEEDS_INPUT, "goal_needs_input")
                return
            self._move(State.PLANNING, "plan_validated")
            if self._approval:
                self._wait(State.APPROVAL_REQUIRED, "approval_required", self._stages)
                return
        if self._state in _WAIT:
            if decision is None:
                return
            self._record("DECISION", challenge=self._challenge, accepted=decision.accepted)
            self._challenge = None
            if not decision.accepted:
                self._move(State.CANCELLED, "decision_refused")
                return
            if self._state is State.REVIEW_REQUIRED:
                self._reviewed = True
                self._finish()
                return
            self._approved = True
        self._execute_plan()


def run_sequential(
    scenario: Scenario, *, decision: Decision | None = None, cancel: bool = False,
) -> dict:
    """Advance to a gate, stop or completion. Repeated reads do not invoke ports.

    Raises ScenarioError for invalid use and DecisionError for a stale decision.
    Operational failures are returned as states with stable, sanitized reasons.
    PAUSED and NEEDS_INPUT require external reconciliation, never resubmission.
    Returns the task ID, commit and plan digest, A009 state and reason,
    challenge for a pending decision (otherwise None), completed stage IDs,
    ordered events and, only on success, the three artifact digests.
    """
    _require(type(scenario) is Scenario and type(cancel) is bool, "Invalid scenario or cancel")
    _require(not scenario._busy, "The scenario is already running")
    scenario._busy = True
    try:
        try:
            scenario._run(decision, cancel)
        except _Halt as stop:
            scenario._move(stop.state, stop.reason)
        except DecisionError:
            raise
        except ContractError:
            scenario._move(State.FAILED, "invalid_transition_or_binding")
        except BaseException:
            # An interrupted in-memory attempt may have produced a side effect.
            # Do not let a subsequent call enter the plan from its beginning.
            if scenario._state not in _STOP:
                scenario._move(State.FAILED, "interrupted")
            raise
        return scenario.snapshot()
    finally:
        scenario._busy = False
