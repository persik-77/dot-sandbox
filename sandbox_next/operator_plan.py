"""Persistent multi-step plans on the ordinary Autopilot queue. A plan adds no permissions."""
import json
import os
from pathlib import Path

import core
import policy
from autopilot import direct_config, goal_parser, project_runner, release, task_journal
from autopilot.contracts import digest, new_id
from autopilot.job_container import LIMITS, PROFILES, require

MAX_STEPS = 16


def read(raw, config_path, root, profile, mode):
    """Return the pinned plan of each step. A file without steps is one step."""
    given = json.loads(raw.decode(), object_pairs_hook=project_runner._unique)
    require(type(given) is dict and 'operator' not in given)
    steps = given.pop('steps', None)
    if steps is None:
        return [dict(id='task', after=[], goal=None,
                     plan=project_runner.configure(raw, config_path, root, profile, mode))]
    require('trusted' in given and type(steps) is list and 1 <= len(steps) <= MAX_STEPS)
    done, result = set(), []
    for step in steps:
        require(type(step) is dict and {'id', 'goal'} <= step.keys())
        step = dict(step)
        name, goal, after = core.name(step.pop('id')), step.pop('goal'), step.pop('after', [])
        # Earlier steps only, so a cycle cannot be written down.
        require(name not in done and type(after) is list and len(set(after)) == len(after) and set(after) <= done)
        require(not step.keys() & {'source', 'source_kind', 'files', 'trusted', 'image', 'operator'})
        parsed = goal_parser.parse_goal(goal)
        require(parsed.question is None)
        policy.scan(parsed.text.encode())
        plan = project_runner.configure(json.dumps({**given, **step}).encode(), config_path, root, profile, mode)
        result.append(dict(id=name, after=after, goal=parsed.text, plan=plan))
        done.add(name)
    return result


def approval(steps):
    return digest([dict(step) for step in steps])


def preview(steps):
    """Everything the owner approves. It starts nothing and changes no state."""
    first = steps[0]['plan']
    trusted = 'trusted' in first
    result = dict(
        approval=approval(steps), trusted=trusted, source=first['source'],
        source_kind=first.get('source_kind', 'git'), revision=first['commit'], readable=first['files'],
        excluded='Every other file in the project, Git history, and files that match the secret rules.',
        network=LIMITS['network'], limits=dict(LIMITS), image=first['image'],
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
                                                    after=[ids[name] for name in step['after']]))
            config = direct_config.validate_config(dict(profile=profile, mode=mode, limits={
                'time_s': plan['timeout'], 'attempts_per_stage': plan['attempts'], 'stages': 1,
                'workspace_bytes': 4194304}))
            ids[step['id']] = release._start(db, directory, project, goal_parser.parse_goal(step['goal']), config, plan)
            rows.append(dict(id=step['id'], task_id=ids[step['id']], after=step['after'], plan_digest=digest(plan)))
        core.atomic_json(core.private(directory/'operators')/(plan_id + '.json'),
                         dict(plan_id=plan_id, project=project, steps=rows))
    return progress(root, plan_id, action='plan')


def progress(root, plan_id, action='progress'):
    with release._database(root) as (db, directory):
        saved = _load(directory, plan_id)
        steps = []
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
            steps.append(item)
    return dict(ok=True, action=action, plan_id=plan_id, project=saved['project'],
                complete=all(s['verified'] for s in steps), steps=steps)
