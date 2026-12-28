"""Persistent multi-step plans on the ordinary Autopilot queue. A plan adds no permissions."""
import fcntl
import json
import os
from pathlib import Path
import unicodedata

import core
import policy
from autopilot import direct_config, goal_parser, project_runner, release, task_journal
from autopilot.contracts import State, digest, new_id
from autopilot.job_container import MAX_PARALLEL, PROFILES, limits, require

MAX_STEPS = 16
MAX_RECOVER = 3
QUIET_MS = 60_000


def _writes(plan):
    """Paths a step may change. Two spellings of one name on some file systems count as one path."""
    return {unicodedata.normalize('NFC', p).casefold()
            for p in plan['editable'] + plan['create'] + plan.get('delete', [])}


def _above(steps):
    """Every direct and indirect prerequisite of each step."""
    result: dict = {}
    for step in steps:
        result[step['id']] = set(step['after']).union(*(result[name] for name in step['after']))
    return result


def _integration(given, integrate, steps):
    """One last step that joins the results. It edits nothing and repeats the owner's checks."""
    require(type(integrate) is dict and {'id', 'checks'} <= integrate.keys() <= {'id', 'checks', 'after'})
    names = [s['id'] for s in steps]
    after = integrate.get('after', names)
    require(core.name(integrate['id']) not in names and type(after) is list and after
            and len(set(after)) == len(after) and set(after) <= set(names))
    above = _above(steps)
    joined = [s['plan'] for s in steps if s['id'] in set(after).union(*(above[name] for name in after))]

    def union(key):
        return sorted({path for plan in joined for path in plan.get(key, ())})
    step = dict(editable=union('editable'), create=union('create'), checks=integrate['checks'], executor='merge')
    for key in ('delete', 'tests'):
        if union(key):
            step[key] = union(key)
    # Without new tests the owner checks themselves must fail on the source.
    return dict(id=integrate['id'], after=after, goal='Join the verified steps and check them together.',
                raw=dict(given, regression=not step.get('tests'), **{k: v for k, v in step.items()}))


def read(raw, config_path, root, profile, mode):
    """Return the pinned plan of each step. A file without steps is one step."""
    given = json.loads(raw.decode(), object_pairs_hook=project_runner._unique)
    require(type(given) is dict and 'operator' not in given)
    steps = given.pop('steps', None)
    if steps is None:
        return [dict(id='task', after=[], goal=None,
                     plan=project_runner.configure(raw, config_path, root, profile, mode))]
    parallel, retries, integrate = given.pop('parallel', None), given.pop('recover', None), given.pop('integrate', None)
    require('trusted' in given and type(steps) is list and 1 <= len(steps) <= MAX_STEPS)
    require(parallel is None or type(parallel) is int and 1 <= parallel <= MAX_PARALLEL)
    require(retries is None or type(retries) is int and 0 <= retries <= MAX_RECOVER)
    done, result = set(), []
    for step in steps:
        require(type(step) is dict and {'id', 'goal'} <= step.keys())
        step = dict(step)
        name, goal, after = core.name(step.pop('id')), step.pop('goal'), step.pop('after', [])
        # Earlier steps only, so a cycle cannot be written down.
        require(name not in done and type(after) is list and len(set(after)) == len(after) and set(after) <= done)
        require(not step.keys() & {'source', 'source_kind', 'files', 'trusted', 'image', 'operator', 'resources'})
        parsed = goal_parser.parse_goal(goal)
        require(parsed.question is None)
        policy.scan(parsed.text.encode())
        plan = project_runner.configure(json.dumps({**given, **step}).encode(), config_path, root, profile, mode)
        result.append(dict(id=name, after=after, goal=parsed.text, plan=plan))
        done.add(name)
    if parallel and parallel > 1:
        above = _above(result)
        for n, one in enumerate(result):
            for two in result[n + 1:]:
                require(one['id'] in above[two['id']] or not _writes(one['plan']) & _writes(two['plan']))
    if integrate is not None:
        last = _integration(given, integrate, result)
        raw_plan = last.pop('raw')
        result.append(dict(last, plan=project_runner.configure(json.dumps(raw_plan).encode(), config_path, root, profile,
                                                               mode, merge=True)))
    # Absent settings stay absent, so a plan without them keeps its 0.9.0 form.
    settings = {k: v for k, v in dict(parallel=parallel, recover=retries).items() if v is not None}
    return [dict(step, settings=settings) for step in result] if settings else result


def approval(steps):
    """Bind everything the owner sees, including the effective limits."""
    return digest([dict(step, limits=limits(step['plan'])) for step in steps])


def preview(steps):
    """Everything the owner approves. It starts nothing and changes no state."""
    first = steps[0]['plan']
    trusted = 'trusted' in first
    result = dict(
        approval=approval(steps), trusted=trusted, source=first['source'],
        source_kind=first.get('source_kind', 'git'), revision=first['commit'], readable=first['files'],
        excluded='Every other file in the project, Git history, and files that match the secret rules.',
        network='none', limits=limits(first), image=first['image'],
        parallel=steps[0].get('settings', {}).get('parallel', 1),
        automatic_recoveries_per_step=steps[0].get('settings', {}).get('recover', 0),
        original='Never changed. The result is a patch for you to review.',
        steps=[dict(id=s['id'], after=s['after'], goal=s['goal'], executor=s['plan']['executor'],
                    writable=s['plan']['editable'], creatable=s['plan']['create'],
                    deletable=s['plan'].get('delete', []), attempts=s['plan']['attempts'],
                    timeout_s=s['plan']['timeout'], commands=[*s['plan']['prepare'], *s['plan']['build']],
                    checks=[dict(id=c['id'], command=PROFILES[c['profile']][0] if 'profile' in c else c['argv'])
                            for c in s['plan']['checks']]) for s in steps])
    executors = [s['plan']['executor'] for s in steps]
    result['outbound'] = (
        'File contents, sanitized test output and task status go to the connected Native MCP client.' if 'mcp' in executors
        else 'The goal and files go to Dot after a separate confirmation.' if 'direct' in executors
        else 'Nothing leaves this machine.')
    if trusted:
        grant = first['trusted']
        result.update(grant={k: grant[k] for k in ('project', 'actor', 'task', 'revision', 'expires')},
                      stop=f"dot-sandbox projects {grant['state']} stop task {grant['task']}")
        from .project_grant import references
        result['reference'] = references(first)
    else:
        result['stop'] = 'dot-sandbox autopilot cancel TASK_ID'
    return result


def _file(directory, plan_id):
    require(release._ID.fullmatch(plan_id))
    return directory/'operators'/(plan_id + '.json')


def _load(directory, plan_id):
    release._private_directory(directory/'operators')
    return json.loads(core.bounded_read(_file(directory, plan_id), 131072, owner=os.getuid(), private_file=True))


def registered(directory, link):
    """A plan whose registration was interrupted never becomes runnable."""
    try:
        return any(row['id'] == link['step'] for row in _load(directory, link['plan'])['steps'])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def create(root: Path, project, steps, profile, mode):
    """Register every step, then publish the plan. The grant is claimed once for all steps."""
    plan_id = new_id()
    with release._database(root) as (db, directory):
        project_runner._grants().claim(steps[0]['plan'], plan_id)
        ids, rows = {}, []
        for step in steps:
            plan = dict(step['plan'], operator=dict(plan=plan_id, step=step['id'],
                                                    after=[ids[name] for name in step['after']], **step.get('settings', {})))
            config = direct_config.validate_config(dict(profile=profile, mode=mode, limits={
                'time_s': plan['timeout'], 'attempts_per_stage': plan['attempts'], 'stages': 1,
                'workspace_bytes': 4194304}))
            ids[step['id']] = release._start(db, directory, project, goal_parser.parse_goal(step['goal']), config, plan)
            rows.append(dict(id=step['id'], task_id=ids[step['id']], after=step['after'], plan_digest=digest(plan)))
        core.atomic_json(core.private(directory/'operators')/(plan_id + '.json'),
                         dict(plan_id=plan_id, project=project, steps=rows))
    return progress(root, plan_id, action='plan')


_NEXT = dict(
    working='Wait. Use autopilot cancel or pause TASK_ID to stop it.',
    queued='Run autopilot run --all.',
    waiting_for_client='Connect the client with autopilot mcp TASK_ID. If it is connected, ask it to continue. '
                       'Sandbox cannot start a turn of the model.',
    waiting_dependency='Finish the earlier steps first.',
    retry_delay='Run autopilot run --all. It waits for the delay and continues from the saved copy.',
    ambiguous_delivery='Inspect the last attempt. If nothing should be repeated, cancel. '
                       'Otherwise use autopilot recover TASK_ID.',
    blocked='Read the reason of this step and of the steps it waits for.',
    paused='Use autopilot recover TASK_ID to continue.',
    failed='Read autopilot report TASK_ID, then create a new plan for the remaining work.',
    cancelled='Create a new plan if the work is still needed.',
    verified='Review the export and apply the patch yourself.')


def _held(path):
    """True while another process holds this lock."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def _status(directory, plan, item, events, others):
    """Name what a step is waiting for. It reads the journal and locks and never asks the model."""
    state, mcp = State(item['state']), plan['executor'] == 'mcp'
    if item['verified']:
        return 'verified'
    simple = {State.FAILED: 'failed', State.CANCELLED: 'cancelled', State.PAUSED: 'paused',
              State.COMPLETED: 'blocked', State.RECOVERING: 'ambiguous_delivery'}
    if state in simple:
        return simple[state]
    if item['blocked_by']:
        return ('waiting_dependency' if all(others[name] in ('working', 'queued', 'waiting_for_client', 'retry_delay',
                                                            'waiting_dependency', 'verified')
                                            for name in item['blocked_by']) else 'blocked')
    if mcp and state != State.NEEDS_INPUT:
        busy = _held(directory/'work'/(item['task_id'] + '.lock'))
        # An open session does not prove that the model still works, so ask for recent calls too.
        recent = release._clock() - project_runner._grants().last_activity(plan, item['task_id']) < QUIET_MS
        return 'working' if busy and recent else 'waiting_for_client'
    if state != State.NEEDS_INPUT and state != State.CREATED and _held(directory/'run.lock'):
        return 'working'
    if project_runner.retry_at(plan, state, events) is not None:
        return 'retry_delay'
    if state == State.NEEDS_INPUT:
        phase = next((e.payload.get('phase') for e in reversed(events) if e.kind == 'PROJECT_HOLD'), '')
        return ('ambiguous_delivery' if item['attempts'] and phase in ('reconciliation', 'execution', 'verification',
                                                                       'export') else 'blocked')
    if item['attempts'] and not project_runner._recovered(events):
        return 'ambiguous_delivery'
    return 'queued'


def progress(root, plan_id, action='progress'):
    with release._database(root) as (db, directory):
        saved = _load(directory, plan_id)
        steps, statuses = [], {}
        for row in saved['steps']:
            tid = row['task_id']
            task, events = release._row(db, tid), task_journal.history(db, tid)
            plan = project_runner._load(directory, tid, events)
            require(digest(plan) == row['plan_digest'])
            waiting = project_runner.blockers(db, directory, plan)
            item = dict(row, state=task['state'], revision=plan['commit'],
                        grant=plan['trusted']['task'], attempts=sum(e.kind == 'PROJECT_INTENT' for e in events),
                        created_ms=events[0].at_ms, updated_ms=events[-1].at_ms,
                        blocked_by=[r['id'] for r in saved['steps'] if r['task_id'] in waiting],
                        reason=release._read(db, directory, tid, 'inspect', None)['reason'])
            if os.path.lexists(directory/'work'/(tid + '.sqlite')):
                item['checkpoints'] = [p['sha256'] for p in project_runner._work(directory, tid).points()]
            if task['state'] == 'COMPLETED' and project_runner.verified(directory, tid, events):
                report = json.loads(core.bounded_read(directory/'exports'/tid/'result.json', policy.MAX_FILE,
                                                      owner=os.getuid(), private_file=True))
                item.update(verified=True, output_digest=report['candidate_digest'],
                            patch_sha256=report['patch_sha256'])
            else:
                item['verified'] = False
            statuses[row['id']] = item['status'] = _status(directory, plan, item, events, statuses)
            item['next'] = _NEXT[item['status']].replace('TASK_ID', tid)
            when = project_runner.retry_at(plan, State(item['state']), events)
            if item['status'] == 'retry_delay' and when is not None:
                item['retry_at_ms'] = when
            steps.append(item)
    order = ('working', 'queued', 'retry_delay', 'waiting_for_client', 'ambiguous_delivery', 'paused', 'failed',
             'blocked', 'cancelled', 'waiting_dependency', 'verified')
    current = min(steps, key=lambda s: order.index(s['status']))
    finished = [s for s in steps if s['verified']]
    return dict(ok=True, action=action, plan_id=plan_id, project=saved['project'],
                complete=all(s['verified'] for s in steps), status=current['status'], next=current['next'],
                last_verified=max(finished, key=lambda s: s['updated_ms'])['id'] if finished else None, steps=steps)
