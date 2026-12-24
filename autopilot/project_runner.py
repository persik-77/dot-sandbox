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
import time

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


def configure(raw, config_path, state_root, profile, mode):
    plan: dict = json.loads(raw.decode(), object_pairs_hook=_unique)
    required = {'source', 'image', 'files', 'editable', 'executor', 'checks'}
    require(type(plan) is dict and required <= plan.keys() <= required | {
        'create', 'prepare', 'build', 'attempts', 'timeout', 'regression', 'display_hash', 'source_kind'})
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
    require(set(plan['editable']) <= set(plan['files']) and (plan['editable'] or plan['create']))
    require(not set(plan['files']).intersection(plan['create']))
    workspace_tree._check_tree(tuple(plan['files'] + plan['create']), ())
    direct = plan['executor'] == 'direct'
    if direct:
        require(re.fullmatch('[a-f0-9]{64}', plan['display_hash']))
    else:
        require('display_hash' not in plan)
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
        require({'id', 'argv', 'stdout'} <= check.keys() <= {'id', 'argv', 'stdout', 'failure'})
        _argv(check['argv'])
        name = core.name(check['id'])
        require(name not in ids)
        ids.add(name)
        for key in ('stdout', 'failure'):
            if key in check:
                require(type(check[key]) is str and check[key].strip())
    cap = direct_config.effective_limits(profile, {})['attempts_per_stage']
    for name, limit in [('attempts', cap), ('timeout', 300)]:
        require(type(plan.setdefault(name, limit)) is int and 1 <= plan[name] <= limit)
    require(type(plan.setdefault('regression', False)) is bool)
    policy.scan(json.dumps(plan, ensure_ascii=False).encode())
    for value in ([] if direct else [plan['executor']]) + plan['prepare'] + plan['build'] + [
            x['argv'] for x in plan['checks'] if isinstance(x, dict)]:
        for arg in value:
            policy.scan(arg.encode())
    commit, tree = _snapshot(plan)
    return dict(plan, commit=commit, baseline=_patch.fingerprint(tree))


def pin(db, directory, tid, plan, fence):
    core.atomic_json(core.private(directory/'plans')/(tid+'.json'), plan)
    with task_journal.transaction(db):
        now = release._clock()
        task_ownership.assert_fence(db, fence, now)
        task_journal.append_event(db, tid, 'PROJECT_PIN', {'plan_digest': digest(plan),
                           'direct': plan['executor']=='direct'}, now)


def _load(directory, tid, events):
    pins = [e.payload for e in events if e.kind == 'PROJECT_PIN']
    require(len(pins) == 1)
    release._private_directory(directory/'plans')
    plan = json.loads(core.bounded_read(directory/'plans'/(tid+'.json'), 131072,
                                        owner=os.getuid(), private_file=True))
    require(pins == [{'plan_digest': digest(plan), 'direct': plan['executor']=='direct'}])
    return plan


def _original(plan, deadline=None):
    commit, tree = _snapshot(plan, deadline)
    require(commit == plan['commit'] and _patch.fingerprint(tree) == plan['baseline'])
    return tree


def _replay(plan, original, candidate, deadline=None):
    def git(*args, **kwargs):
        return _git(*args, deadline=deadline, **kwargs)
    # No repository hooks, filters, config, symlinks or caller-selected patch metadata.
    old = {p: (body, mode) for p, body, mode in original}
    new = {p: (body, mode) for p, body, mode in candidate}
    require(old.keys() <= new.keys())
    changed = {}
    for path, pair in new.items():
        if pair == old.get(path):
            continue
        if path in old:
            require(path in plan['editable'] and old[path][1] == pair[1])
        else:
            require(path in plan['create'] and not pair[1])
        changed[path] = (old.get(path), pair[0])
    require(changed)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)/'replay'
        job_container.materialize(work, original)
        git(work, 'init', '-q', '--template=', '--object-format=' + ('sha1' if len(plan['commit']) == 40 else 'sha256'))
        git(work, 'add', '-f', '--', *old)
        for path in changed:
            dest = work/path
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


def _run(db, directory, tid, share=False):
    row = release._row(db, tid)
    events = task_journal.history(db, tid)
    state = State(row['state'])
    version = row['version']
    attempts = sum(e.kind == 'PROJECT_INTENT' for e in events)
    pins = [e.payload for e in events if e.kind == 'PROJECT_PIN']
    require(len(pins)==1 and pins[0]['direct'] is share)
    if state not in (State.CREATED, State.ANALYZING, State.PLANNING, State.PREPARING,
                     State.RUNNING, State.VERIFYING):
        raise ConflictError('Not queued')

    def move(target, event=None, payload=None, **facts):
        nonlocal version, state
        # A crash cannot strand a committed lease between this edge and its event.
        with task_journal.transaction(db):
            now = release._clock()
            fence = task_ownership.claim(db, tid, new_id(), 'local:'+tid, 'queue:'+tid, now, 60000)
            updated = task_journal.transition_locked(db, fence, version, target, facts, now)
            if event:
                task_journal.append_event(db, tid, event, payload, now)
            task_ownership.release(db, fence, now)
        version, state = updated, target

    def active():
        if release._row(db, tid)['version'] != version:
            raise ConflictError('Task interrupted')
        require(time.monotonic() < deadline)

    def verify(tree, phase):
        failed = []
        for check in plan['checks']:
            active()
            passed = job_container.run(plan, tree, deadline, check=check)
            log.append(f"{phase} {attempts} {check['id']} {'PASSED' if passed else 'FAILED'}\n")
            if not passed:
                failed.append(check['id'])
        return failed

    phase = 'reconciliation'
    try:
        # A previous owner may have died after dispatch, verification or export.
        # Never turn an uncertain intent into a fresh offer, even after pause/resume.
        require(not attempts and state in (State.CREATED, State.ANALYZING, State.PLANNING))
        config, question = release._metadata(directory, row, events)
        require(not question and config['mode'] in ('Standard', 'Custom'))
        plan = _load(directory, tid, events)
        deadline = time.monotonic() + plan['timeout']
        log = []
        if state == State.CREATED:
            move(State.ANALYZING)
        phase = 'source'
        original = _original(plan, deadline)
        phase = 'image'
        job_container.inspect_image(plan['image'], deadline)
        phase = 'verification'
        if state == State.ANALYZING:
            move(State.PLANNING)
        failed = verify(original, 'baseline') if plan['regression'] else []
        require(not plan['regression'] or failed)
        goal = core.bounded_read(directory/'goals'/(tid+'.txt'), 16384, private_file=True).decode()
        require([e.payload['goal_digest'] for e in events if e.kind == 'LOCAL_GOAL_PINNED'] ==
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
        while attempts < plan['attempts']:
            active()
            move(State.PREPARING, approval_required=False, retry_authorized=bool(attempts))
            attempts += 1
            attempt_id = new_id()
            move(State.RUNNING, 'PROJECT_INTENT', {'attempt_id': attempt_id, 'plan_digest': digest(plan)},
                 approval_required=False)
            request = dict(goal=goal, attempt=attempts, attempt_id=attempt_id, failed=failed,
                           editable=plan['editable'], create=plan['create'])
            phase = 'execution'
            active()
            require(_original(plan, deadline) == original)
            if share:
                from autopilot.direct_share import propose
                files = propose(_driver, plan, original, request, deadline, active)
            else:
                files = job_container.run(plan, original, deadline, request=request)
            candidate = _patch.freeze(files, job_container.MAX_BYTES)
            for name, body, _ in candidate:
                policy.scan_file(name, body)
            phase = 'verification'
            frozen = dict(writers_stopped=True, frozen=True)
            move(State.VERIFYING, 'PROJECT_ACK', {'attempt_id': attempt_id,
                 'candidate_digest': _patch.fingerprint(candidate)}, **frozen)
            patch, replay, changed = _replay(plan, original, candidate, deadline)
            failed = verify(candidate, 'candidate')
            if failed:
                continue
            require(not verify(replay, 'replay'))
            active()
            require(_original(plan, deadline) == original)
            data = ''.join(log).encode()
            report = dict(task_id=tid, attempt_id=attempt_id, attempts=attempts, changed=changed,
                          plan_digest=digest(plan), candidate_digest=_patch.fingerprint(candidate),
                          commit=plan['commit'], image=plan['image'], patch_sha256=_sha(patch),
                          log_sha256=_sha(data), at_ms=release._clock(),
                          version=(Path(__file__).resolve().parents[1]/'VERSION').read_text().strip())
            phase = 'export'
            _export(directory, tid, report, patch, data)
            active()
            checks = tuple(c['id'] for c in plan['checks'])
            move(State.COMPLETED, 'PROJECT_EXPORTED', {'report_digest': digest(report)},
                 approval_required=False, review_required=False, cancelled=False, **frozen,
                 binding_current=True, source_unchanged=True, scope_valid=True, protected_unchanged=True,
                 suite_valid=True, replay_passed=True, artifacts_valid=True, all_stages_done=True,
                 required_checks=checks, results=dict.fromkeys(checks, CheckStatus.PASSED))
            break
        else:
            move(State.FAILED, 'PROJECT_FAILED', {'checks': failed})
    except ConflictError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, sp.SubprocessError, KeyboardInterrupt):
        move(State.NEEDS_INPUT, 'PROJECT_HOLD', {'attempts': attempts, 'phase': phase})
    return dict(**release._summary(release._row(db, tid)), attempts=attempts)


def run(root, tid, share=False):
    require(not share or tid)
    with release._database(root) as (db, directory), core.locked(directory/'run.lock', wait=False):
        if tid:
            tasks = [_run(db, directory, tid, share)]
        else:
            queued = db.execute("SELECT task_id FROM tasks WHERE state IN ('CREATED','ANALYZING','PLANNING',"
                                "'PREPARING','RUNNING','VERIFYING') AND EXISTS (SELECT 1 FROM events "
                                "WHERE task_id=tasks.task_id AND kind='PROJECT_PIN') ORDER BY created_ms,rowid")
            tasks = [_run(db, directory, row[0]) for row in queued.fetchall()
                     if any(e.kind=='PROJECT_PIN' and e.payload.get('direct') is False
                            for e in task_journal.history(db, row[0]))]
        ok = all(task['state'] == 'COMPLETED' for task in tasks)
        return dict(ok=ok, action='run', **(tasks[0] if tid else {'tasks': tasks}))