"""Versioned read-only view model for one dashboard over several projects.

It reads Autopilot through the public CLI (`status`, `progress`, `inspect`) and the exported result.json
receipts. It never reads file bodies, patches, goals or credentials, and has no write actions. Pause, revoke
and approve are shown as the existing commands the owner would type; the view grants nothing.
"""
import argparse
import json
import os
import re
import subprocess as sp
import sys
import time
from pathlib import Path

from sandbox import safety

SCHEMA = 'dot-sandbox.dashboard/1'
ROOT = Path(__file__).resolve().parents[1]
STALE_MS = 15 * 60 * 1000
# Local evidence covers only the first stages; the others need records that Autopilot does not keep.
STAGES = ('submitted', 'tests_passed', 'reviewed', 'integrated', 'deployed', 'live_verified')
SAFE = re.compile(r'[^\w .:/@+()\[\],=-]')


def clean(value, limit=200):
    text = str(value)
    if safety.secret_reason(text):
        return '[redacted]'
    return SAFE.sub('?', text)[:limit]


def stage(step, result, plan_steps):
    reached = {'submitted': step.get('attempts', 0) > 0 or step.get('status') not in ('queued', 'waiting_dependency'),
               'tests_passed': bool(step.get('verified') and result and result.get('checks')),
               'reviewed': None, 'integrated': None, 'deployed': None, 'live_verified': None}
    joins = [s for s in plan_steps if s.get('integrates')]
    if step.get('integrates'):
        reached['integrated'] = bool(step.get('verified'))
    elif joins:
        reached['integrated'] = any(j.get('verified') for j in joins)
    return {k: ('yes' if v else 'no' if v is False else 'not_recorded') for k, v in reached.items()}


ACTIONS = dict(
    pause='./dot-sandbox autopilot pause {task}',
    resume='./dot-sandbox autopilot resume {task}',
    cancel='./dot-sandbox autopilot cancel {task}',
    revoke='./dot-sandbox projects STATE revoke {grant}',
    approve='./dot-sandbox autopilot preview {project} --config PLAN.json  (then plan --approve DIGEST)')


def step_view(step, result, plan_steps, now_ms):
    changed = sorted(set((result or {}).get('changed', [])) | set((result or {}).get('deleted', [])))
    updated = step.get('updated_ms')
    stale = bool(updated and now_ms - updated > STALE_MS and step.get('status') in ('working', 'waiting_for_client'))
    blocker = None
    if step.get('status') in ('blocked', 'ambiguous_delivery', 'failed', 'waiting_for_client', 'waiting_dependency'):
        blocker = clean(step.get('reason') or step.get('status'))
    return dict(
        id=clean(step['id'], 64), task_id=clean(step['task_id'], 32), status=clean(step['status'], 32),
        stages=stage(step, result, plan_steps), depends_on=[clean(x, 64) for x in step.get('after', [])],
        blocked_by=[clean(x, 64) for x in step.get('blocked_by', [])], attempts=int(step.get('attempts', 0)),
        changed_files=[clean(p) for p in changed][:50], changed_count=len(changed),
        checks=[clean(c, 64) for c in (result or {}).get('checks', [])], blocker=blocker,
        next=clean(step.get('next', ''), 300), created_ms=step.get('created_ms'), updated_ms=updated, stale=stale,
        patch_sha256=step.get('patch_sha256'), actor=clean((result or {}).get('grant', {}).get('actor', ''), 64) or None,
        actions={k: v.format(task=step['task_id'], grant=clean(step.get('grant', 'GRANT'), 64), project='PROJECT')
                 for k, v in ACTIONS.items()})


def build(status, progresses, results, *, now_ms=None, source='local', offline=()):
    """Pure function from CLI documents to the view model; used by the adapter and by fixtures."""
    now_ms = now_ms or int(time.time() * 1000)
    projects = {}
    in_plan = set()
    for plan_id, doc in progresses.items():
        steps = doc.get('steps', [])
        names = {s['id'] for s in steps}
        changed = {s['id']: set((results.get(s['task_id']) or {}).get('changed', [])) for s in steps}
        for s in steps:
            s.setdefault('after', [])
            deps = [d for d in s['after'] if d in names]
            # A join runs after two or more steps; once verified, its receipt must cover all their changes.
            s['integrates'] = bool(s.get('integrates') or (
                len(deps) >= 2 and (not s.get('verified') or all(changed[d] <= changed[s['id']] for d in deps))))
        views = [step_view(s, results.get(s['task_id']), steps, now_ms) for s in steps]
        in_plan.update(s['task_id'] for s in steps)
        project = clean(doc.get('project') or (status_project(status, steps[0]['task_id']) if steps else '?'), 64)
        done = sum(v['status'] == 'verified' for v in views)
        projects.setdefault(project, dict(name=project, plans=[], tasks=[], offline=project in offline))['plans'].append(
            dict(plan_id=clean(plan_id, 32), complete=bool(doc.get('complete')), steps=views,
                 progress=dict(verified=done, total=len(views)),
                 current_blocker=next((v['blocker'] for v in views if v['blocker']), None),
                 next=next((v['next'] for v in views if v['blocker'] and v['status'] != 'waiting_dependency'),
                           next((v['next'] for v in views if v['status'] != 'verified'), None))))
    for task in status.get('tasks', []):
        if task['task_id'] in in_plan:
            continue
        project = clean(task.get('project', '?'), 64)
        projects.setdefault(project, dict(name=project, plans=[], tasks=[], offline=project in offline))['tasks'].append(
            dict(task_id=clean(task['task_id'], 32), state=clean(task.get('state'), 32),
                 changed_count=len((results.get(task['task_id']) or {}).get('changed', []))))
    return dict(schema=SCHEMA, generated_ms=now_ms, source=source, read_only=True, stages=list(STAGES),
                projects=sorted(projects.values(), key=lambda p: p['name']))


def status_project(status, tid):
    return next((t.get('project') for t in status.get('tasks', []) if t['task_id'] == tid), '?')


def _cli(env, *args):
    try:
        done = sp.run([str(ROOT / 'dot-sandbox'), 'autopilot', *args, '--json'], env=env, capture_output=True, timeout=60)
    except (OSError, sp.TimeoutExpired):
        return None  # Trusted Autopilot runs in Linux; on Windows and macOS it is reached through ./dot-sandbox vm
    return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None


def collect(state_root, env=None):
    """Adapter: read-only calls against an Autopilot state root. Missing or unreadable state becomes offline."""
    env = dict(env or os.environ, DOT_SANDBOX_AUTOPILOT_ROOT=str(state_root))
    status = _cli(env, 'status')
    if status is None:
        return dict(schema=SCHEMA, generated_ms=int(time.time() * 1000), source='local', read_only=True,
                    stages=list(STAGES), projects=[], offline=True)
    plans_dir = Path(state_root) / 'autopilot' / 'operators'
    progresses = {}
    for path in sorted(plans_dir.glob('*.json')) if plans_dir.is_dir() else []:
        if path.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}', path.stem):
            continue
        doc = _cli(env, 'progress', path.stem)
        if doc:
            for s in doc.get('steps', []):
                s['after'] = s.get('after') or []
            progresses[path.stem] = doc
    results = {}
    exports = Path(state_root) / 'autopilot' / 'exports'
    for task in status.get('tasks', []):
        file = exports / task['task_id'] / 'result.json'
        if file.is_file() and not file.is_symlink() and file.stat().st_size < 1 << 20:
            data = json.loads(file.read_text())
            results[task['task_id']] = {k: data.get(k) for k in ('changed', 'deleted', 'checks', 'grant', 'at_ms')}
    return build(status, progresses, results)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Print the read-only dashboard view model as JSON.')
    parser.add_argument('--state', type=Path, default=os.environ.get('DOT_SANDBOX_AUTOPILOT_ROOT'))
    args = parser.parse_args(argv)
    if not args.state:
        print('Set --state or DOT_SANDBOX_AUTOPILOT_ROOT', file=sys.stderr)
        return 2
    print(json.dumps(collect(args.state), indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
