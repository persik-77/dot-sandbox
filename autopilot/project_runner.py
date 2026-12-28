"""Configured offline project runner for the local Autopilot queue."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext

import core
import policy
from autopilot import task_journal, task_ownership, direct_config, goal_parser, workspace_tree, job_container, release
from autopilot.contracts import CheckStatus, ConflictError, State, digest, new_id
from autopilot.job_container import require
from autopilot.verify46 import _patch


_GIT_ENV = {'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_ALLOW_PROTOCOL': '', 'GIT_NO_LAZY_FETCH': '1', 'GIT_OPTIONAL_LOCKS': '0',
            'GIT_LITERAL_PATHSPECS': '1', 'GIT_NO_REPLACE_OBJECTS': '1'}


def _git(cwd, *args, data=None, deadline=None):
    return sp.check_output(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                            *args], env=_GIT_ENV, input=data, stderr=sp.DEVNULL, cwd=cwd, timeout=job_container.time_left(deadline))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _check_source(body, path=None):
    if path is None:
        policy.scan(body)
    else:
        policy.scan_file(path, body)
    require(not re.search(rb'(?im)^\s*[A-Z0-9_]*(?:API[_-]?KEY|ACCESS[_-]?TOKEN|PASSWORD|CLIENT[_-]?SECRET|BOT[_-]?TOKEN)\s*[:=]\s*\S+', body))


def _folder_snapshot(plan, deadline):
    root = Path(plan['source'])
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir())
    require(not os.path.lexists(root/'.git'))
    files = {}
    remaining = job_container.MAX_BYTES
    for path in plan['files']:
        parts = Path(path).parts
        require(parts and not Path(path).is_absolute() and '..' not in parts)
        fd = os.open('/', os.O_DIRECTORY | os.O_RDONLY)
        try:
            for name in (*root.parts[1:], *parts[:-1]):
                child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= remaining)
            with os.fdopen(os.open(parts[-1], os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY,
                                   dir_fd=fd), 'rb') as handle:
                require(os.path.samestat(info, os.fstat(handle.fileno())))
                body = handle.read(remaining + 1)
                after = os.fstat(handle.fileno())
                require(len(body) == info.st_size and after.st_ctime_ns == info.st_ctime_ns)
        finally:
            os.close(fd)
        _check_source(body, path)
        remaining -= len(body)
        files[path] = (body, bool(info.st_mode & 0o111))
    for path in plan['create']:
        require(not os.path.lexists(root/path) and (root/path).resolve() == root/path)
    frozen = _patch.freeze(files)
    require(not Path(tempfile.gettempdir()).resolve().is_relative_to(root))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)/'snapshot'
        job_container.materialize(work, frozen)
        _git(work, 'init', '-q', '--template=', '--object-format=sha1', deadline=deadline)
        if files:
            _git(work, 'add', '-f', '--', *files, deadline=deadline)
        tree = _git(work, 'write-tree', deadline=deadline).strip()
        identity = b'Sandbox <snapshot@example.invalid> 1000000000 +0000'
        raw = (b'tree ' + tree + b'\nauthor ' + identity + b'\ncommitter ' + identity +
               b'\n\nFolder snapshot\n')
        commit = _git(work, 'hash-object', '-t', 'commit', '--stdin',
                      data=raw, deadline=deadline).decode().strip()
    return commit, frozen


def _snapshot(plan, deadline=None):
    if plan.get('source_kind') == 'folder':
        return _folder_snapshot(plan, deadline)
    repo = Path(plan['source'])
    require(repo.is_absolute() and repo.resolve(strict=True) == repo and
            (repo/'.git').is_dir() and not (repo/'.git').is_symlink())
    commit = _git(repo, 'rev-parse', '--verify', 'HEAD^{commit}', deadline=deadline).decode().strip()
    require(re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', commit))
    files = {}
    total = 0
    for path in plan['files']:
        body, mode, _ = policy.read_member(repo, path)
        require(len(body) <= job_container.MAX_BYTES - total)
        _check_source(body, path)
        total += len(body)
        oid = _patch._blob_id(body, len(commit))
        expected = (b'100755' if mode else b'100644') + b' blob ' + oid + b'\t' + path.encode() + b'\0'
        require(_git(repo, 'ls-tree', '-z', commit, '--', path, deadline=deadline) == expected)
        files[path] = (body, mode)
    for path in plan['create']:
        require(not os.path.lexists(repo/path) and (repo/path).resolve() == repo/path
                and not _git(repo, 'ls-tree', '-z', commit, '--', path, deadline=deadline))
    return commit, _patch.freeze(files)


def _argv(values):
    require(type(values) is list and 1 <= len(values) <= 128 and
            all(type(v) is str and v and '\0' not in v for v in values))


def _unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def configure(raw, config_path, state_root, profile, mode, merge=False):
    plan: dict = json.loads(raw.decode(), object_pairs_hook=_unique)
    required = {'source', 'image', 'files', 'editable', 'executor', 'checks'}
    require(type(plan) is dict and required <= plan.keys() <= required | {
        'create', 'prepare', 'build', 'attempts', 'timeout', 'regression', 'display_hash', 'source_kind', 'trusted',
        'delete', 'tests', 'resources'})
    # Only a plan can add its own integration step.
    require(merge or plan['executor'] != 'merge')
    if 'resources' in plan:
        require('trusted' in plan)
        plan['resources'] = job_container.expand(plan['resources'])
    bounds = job_container.limits(plan)
    require(plan.get('source_kind', 'git') in ('git', 'folder'))
    require(mode in ('Standard', 'Custom'))
    repo = Path(plan['source'])
    require(not config_path.resolve().is_relative_to(repo) and not state_root.resolve().is_relative_to(repo))
    require(re.fullmatch('sha256:[a-f0-9]{64}', plan['image']))
    for key in ('prepare', 'build', 'create'):
        plan.setdefault(key, [])
    for key in ('files', 'editable', 'create'):
        workspace_tree._names(plan[key], scope=True)
        for path in plan[key]:
            policy.scan_file(path, b'')
    for key in ('delete', 'tests'):
        if key in plan:
            workspace_tree._names(plan[key], scope=True)
    removable, tests = plan.get('delete', []), plan.get('tests', [])
    require(set(plan['editable']) <= set(plan['files']) and set(removable) <= set(plan['files'])
            and (plan['editable'] or plan['create'] or removable))
    require(set(tests) <= set(plan['editable'] + plan['create']) and (not tests or 'trusted' in plan))
    require(not set(plan['files']).intersection(plan['create']))
    workspace_tree._check_tree(tuple(plan['files'] + plan['create']), ())
    require(len(plan['files']) + len(plan['create']) <= bounds['files'] or 'resources' not in plan)
    direct = plan['executor'] == 'direct'
    if plan['executor'] == 'mcp':
        require('trusted' in plan and 'display_hash' not in plan)
    elif direct:
        require(re.fullmatch('[a-f0-9]{64}', plan['display_hash']))
    else:
        require('display_hash' not in plan)
        if not merge:
            _argv(plan['executor'])
    for key in ('prepare', 'build'):
        require(type(plan[key]) is list and len(plan[key]) <= 8)
        for step in plan[key]:
            _argv(step)
    require(type(plan['checks']) is list and 1 <= len(plan['checks']) <= 16)
    ids = set()
    for check in plan['checks']:
        if not isinstance(check, dict):
            raise ValueError('Expected a check')
        if 'profile' in check:
            require(check.keys() == {'id', 'profile'} and check['profile'] in job_container.PROFILES)
        else:
            require({'id', 'argv', 'stdout'} <= check.keys() <= {'id', 'argv', 'stdout', 'failure'})
            _argv(check['argv'])
        name = core.name(check['id'])
        require(name not in ids)
        ids.add(name)
        for key in ('stdout', 'failure'):
            if key in check:
                require(type(check[key]) is str and check[key].strip())
    cap = direct_config.effective_limits(profile, {})['attempts_per_stage']
    for name, limit in [('attempts', cap), ('timeout', bounds['timeout_s'])]:
        require(type(plan.setdefault(name, limit)) is int and 1 <= plan[name] <= limit)
    require(type(plan.setdefault('regression', False)) is bool)
    policy.scan(json.dumps(plan, ensure_ascii=False).encode())
    for value in ([] if type(plan['executor']) is str else [plan['executor']]) + plan['prepare'] + plan['build'] + [
            x['argv'] for x in plan['checks'] if isinstance(x, dict) and 'argv' in x]:
        for arg in value:
            policy.scan(arg.encode())
    commit, tree = _snapshot(plan)
    require(sum(len(body) for _, body, _ in tree) <= bounds['source_bytes'])
    if 'trusted' in plan:
        plan['trusted'] = _grants().bind(plan, tree)
    return dict(plan, commit=commit, baseline=_patch.fingerprint(tree))


def _grants():
    # The registry ships only with the full source.
    from sandbox_next import project_grant
    return project_grant


def _manual(plan):
    """Work that the offline queue must not start on its own."""
    return plan['executor'] in ('direct', 'mcp')


def _pin(plan):
    pinned = {'plan_digest': digest(plan), 'direct': _manual(plan)}
    return dict(pinned, session='mcp') if plan['executor'] == 'mcp' else pinned


def pin(db, directory, tid, plan, fence):
    if 'trusted' in plan and 'operator' not in plan:
        _grants().claim(plan, tid)
    core.atomic_json(core.private(directory/'plans')/(tid+'.json'), plan)
    with task_journal.transaction(db):
        now = release._clock()
        task_ownership.assert_fence(db, fence, now)
        task_journal.append_event(db, tid, 'PROJECT_PIN', _pin(plan), now)


def _load(directory, tid, events):
    pins = [e.payload for e in events if e.kind == 'PROJECT_PIN']
    require(len(pins) == 1)
    release._private_directory(directory/'plans')
    plan = json.loads(core.bounded_read(directory/'plans'/(tid+'.json'), 131072,
                                        owner=os.getuid(), private_file=True))
    require(pins == [_pin(plan)])
    return plan


def _original(plan, deadline=None):
    commit, tree = _snapshot(plan, deadline)
    require(commit == plan['commit'] and _patch.fingerprint(tree) == plan['baseline'])
    return tree


def _changes(plan, original, candidate, start=None):
    """Return every path that differs from the source. A task may change only its own scope."""
    old, new, base = ({p: (body, mode) for p, body, mode in tree}
                      for tree in (original, candidate, start or original))
    changed = {}
    for path in sorted(old.keys() | new.keys() | base.keys()):
        now = new.get(path)
        if now != base.get(path):
            if now is None:
                require(path in plan.get('delete', ()))
            elif path in base:
                require(path in plan['editable'] + plan['create'] and base[path][1] == now[1])
            else:
                require(path in plan['create'] and not now[1])
        if now != old.get(path):
            changed[path] = (old.get(path), now and now[0])
    require(changed)
    return changed


def _replay(plan, original, candidate, deadline=None, start=None):
    def git(*args, **kwargs):
        return _git(*args, deadline=deadline, **kwargs)
    # No repository hooks, filters, config, symlinks or caller-selected patch metadata.
    old = {p: (body, mode) for p, body, mode in original}
    new = {p: (body, mode) for p, body, mode in candidate}
    changed = _changes(plan, original, candidate, start)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)/'replay'
        job_container.materialize(work, original)
        git(work, 'init', '-q', '--template=', '--object-format=' + ('sha1' if len(plan['commit']) == 40 else 'sha256'))
        git(work, 'add', '-f', '--', *old)
        for path in changed:
            dest = work/path
            if path not in new:
                dest.unlink()
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(new[path][0])
            dest.chmod(0o755 if new[path][1] else 0o644)
            if path not in old:
                git(work, 'add', '-f', '-N', '--', path)
        patch = git(work, 'diff', '--full-index', '--no-ext-diff', '--no-textconv', '--no-renames')
        _patch.verify_patch(patch, changed, source_commit=plan['commit'])
        clean = Path(tmp)/'clean'
        job_container.materialize(clean, original)
        git(clean, 'init', '-q', '--template=')
        git(clean, 'apply', '--whitespace=nowarn', '-', data=patch)
        require(not any(os.path.lexists(clean/p) for p in old.keys() - new.keys()))
        replay = _patch.freeze({p: ((clean/p).read_bytes(), bool((clean/p).stat().st_mode & 0o111)) for p in new})
        require(replay == candidate)
        return patch, replay, sorted(changed)


def _export(directory, tid, report, patch, log):
    policy.patch_scan(patch)
    policy.scan(log, path='tests.log')
    root = core.private(directory/'exports')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        for name, data in [('changes.patch', patch), ('tests.log', log)]:
            with (stage/name).open('xb') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        core.atomic_json(stage/'result.json', report)
        require(not (root/tid).exists())
        stage.rename(root/tid)
    _validate(directory, tid, digest(report))


def _validate(directory, tid, expected):
    root = directory/'exports'/tid
    release._private_directory(root.parent)
    release._private_directory(root)
    def read(name):
        return core.bounded_read(root/name, policy.MAX_FILE, owner=os.getuid(), private_file=True)
    report = json.loads(read('result.json'))
    patch, log = read('changes.patch'), read('tests.log')
    policy.patch_scan(patch)
    policy.scan(log, path='tests.log')
    require(report['task_id'] == tid and digest(report) == expected and
            _sha(patch) == report['patch_sha256'] and _sha(log) == report['log_sha256'])


def verified(directory, tid, events):
    receipts = [e.payload for e in events if e.kind == 'PROJECT_EXPORTED']
    try:
        receipt, = receipts
        _validate(directory, tid, receipt['report_digest'])
        _original(_load(directory, tid, events))
        return True
    except (ValueError, KeyError, TypeError, OSError, sp.SubprocessError):
        return False


def _driver(display_hash):
    from importlib.util import module_from_spec, spec_from_file_location
    path = Path(__file__).resolve().parents[1]/'provider061'/'transport.py'
    require(path.resolve(strict=True) == path)
    perf = path.with_name('performance070.py')
    require(perf.resolve(strict=True) == perf)
    spec = spec_from_file_location('provider061.transport', path)
    if spec is None or spec.loader is None:
        raise ValueError('Missing transport')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Accessible(display_hash)


def _public_output(data):
    """Bounded text for the worker. Anything that looks like a secret is withheld whole."""
    text = ''.join(c for c in data.decode(errors='replace') if c.isprintable() or c in '\n\t')
    try:
        _check_source(text.encode())
    except ValueError:
        return '[Output withheld: it looked like it contained a secret.]'
    return text[-4000:]


class Job:
    """One pinned task. The queue and the Native MCP session share every guard and the export path."""

    def __init__(self, db, directory, tid):
        self.db, self.directory, self.tid = db, directory, tid
        self.row = release._row(db, tid)
        self.events = task_journal.history(db, tid)
        self.state = State(self.row['state'])
        self.version = self.row['version']
        self.attempts = sum(e.kind == 'PROJECT_INTENT' for e in self.events)
        self.phase = 'reconciliation'
        self.plan: dict = {}
        self.trusted = False
        self.guarded: dict = {}
        self.deadline = 0.0
        self.log: list = []
        self.counts: dict = {}
        self.cancelled = lambda: False
        self.cleared = True

    def load(self):
        self.plan = _load(self.directory, self.tid, self.events)
        self.trusted = 'trusted' in self.plan
        if self.trusted:
            self.guarded = dict(guard=self.active, tid=self.tid)

    def move(self, target, event=None, payload=None, **facts):
        # A crash cannot strand a committed lease between this edge and its event.
        db, tid = self.db, self.tid
        with task_journal.transaction(db):
            now = release._clock()
            fence = task_ownership.claim(db, tid, new_id(), 'local:'+tid, 'queue:'+tid, now, 60000)
            updated = task_journal.transition_locked(db, fence, self.version, target, facts, now)
            if event:
                task_journal.append_event(db, tid, event, payload, now)
            task_ownership.release(db, fence, now)
        self.version, self.state = updated, target

    def active(self):
        if release._row(self.db, self.tid)['version'] != self.version:
            raise ConflictError('Task interrupted')
        require(time.monotonic() < self.deadline and not self.cancelled())
        if self.trusted:
            self.allowed()

    def allowed(self):
        try:
            _grants().check(self.plan, self.tid)
        except Exception:
            self.phase = 'grant'
            raise

    def inherit(self, original):
        """Start from the verified results of earlier steps."""
        self.phase = 'dependency'
        try:
            return _start_tree(self.directory, self.plan, original)
        except MergeConflict as exc:
            self.phase = 'conflict'
            self.note('integrate', 'DENIED', reason='conflict', paths=exc.args[0])
            raise

    def options(self, detail):
        return dict(self.guarded, detail=detail) if self.trusted else {}

    def clear(self):
        """Check the grant, then remove leftover containers even if it is no longer valid.

        Return both answers. An unreachable Docker must not hide a refused grant.
        """
        try:
            self.allowed()
            permitted = True
        except (ValueError, OSError):
            permitted = False
        try:
            job_container.sweep(self.tid)
            self.cleared = True
        except (ValueError, OSError, sp.SubprocessError):
            self.cleared = False
        return permitted, self.cleared

    def note(self, action, outcome, **detail):
        if self.trusted:
            _grants().log(self.plan, self.tid, action, outcome, **detail)

    def isolate(self):
        """Prove the boundary on this host before any project code runs."""
        if self.trusted:
            self.phase = 'isolation'
            job_container.inspect_host(self.deadline)
            self.phase = 'capacity'
            job_container.capacity(self.plan, self.deadline)
            self.phase = 'isolation'
            job_container.probe(self.plan['image'], self.deadline, self.active, self.tid, self.plan)
            self.note('isolation', 'VERIFIED', limits=job_container.limits(self.plan))

    def verify(self, tree, phase, failures=None):
        failed = []
        for check in self.plan['checks']:
            self.active()
            detail: dict = {}
            began = time.monotonic()
            try:
                passed = job_container.run(self.plan, tree, self.deadline, check=check, **self.options(detail))
            except Exception:
                if detail.get('oom'):
                    self.phase = 'limits'
                raise
            result = 'PASSED' if passed else 'FAILED'
            self.log.append(f"{phase} {self.attempts} {check['id']} {result}\n")
            if 'run' in detail:
                self.counts[check['id']] = dict(run=detail['run'], skipped=detail['skipped'])
            self.note('check', result, phase=phase, check=check['id'], attempt=self.attempts,
                      wall_ms=int((time.monotonic()-began)*1000))
            if not passed:
                failed.append(check['id'])
                if failures is not None:
                    failures[check['id']] = _public_output(detail.get('output', b''))
        return failed

    def reproduce(self, start, candidate, failures):
        """Run the new tests without the fix. They must fail there."""
        names = set(self.plan.get('tests', ()))
        if not names:
            return True
        tree = {p: (b, m) for p, b, m in start if p not in names}
        tree.update({p: (b, m) for p, b, m in candidate if p in names})
        if self.verify(_patch.freeze(tree), 'reproduce'):
            return True
        failures['reproduction'] = 'The regression test passes without the fix.'
        return False

    def finish(self, original, candidate, start, attempt_id, patch, replay, changed):
        """Verify the replayed patch, recheck every pin and export exactly once."""
        plan, tid = self.plan, self.tid
        self.phase = 'verification'
        require(not self.verify(replay, 'replay'))
        self.active()
        require(_original(plan, self.deadline) == original)
        data = ''.join(self.log).encode()
        report = dict(task_id=tid, attempt_id=attempt_id, attempts=self.attempts, changed=changed,
                      plan_digest=digest(plan), candidate_digest=_patch.fingerprint(candidate),
                      commit=plan['commit'], image=plan['image'], patch_sha256=_sha(patch),
                      log_sha256=_sha(data), at_ms=release._clock(),
                      version=(Path(__file__).resolve().parents[1]/'VERSION').read_text().strip())
        checks = tuple(c['id'] for c in plan['checks'])
        if self.trusted:
            report.update(status='PASSED', checks=list(checks), tests=self.counts, grant=_grants().summary(plan),
                          deleted=sorted({p for p, _, _ in original} - {p for p, _, _ in candidate}),
                          limits=dict(job_container.limits(plan), timeout_s=plan['timeout'],
                                      attempts=plan['attempts']))
            self.allowed()
        self.phase = 'export'
        frozen = dict(writers_stopped=True, frozen=True)
        with _grants().held(plan, tid) if self.trusted else nullcontext() as registry:
            _export(self.directory, tid, report, patch, data)
            # The registry lock is held here, so check the task itself without the grant.
            if release._row(self.db, tid)['version'] != self.version:
                raise ConflictError('Task interrupted')
            require(time.monotonic() < self.deadline and not self.cancelled())
            if self.trusted:
                _grants().log(plan, tid, 'export', 'PASSED', db=registry, changed=changed,
                              patch_sha256=report['patch_sha256'])
            self.move(State.COMPLETED, 'PROJECT_EXPORTED', {'report_digest': digest(report)},
                      approval_required=False, review_required=False, cancelled=False, **frozen,
                      binding_current=True, source_unchanged=True, scope_valid=True, protected_unchanged=True,
                      suite_valid=True, replay_passed=True, artifacts_valid=True, all_stages_done=True,
                      required_checks=checks, results=dict.fromkeys(checks, CheckStatus.PASSED))

    def hold(self):
        # Before the first attempt nothing was handed out, so a lost runtime is not an uncertain result.
        if (self.trusted and not self.attempts and self.phase in ('reconciliation', 'image', 'isolation', 'capacity', 'verification')
                and not job_container.reachable()):
            self.phase = 'runtime'
        self.move(State.NEEDS_INPUT, 'PROJECT_HOLD', {'attempts': self.attempts, 'phase': self.phase})
        try:
            self.note('hold', 'DENIED', reason=self.phase, attempt=self.attempts,
                      containers_cleared=self.cleared)
        except ValueError:
            pass  # The journal already holds the task. An unreadable registry cannot undo that.

    def summary(self):
        return dict(**release._summary(release._row(self.db, self.tid)), attempts=self.attempts)


class MergeConflict(ValueError):
    """Unrelated steps changed one path in different ways."""


GRANT_REFUSED = ('The grant is revoked, expired or no longer matches the source. '
                 'Issue a new grant and create a new task.')
RUNTIME_LOST = ('Docker is unavailable or a leftover container could not be removed. '
                'Restore access and repeat this command.')
HOLDS = (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, sp.SubprocessError, KeyboardInterrupt)


def _recovered(events):
    """True only when the owner reconciled the task after its last uncertain attempt."""
    last = next((e.kind for e in reversed(events) if e.kind.startswith('PROJECT_')), None)
    return last == 'PROJECT_RECOVERED'


def _run(db, directory, tid, share=False, cancelled=lambda: False):
    job = Job(db, directory, tid)
    job.cancelled = cancelled
    pins = [e.payload for e in job.events if e.kind == 'PROJECT_PIN']
    require(len(pins)==1 and pins[0]['direct'] is share)
    if job.state not in (State.CREATED, State.ANALYZING, State.PLANNING, State.PREPARING,
                         State.RUNNING, State.VERIFYING):
        raise ConflictError('Not queued')
    try:
        job.load()
        plan = job.plan
        require(plan['executor'] != 'mcp')
        permitted, cleared = job.clear() if job.trusted else (True, True)
        job.phase = 'reconciliation'
        # A previous owner may have died after dispatch, verification or export.
        # Never turn an uncertain intent into a fresh offer, even after pause/resume.
        require((not job.attempts and job.state in (State.CREATED, State.ANALYZING, State.PLANNING))
                or (job.trusted and job.state == State.VERIFYING and _recovered(job.events)))
        if not permitted:
            job.phase = 'grant'
        elif not cleared:
            job.phase = 'runtime'
        require(permitted and cleared)
        config, question = release._metadata(directory, job.row, job.events)
        require(not question and config['mode'] in ('Standard', 'Custom'))
        job.deadline = time.monotonic() + plan['timeout']
        if job.state == State.CREATED:
            job.move(State.ANALYZING)
        if job.trusted:
            job.allowed()
        job.phase = 'source'
        original = _original(plan, job.deadline)
        start = original
        job.phase = 'image'
        job_container.inspect_image(plan['image'], job.deadline)
        job.isolate()
        work = None
        if job.trusted:
            start = job.inherit(original)
            merged = start
            if plan['executor'] == 'merge':
                # The integration owns every change of the plan, so it is checked against the source.
                start = original
            work = _work(directory, tid, create=True)
            work.start(start)
        base = work.tree() if work else original
        job.phase = 'verification'
        if job.state == State.ANALYZING:
            job.move(State.PLANNING)
        failures: dict = {}
        failed = job.verify(start, 'baseline', failures) if plan['regression'] else []
        require(not plan['regression'] or failed or plan.get('tests'))
        goal = core.bounded_read(directory/'goals'/(tid+'.txt'), 16384, private_file=True).decode()
        require([e.payload['goal_digest'] for e in job.events if e.kind == 'LOCAL_GOAL_PINNED'] ==
                [goal_parser.parse_goal(goal).goal_digest])
        policy.scan(goal.encode())
        if share:
            from host_setup.file_review import review_blobs
            require(sys.stdin.isatty() and sys.stdout.isatty())
            print('Direct Dot task:', tid, 'goal:', json.dumps(goal), 'create:', json.dumps(plan['create']))
            reviewed = review_blobs(plan['source'], original, required=plan['files'], profile='autopilot',
                                    editable=plan['editable'], checks=[c['id'] for c in plan['checks']],
                                    recipient='Dot-Direct:'+plan['display_hash'])
            require(reviewed.files == original)
        seen: set = set()
        while job.attempts < plan['attempts']:
            job.active()
            job.move(State.PREPARING, approval_required=False, retry_authorized=bool(job.attempts))
            job.attempts += 1
            attempt_id = new_id()
            job.move(State.RUNNING, 'PROJECT_INTENT', {'attempt_id': attempt_id, 'plan_digest': digest(plan)},
                     approval_required=False)
            request = dict(goal=goal, attempt=job.attempts, attempt_id=attempt_id, failed=failed,
                           editable=plan['editable'], create=plan['create'])
            if work:
                request.update(delete=plan.get('delete', []), tests=plan.get('tests', []), failures=failures)
            job.phase = 'execution'
            job.active()
            require(_original(plan, job.deadline) == original)
            if share:
                from autopilot.direct_share import propose
                files = propose(_driver, plan, original, request, job.deadline, job.active)
            elif plan['executor'] == 'merge':
                files = {p: (b, m) for p, b, m in merged}
            else:
                job.note('execute', 'STARTED', attempt=job.attempts)
                detail: dict = {}
                try:
                    files = job_container.run(plan, base, job.deadline, request=request, **job.options(detail))
                except Exception:
                    if detail.get('oom'):
                        job.phase = 'limits'
                    raise
            candidate = _patch.freeze(files, job_container.limits(plan)['source_bytes'])
            for name, body, _ in candidate:
                (_check_source(body, name) if work else policy.scan_file(name, body))
            job.phase = 'verification'
            frozen = dict(writers_stopped=True, frozen=True)
            job.move(State.VERIFYING, 'PROJECT_ACK', {'attempt_id': attempt_id,
                     'candidate_digest': _patch.fingerprint(candidate)}, **frozen)
            if work and candidate == start:
                failed, failures = ['changes'], {'changes': 'Nothing was changed.'}
            else:
                patch, replay, changed = _replay(plan, original, candidate, job.deadline, start)
                if work:
                    saved = work.save(candidate, f'attempt {job.attempts}')
                    job.note('checkpoint', 'SAVED', changed=changed, **saved)
                    base = candidate
                failures = {}
                failed = job.verify(candidate, 'candidate', failures)
                if not failed and not job.reproduce(start, candidate, failures):
                    failed = ['reproduction']
            if failed:
                signature = (_patch.fingerprint(candidate), tuple(failed))
                if work and (signature in seen or plan['executor'] == 'merge'):
                    job.note('retry', 'DENIED', reason='no progress', failed=failed)
                    job.move(State.FAILED, 'PROJECT_FAILED', {'checks': failed})
                    break
                seen.add(signature)
                continue
            job.finish(original, candidate, start, attempt_id, patch, replay, changed)
            break
        else:
            job.move(State.FAILED, 'PROJECT_FAILED', {'checks': failed})
            job.note('attempts', 'FAILED', failed=failed)
    except ConflictError:
        raise
    except HOLDS:
        job.hold()
    return job.summary()


def _work(directory, tid, **options):
    from sandbox_next.workcopy import Work
    return Work(directory, tid, **options)


def blockers(db, directory, plan):
    """Prerequisites without a current verified export. Process completion alone does not count."""
    waiting = []
    for tid in plan.get('operator', {}).get('after', ()):
        row = release._row(db, tid)
        if row['state'] != 'COMPLETED' or not verified(directory, tid, task_journal.history(db, tid)):
            waiting.append(tid)
    return waiting


def _result(directory, tid):
    done = _work(directory, tid).tree()
    report = json.loads(core.bounded_read(directory/'exports'/tid/'result.json', policy.MAX_FILE,
                                          owner=os.getuid(), private_file=True))
    require(_patch.fingerprint(done) == report['candidate_digest'])
    return {p: (b, m) for p, b, m in done}


def _earlier(directory, plan):
    """Direct prerequisites of one step, from the pinned plans."""
    release._private_directory(directory/'plans')
    return {tid: json.loads(core.bounded_read(directory/'plans'/(tid + '.json'), 131072, owner=os.getuid(),
                                              private_file=True)) for tid in plan.get('operator', {}).get('after', ())}


def _start_tree(directory, plan, original):
    """Add the verified results of earlier steps to the source copy."""
    base = {p: (b, m) for p, b, m in original}
    trees, above, writers = {}, {}, {}

    def merge(tids):
        """Apply each step's own changes in plan order. A later writer must depend on the earlier ones."""
        if not tids:
            return base
        if len(tids) == 1:
            return trees[tids[0]][1]
        known = set(tids).union(*(above[t] for t in tids))
        tree = dict(base)
        for path in {p for t in known for p in writers[t]}:
            touched = [t for t in trees if t in known and path in writers[t]]
            last = [t for t in touched if not any(t in above[other] for other in touched)]
            values = [trees[t][1].get(path) for t in last]
            if any(value != values[0] for value in values):
                conflicts.append(path)
            elif values[0] is None:
                tree.pop(path, None)
            else:
                tree[path] = values[0]
        if conflicts:
            raise MergeConflict(sorted(set(conflicts))[:20])
        return tree

    def visit(tid, step):
        if tid in trees:
            return
        earlier = _earlier(directory, step)
        for key, value in earlier.items():
            visit(key, value)
        first = base if step['executor'] == 'merge' else merge(list(earlier))
        done = _result(directory, tid)
        above[tid] = set(earlier).union(*(above[key] for key in earlier))
        writers[tid] = {p for p in first.keys() | done.keys() if first.get(p) != done.get(p)}
        trees[tid] = (first, done)

    conflicts: list = []
    earlier = _earlier(directory, plan)
    if len(earlier) < 2:
        tree = next((_result(directory, tid) for tid in earlier), base)
    else:
        for tid, step in earlier.items():
            visit(tid, step)
        tree = merge(list(earlier))
    return _patch.freeze(tree, job_container.MAX_BYTES)


def ready(db, directory, plan):
    if 'operator' not in plan:
        return True
    from sandbox_next.operator_plan import registered
    return registered(directory, plan['operator']) and not blockers(db, directory, plan)


@contextmanager
def _exclusive(path, message):
    """Refuse a second holder. A status command may hold the lock for a moment, so try briefly."""
    for left in range(5, -1, -1):
        lock = core.locked(path, wait=False)
        try:
            lock.__enter__()
            break
        except BlockingIOError:
            if not left:
                raise release.ReleaseError('conflict', message) from None
            time.sleep(.05)
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def runner(directory):
    return _exclusive(directory/'run.lock', 'Another runner is active. It continues every eligible step by itself.')


def session(directory, tid):
    return _exclusive(core.private(directory/'work')/(tid + '.lock'), 'Another session is using this task.')


@contextmanager
def slot(directory, plan):
    """Hold one of the approved places of a plan. Queue runs and Native MCP sessions share them."""
    link = plan.get('operator', {})
    if 'parallel' not in link:
        yield
        return
    root = core.private(directory/'work')
    for number in range(link['parallel']):
        lock = core.locked(root/f"{link['plan']}.slot{number}", wait=False)
        try:
            lock.__enter__()
        except BlockingIOError:
            continue
        try:
            yield
        finally:
            lock.__exit__(None, None, None)
        return
    raise release.ReleaseError('conflict', 'The plan already runs its approved number of parallel steps.')


def recover(root, tid):
    """Return an interrupted Trusted task to the queue after proving that nothing still runs."""
    with release._database(root) as (db, directory), runner(directory):
        return _recover(db, directory, tid)


def retry_at(plan, state, events):
    """When an approved plan may continue an interrupted offline step by itself, or None.

    Only offline containers qualify: they cannot have sent anything, and each attempt starts from the
    saved copy. A connected client or Dot is never replayed.
    """
    budget = plan.get('operator', {}).get('recover', 0)
    used = sum(e.kind == 'PROJECT_RECOVERED' and e.payload.get('auto', False) for e in events)
    attempts = sum(e.kind == 'PROJECT_INTENT' for e in events)
    last = next((e for e in reversed(events) if e.kind.startswith('PROJECT_')), None)
    if last is None or _manual(plan) or used >= budget or attempts >= plan['attempts']:
        return None
    lost = state == State.NEEDS_INPUT and last.kind == 'PROJECT_HOLD' and last.payload.get('phase') == 'runtime'
    killed = (state in (State.PREPARING, State.RUNNING, State.VERIFYING)
              and last.kind in ('PROJECT_INTENT', 'PROJECT_ACK'))
    return events[-1].at_ms + 1000 * 2 ** (used + 1) if lost or killed else None


def _recover(db, directory, tid, auto=False):
    # A connected Native MCP client holds this lock, so live work is never "recovered".
    with session(directory, tid):
        job = Job(db, directory, tid)
        job.load()
        if (not job.trusted or job.state in (State.COMPLETED, State.FAILED, State.CANCELLED, State.CREATED)
                or (job.attempts >= job.plan['attempts'] and job.plan['executor'] != 'mcp')):
            raise release.ReleaseError('conflict', 'Only an interrupted Trusted task with attempts left can be recovered. '
                                                   'Create a new task instead.')
        permitted, cleared = job.clear()
        if not permitted:
            raise release.ReleaseError('conflict', GRANT_REFUSED)
        if not cleared:
            raise release.ReleaseError('unavailable', RUNTIME_LOST)
        _original(job.plan)
        if job.state != State.RECOVERING:
            job.move(State.RECOVERING)
        export = directory/'exports'/tid
        if os.path.lexists(export):
            # It was never committed, so it is not a result.
            export.rename(export.with_name(tid + '.uncertain-' + new_id()))
        entered = [State(e.payload['to']) for e in job.events if e.kind == 'STATE_CHANGED']
        origin = next((s for s in reversed(entered)
                       if s not in (State.NEEDS_INPUT, State.PAUSED, State.RECOVERING)), State.CREATED)
        target = (State.VERIFYING if origin in (State.RUNNING, State.VERIFYING)
                  else State.PLANNING if origin == State.PLANNING else State.ANALYZING)
        facts = dict(writers_stopped=True, frozen=True) if target == State.VERIFYING else {}
        job.move(target, 'PROJECT_RECOVERED', dict(attempts=job.attempts, **(dict(auto=True) if auto else {})),
                 reconciled=True, **facts)
        job.note('recover', 'ALLOWED', attempt=job.attempts, automatic=auto)
        return dict(ok=True, action='recover', **job.summary())


def checkpoints(root, tid, number=None):
    """List checkpoints, or restore one into the private copy. The source is never written."""
    with release._database(root) as (db, directory), core.locked(directory/'run.lock', wait=False):
        job = Job(db, directory, tid)
        job.load()
        if not job.trusted or not os.path.lexists(directory/'work'/(tid + '.sqlite')):
            raise release.ReleaseError('not_found', 'This task has no Trusted working copy yet.')
        work, restored = _work(directory, tid), None
        if number is not None:
            if job.state not in (State.NEEDS_INPUT, State.PAUSED):
                raise release.ReleaseError('conflict', 'Pause the task before restoring a checkpoint.')
            with core.locked(directory/'work'/(tid + '.lock'), wait=False):
                job.allowed()
                restored = work.restore(number)
                job.note('restore', 'ALLOWED', **restored)
        result = dict(ok=True, action='checkpoints', task_id=tid, checkpoints=work.points())
        return dict(result, restored=restored) if restored else result


def _queue(db, directory, skip, later):
    """Return tasks that may start now, blocked ones, and when the next automatic retry is due."""
    found, blocked, due = [], {}, None
    for key, state in db.execute(
            "SELECT task_id,state FROM tasks WHERE state IN ('CREATED','ANALYZING','PLANNING','PREPARING','RUNNING',"
            "'VERIFYING','NEEDS_INPUT') AND EXISTS (SELECT 1 FROM events WHERE task_id=tasks.task_id "
            "AND kind='PROJECT_PIN') ORDER BY created_ms,rowid").fetchall():
        events = task_journal.history(db, key)
        if key in skip or not any(e.kind == 'PROJECT_PIN' and e.payload.get('direct') is False for e in events):
            continue
        plan: dict = {}
        try:
            plan = _load(directory, key, events)
        except HOLDS:
            pass  # _run records why this task cannot continue.
        when = retry_at(plan, State(state), events) if plan else None
        if when is None and state == 'NEEDS_INPUT':
            continue
        if when is not None and max(when, later.get(key, 0)) > release._clock():
            due = min(due or 1 << 62, max(when, later.get(key, 0)))
        elif not ready(db, directory, plan):
            blocked[key] = blockers(db, directory, plan)
        else:
            found.append((key, plan, when is not None))
    return found, blocked, due


def _advance(root, key, plan, retry, cancelled=lambda: False):
    """Run one step on its own connection. Return its summary and whether an approved retry may follow."""
    with release._database(root) as (db, directory):
        def now():
            return dict(**release._summary(release._row(db, key)), attempts=0)
        try:
            with slot(directory, plan):
                if retry:
                    try:
                        _recover(db, directory, key, auto=True)
                    except release.ReleaseError as exc:
                        if exc.code == 'unavailable':
                            return now(), True
                    except HOLDS:
                        pass  # _run holds the task and records the reason.
                result = _run(db, directory, key, cancelled=cancelled)
        except (ConflictError, release.ReleaseError):
            # Stopped from another terminal, or a session holds the place. Independent tasks still run.
            return now(), False
        events = task_journal.history(db, key)
        return result, bool(plan) and retry_at(plan, State(result['state']), events) is not None


def _drain(root, db, directory):
    """Run every eligible task. Look again after each one: it may have unblocked the next step."""
    tasks: dict = {}
    done: set = set()
    later: dict = {}
    tries: dict = {}
    running: dict = {}
    active = None
    halted = threading.Event()

    def record(key, plan, outcome):
        tasks[key], again = outcome
        tries[key] = tries.get(key, 0) + 1
        if again and tries[key] <= plan['operator']['recover']:
            later[key] = release._clock() + 1000 * 2 ** tries[key]
        else:
            done.add(key)

    with ThreadPoolExecutor(job_container.MAX_PARALLEL) as pool:
        while True:
            try:
                found, blocked, due = _queue(db, directory, done | {key for key, _ in running.values()}, later)
                if halted.is_set():
                    found = []
                key, plan, retry = found[0] if found else (None, {}, False)
                if not running and found and plan.get('operator', {}).get('parallel', 1) == 1:
                    record(key, plan, _advance(root, key, plan, retry))
                    continue
                for key, plan, retry in found:
                    link = plan.get('operator', {})
                    # Steps of one approved plan share its limit. Other work waits until they finish.
                    if link.get('parallel', 1) > len(running) and (not running or link['plan'] == active):
                        active = link['plan']
                        running[pool.submit(_advance, root, key, plan, retry, halted.is_set)] = key, plan
                if running:
                    for finished in wait(running, return_when=FIRST_COMPLETED).done:
                        record(*running.pop(finished), finished.result())
                elif halted.is_set() or due is None:
                    break
                else:
                    time.sleep(max(0, due - release._clock()) / 1000)
            except KeyboardInterrupt:
                halted.set()
    return [*tasks.values(), *(dict(**release._summary(release._row(db, key)), attempts=0, blocked_by=waiting)
                               for key, waiting in blocked.items())]


def run(root, tid, share=False):
    require(not share or tid)
    with release._database(root) as (db, directory), runner(directory):
        if tid:
            row, plan = release._row(db, tid), {}
            try:
                plan = _load(directory, tid, task_journal.history(db, tid))
            except HOLDS:
                pass  # _run records why this task cannot continue.
            if plan.get('executor') == 'mcp':
                raise release.ReleaseError('conflict', 'This task waits for a Native MCP session. '
                                                       'Use: dot-sandbox autopilot mcp TASK_ID')
            if row['state'] == 'CREATED' and not ready(db, directory, plan):
                raise release.ReleaseError('conflict', 'An earlier step of this plan has no verified result yet.')
            with slot(directory, plan):
                tasks = [_run(db, directory, tid, share)]
        else:
            tasks = _drain(root, db, directory)
        ok = all(task['state'] == 'COMPLETED' for task in tasks)
        return dict(ok=ok, action='run', **(tasks[0] if tid else {'tasks': tasks}))
