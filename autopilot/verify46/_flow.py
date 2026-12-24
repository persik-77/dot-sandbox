"""A065–A074: single-owner, offline verification of one approved stage.

The coordinator supplies A032 workspaces, protected pins and local independent
observers, not data parsed out of an executor's reply. Ports are trusted code:
challenges prevent accidental stale replies, not a dishonest verifier. There is
no file, process or network capability in a run request.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import time

from autopilot.contracts import Binding, CheckStatus, digest, new_id
from autopilot.workspace_tree import Workspace

from ._export import publish
from ._patch import baseline, changes, fingerprint, freeze, verify_patch
from ._schema import (VerificationError, catalog, checks_digest, count, encode,
                      fresh_challenge, hash_id, identifier, pinned, raw_hash, require)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Trusted, complete inventories of selected regular files: path -> (bytes, executable).

    The observer must reject symlinks, hardlinks, specials and omissions at
    acquisition. It must attest actual isolation and freshness, not just echo a
    requested state. store_id identifies a dedicated private artifact store
    outside source, workspace and checks by (st_dev, st_ino). No original
    project path is ever sent to the runner.
    """
    workspace_id: str
    source_commit: str
    original: dict = field(repr=False)
    candidate: dict = field(repr=False)
    protected: dict = field(repr=False)
    isolated: bool
    original_read_only: bool
    protected_read_only: bool
    writers_stopped: bool
    frozen: bool
    cancelled: bool
    store_id: tuple[int, int]


@dataclass(frozen=True, slots=True)
class Replay:
    """A fresh copy must be reconstructed using only this preimage and patch."""
    request_id: str
    binding_digest: str
    baseline: tuple = field(repr=False)
    patch: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class Applied:
    request_id: str
    binding_digest: str
    clean_apply: bool
    files: dict = field(repr=False)


@dataclass(frozen=True, slots=True)
class Run:
    request_id: str
    binding_digest: str
    phase: str
    check_id: str
    image_id: str
    verifier_digest: str
    files: tuple = field(repr=False)
    protected: tuple = field(repr=False)


@dataclass(frozen=True, slots=True)
class Receipt:
    """A trusted check harness must report identities, not a parsed stdout total."""
    request_id: str
    binding_digest: str
    check_id: str
    exit_code: int
    test_count: int
    skipped_count: int
    cases: tuple[tuple[str, CheckStatus], ...]


@dataclass(frozen=True, slots=True)
class Attempt:
    binding: Binding
    results: tuple[tuple[str, CheckStatus], ...]
    tests_digest: str

    @property
    def passed(self):
        return bool(self.results) and all(s is CheckStatus.PASSED for _, s in self.results)


@dataclass(frozen=True, slots=True)
class Feedback:
    executor_id: str
    attempt: Attempt
    # Approved reproduction labels only: phase, check ID and failed test ID.
    failures: tuple[tuple[str, str, str], ...]
    remaining_attempts: int


def _call_port(port, *args):
    # A port may itself use VerificationError for private diagnostics. Its
    # exception text is no more trusted than a runner's stdout.
    try:
        return port(*args)
    except Exception:
        raise VerificationError("independent verification unavailable") from None


def _matches(reply, request):
    return (type(reply.request_id) is str and reply.request_id == request.request_id
            and type(reply.binding_digest) is str and reply.binding_digest == request.binding_digest)


def _assess(request, expected, receipt):
    inconclusive = CheckStatus.INCONCLUSIVE, ()
    if receipt is None:
        return CheckStatus.NOT_RUN, ()
    if (type(receipt) is not Receipt or not _matches(receipt, request)
            or type(receipt.check_id) is not str or receipt.check_id != request.check_id
            or type(receipt.exit_code) is not int or receipt.exit_code not in (0, 1)
            or type(receipt.test_count) is not int or receipt.test_count != len(expected)
            or type(receipt.skipped_count) is not int or receipt.skipped_count != 0
            or type(receipt.cases) is not tuple or len(receipt.cases) != len(expected)):
        return inconclusive
    seen = {}
    for pair in receipt.cases:
        if type(pair) is not tuple or len(pair) != 2:
            return inconclusive
        name, status = pair
        if (type(name) is not str or name in seen or type(status) is not CheckStatus
                or status not in (CheckStatus.PASSED, CheckStatus.FAILED)):
            return inconclusive
        seen[name] = status
    if seen.keys() != set(expected):
        return inconclusive
    failed = tuple(case for case in expected if seen[case] is CheckStatus.FAILED)
    if bool(failed) != bool(receipt.exit_code):
        return inconclusive
    return (CheckStatus.FAILED if failed else CheckStatus.PASSED), failed


class Verifier:
    """One sequential task/stage; no implicit dispatch, execution or restart.

    Supply the coordinator's authorized remaining attempt limit (1–3), current
    plan, immutable image and verifier hashes. observe() -> Snapshot;
    replay(Replay) -> Applied; runner(Run) -> Receipt. A fresh retry is allowed
    only after feedback(Feedback) acknowledges delivery with literal True.
    All ports are injected, synchronous, independent local test doubles.
    """

    def __init__(self, *, executor_id, required, protected, plan_digest, image_id,
                 verifier_digest, max_attempts, observe, replay, runner, feedback):
        self._executor = identifier(executor_id)
        self._suites = catalog(required)
        self._protected = freeze(protected)
        self._pin = fingerprint(self._protected)
        self._plan = hash_id(plan_digest)
        self._image = image_id
        self._verifier = hash_id(verifier_digest)
        self._limit = count(max_attempts, 3)
        require(all(callable(port) for port in (observe, replay, runner, feedback)),
                "independent ports required")
        self._observe, self._replay = observe, replay
        self._runner, self._feedback = runner, feedback
        self._scope = self._verified = self._store_id = None
        self._attempts, self._candidates, self._requests = set(), set(), set()
        self._busy, self._ready = False, True

    @contextmanager
    def _operation(self):
        require(not self._busy, "verification already active")
        self._busy = True
        try:
            yield
        except VerificationError:
            raise
        except Exception:
            raise VerificationError("independent verification unavailable") from None
        finally:
            self._busy = False

    def _capture(self, workspace, original):
        snap = _call_port(self._observe)
        require(type(snap) is Snapshot and type(snap.workspace_id) is str
                and snap.workspace_id == workspace.workspace_id, "stale snapshot")
        require(type(snap.source_commit) is str and snap.source_commit == workspace.source_commit,
                "source commit changed")
        require(snap.cancelled is False and all(proof is True for proof in (
            snap.isolated, snap.original_read_only, snap.protected_read_only,
            snap.writers_stopped, snap.frozen)), "isolation or freeze unconfirmed")
        require(type(snap.store_id) is tuple and len(snap.store_id) == 2
                and all(type(n) is int and n >= 0 for n in snap.store_id)
                and self._store_id in (None, snap.store_id), "artifact store changed")
        self._store_id = snap.store_id
        require(freeze(snap.original, workspace.workspace_bytes) == original,
                "source files changed")
        require(freeze(snap.protected) == self._protected, "protected checks changed")
        return freeze(snap.candidate, workspace.workspace_bytes)

    def verify(self, workspace: Workspace, *, executor_id: str, patch: bytes) -> Attempt:
        with self._operation():
            require(self._ready and len(self._attempts) < self._limit, "attempt not authorized")
            require(identifier(executor_id) == self._executor, "executor changed")
            started_at_ms = time.time_ns() // 1_000_000
            started = time.monotonic_ns()
            original = baseline(workspace, self._protected)
            scope = digest([workspace.task_id, workspace.stage_id, workspace.source_commit,
                            workspace.baseline_digest, workspace.policy_digest,
                            workspace.editable, workspace.creatable, workspace.workspace_bytes])
            require(self._scope in (None, scope), "stage inputs changed")
            attempt = identifier(workspace.attempt_id)
            require(attempt not in self._attempts, "attempt already consumed")
            self._scope, self._ready, self._verified = scope, False, None
            self._attempts.add(attempt)
            candidate = self._capture(workspace, original)
            verify_patch(patch, changes(workspace, original, candidate),
                         source_commit=workspace.source_commit)
            binding = Binding(workspace.task_id, workspace.stage_id, attempt,
                              workspace.source_commit, workspace.baseline_digest, self._image,
                              self._plan, workspace.policy_digest, checks_digest(self._suites, self._pin),
                              self._verifier, fingerprint(candidate), raw_hash(patch))
            key = pinned(binding)
            require(binding.candidate_digest not in self._candidates, "unchanged repair")
            self._candidates.add(binding.candidate_digest)

            def current():
                require(self._capture(workspace, original) == candidate, "candidate changed")

            replay = Replay(fresh_challenge(new_id(), self._requests), key, original, patch)
            applied = _call_port(self._replay, replay)
            require(type(applied) is Applied and _matches(applied, replay)
                    and applied.clean_apply is True, "clean patch replay unconfirmed")
            rebuilt = freeze(applied.files, workspace.workspace_bytes)
            require(rebuilt == candidate, "patch replay differs from candidate")
            current()
            rows, failures, results = [], [], {}
            for phase, tree in (("candidate", candidate), ("replay", rebuilt)):
                for name, cases in self._suites.items():
                    token = fresh_challenge(new_id(), self._requests)
                    request = Run(token, key, phase, name, self._image,
                                  self._verifier, tree, self._protected)
                    try:
                        reply = self._runner(request)
                    except Exception:
                        status, failed = CheckStatus.UNAVAILABLE, ()
                    else:
                        status, failed = _assess(request, cases, reply)
                    current()
                    results[name] = status
                    failures.extend((phase, name, case) for case in failed)
                    row = {"phase": phase, "check_id": name, "status": status.value,
                           "request_id": request.request_id, "failed": failed}
                    if status in (CheckStatus.PASSED, CheckStatus.FAILED):
                        row.update(cases=cases, test_count=reply.test_count,
                                   skipped_count=reply.skipped_count, exit_code=reply.exit_code)
                    rows.append(row)
                if any(s is not CheckStatus.PASSED for s in results.values()):
                    break

            log = encode({"binding_digest": key, "runs": rows})
            result = Attempt(binding, tuple(results.items()), raw_hash(log))
            remaining = self._limit - len(self._attempts)
            if result.passed:
                verified_at_ms = time.time_ns() // 1_000_000
                elapsed_ms = (time.monotonic_ns() - started) // 1_000_000
                # Review reconstructs the start by subtraction. Neither fractional
                # milliseconds nor a forward clock step may make it look newer.
                self._verified = (binding, patch, log, current, {
                    "verified_at_ms": verified_at_ms,
                    "elapsed_ms": max(elapsed_ms, verified_at_ms - started_at_ms),
                    "attempt_number": len(self._attempts), "max_attempts": self._limit,
                    "workspace_bytes": workspace.workspace_bytes,
                })
            elif failures and remaining and all(
                    s in (CheckStatus.PASSED, CheckStatus.FAILED) for s in results.values()):
                message = Feedback(self._executor, result, tuple(failures), remaining)
                require(_call_port(self._feedback, message) is True,
                        "repair delivery unconfirmed")
                self._ready = True
            return result

    def export(self, parent: Path, *, binding: Binding) -> Path:
        """Publish a verified attempt once, after a fresh independent observation."""
        with self._operation():
            require(self._verified is not None, "no verified attempt")
            expected, patch, log, current, metadata = self._verified
            require(pinned(binding) == pinned(expected), "stale export binding")
            # An interrupted publication needs reconciliation, not a blind retry.
            self._verified = None
            current()
            return publish(parent, expected, patch, log, self._suites, self._pin,
                           metadata, current, self._store_id)
