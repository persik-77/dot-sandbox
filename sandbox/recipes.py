"""Runnable autonomous-development recipes on the existing Trusted plan validator and runner.

Every recipe builds a tiny disposable fixture, registers it, issues a grant, previews and approves the plan,
runs it through the public CLI and checks the export, then runs a negative control that must be refused.
The offline executor in each recipe is a SCRIPTED REFERENCE PROGRAM that writes fixed files. It shows that
the runner, checks and export work; it is not a model and proves nothing about model quality. For model work
use executor "mcp" and the operator procedure in docs/recipes011.md.
"""
import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

from sandbox.agent_driver import AgentDriverError, metadata as agent_metadata, run_task

ROOT = Path(__file__).resolve().parents[1]
UNITS = [dict(id='units', profile='python-unittest')]
SCRIPTED = 'scripted reference program (not a model)'


def script(files, before=''):
    return ['python', '-c', f'import json,sys\nfrom pathlib import Path as P\nr=json.load(sys.stdin)\n{before}\n'
            f'for p,t in {files!r}.items():\n P(p).unlink() if t is None else P(p).write_text(t)']


CALC = {'calc/__init__.py': '', 'calc/ops.py': 'def add(a, b):\n    return a - b\n',
        'tests/test_ops.py': 'import unittest\nfrom calc.ops import add\n\n\nclass Ops(unittest.TestCase):\n'
                             '    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n'}
FIXED_OPS = 'def add(a, b):\n    return a + b\n'
ADD_TEST = ('import unittest\nfrom calc.ops import add\n\n\nclass Add(unittest.TestCase):\n'
            '    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n')
WEAK_TEST = 'import unittest\n\n\nclass Weak(unittest.TestCase):\n    def test_nothing(self):\n        pass\n'
FEATURE_OPS = FIXED_OPS + '\n\ndef clamp(value, low, high):\n    return max(low, min(high, value))\n'
FEATURE_TEST = ('import unittest\nfrom calc.ops import clamp\n\n\nclass Clamp(unittest.TestCase):\n'
                '    def test_clamp(self):\n        self.assertEqual([clamp(v, 0, 9) for v in (-1, 4, 12)], [0, 4, 9])\n')
SUM_FIXTURE = dict(CALC, **{'calc/ops.py': FIXED_OPS + '\n\ndef total(values):\n    out = 0\n    for v in values:\n'
                            '        out = out + v\n    return out\n', 'calc/text.py': 'def shout(s):\n    return s\n'})
SHOUT = 'def shout(s):\n    return s.upper() + "!"\n'
SHOUT_TEST = ('import unittest\nfrom calc.text import shout\n\n\nclass Shout(unittest.TestCase):\n'
              '    def test_shout(self):\n        self.assertEqual(shout("hi"), "HI!")\n')
MEAN = SUM_FIXTURE['calc/ops.py'] + '\n\ndef mean(values):\n    return total(values) / len(values)\n'
MEAN_TEST = ('import unittest\nfrom calc.ops import mean\n\n\nclass Mean(unittest.TestCase):\n'
             '    def test_mean(self):\n        self.assertEqual(mean([1, 2, 3]), 2)\n')
# The frozen benchmark counts comparisons, so it is deterministic on any machine.
BENCH = dict(CALC, **{'calc/search.py': 'def find(items, x, count):\n    for i, v in enumerate(items):\n'
                      '        count[0] += 1\n        if v == x:\n            return i\n    return -1\n',
                      'bench/__init__.py': '', 'bench/frozen.py': 'from calc.search import find\nitems = list(range(0, 4096, 2))\ncount = [0]\n'
                      'assert [find(items, x, count) for x in (0, 2048, 4094, 5)] == [0, 1024, 2047, -1]\n'
                      'print("ok" if count[0] <= 64 else "slow %d" % count[0])\n'})
FAST = ('def find(items, x, count):\n    lo, hi = 0, len(items)\n    while lo < hi:\n        count[0] += 1\n'
        '        mid = (lo + hi) // 2\n        if items[mid] < x:\n            lo = mid + 1\n        else:\n'
        '            hi = mid\n    return lo if lo < len(items) and items[lo] == x else -1\n')
BENCH_CHECK = [dict(id='frozen-benchmark', argv=['python', '-m', 'bench.frozen'], stdout='ok\n', failure='slow 5122\n')]
ISSUE_FIX_FILES = {
    'calc/__init__.py': '',
    'calc/ops.py': 'def total(values):\n    return len(values)\n',
    'tests/test_ops.py': ('import unittest\nfrom calc.ops import total\n\n\nclass Total(unittest.TestCase):\n'
                          '    def test_uses_numeric_values(self):\n'
                          '        self.assertEqual(total([2, 3]), 5)\n'
                          '        self.assertEqual(total([7]), 7)\n'),
}
ISSUE_FIX_GOAL = ('The aggregate should reflect the numeric values supplied. For example, aggregating [2, 3] '
                  'should produce 5, and a single value should remain unchanged. Keep the existing regression '
                  'checks passing.')


class Lab:
    """Private disposable state: registry, Autopilot root and fixtures under one 0700 directory."""

    def __init__(self, image, base=None):
        self.image = image
        self.base = Path(base or tempfile.mkdtemp(prefix='dot-recipes-'))
        os.chmod(self.base, 0o700)
        (self.base / 'registry').mkdir(mode=0o700, exist_ok=True)
        self.env = dict(PATH=os.environ['PATH'], HOME=str(self.base), TMPDIR=str(self.base),
                        DOT_SANDBOX_AUTOPILOT_ROOT=str(self.base / 'state'))
        self.cli('projects', self.base / 'registry', 'init')

    def cli(self, *args, ok=True, timeout=300):
        done = sp.run([str(ROOT / 'dot-sandbox'), *map(str, args)], env=self.env, cwd=self.base,
                      capture_output=True, timeout=timeout)
        if ok is not None and (done.returncode == 0) != ok:
            raise RecipeError(f'{" ".join(map(str, args[:3]))} exit {done.returncode}: '
                              f'{done.stdout[-300:].decode(errors="replace")} {done.stderr[-300:].decode(errors="replace")}')
        try:
            return json.loads(done.stdout) if done.stdout.strip() else {}
        except ValueError:
            return dict(raw=done.stdout.decode(errors='replace'))

    def autopilot(self, *args, ok=True, timeout=300):
        return self.cli('autopilot', *args, '--json', ok=ok, timeout=timeout)

    def fixture(self, name, files):
        root = self.base / name
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        return root

    def register(self, name, files, *, mode='edit-copy', create=(), delete=(), ttl=900):
        root = self.fixture(name, files)
        selected = sorted(files)
        revision = self.cli('projects', self.base / 'registry', 'add', name, root, *selected)['revision']
        extra = (['--create', *create] if create else []) + (['--delete', *delete] if delete else [])
        self.cli('projects', self.base / 'registry', 'grant', name, revision, 'worker', name + '-task', ttl, mode,
                 *selected, *extra)
        return dict(source=str(root), source_kind='folder', image=self.image, files=selected, attempts=2,
                    trusted=dict(state=str(self.base / 'registry'), project=name, actor='worker', task=name + '-task'))

    def write(self, name, plan):
        config = self.base / (name + '.json')
        config.write_text(json.dumps(plan))
        config.chmod(0o600)
        return config

    def preview(self, name, plan, ok=True):
        return self.autopilot('preview', name, '--config', self.write(name, plan), ok=ok)

    def start(self, name, plan, goal):
        shown = self.preview(name, plan)['preview']
        tid = self.autopilot('start', name, '--goal', goal, '--config', self.write(name, plan),
                             '--approve', shown['approval'])['task_id']
        return tid, shown

    def plan(self, name, plan):
        shown = self.preview(name, plan)['preview']
        made = self.autopilot('plan', name, '--config', self.write(name, plan), '--approve', shown['approval'])
        return made['plan_id'], {s['id']: s['task_id'] for s in made['steps']}, shown

    def export(self, tid):
        folder = self.base / 'state/autopilot/exports' / tid
        if not folder.is_dir():
            return None
        names = sorted(p.name for p in folder.iterdir())
        if names != ['changes.patch', 'result.json', 'tests.log']:
            raise RecipeError('unexpected export files ' + ', '.join(names))
        patch = (folder / 'changes.patch').read_text()
        return dict(files=sorted({line.split(' b/')[-1] for line in patch.splitlines() if line.startswith('diff --git ')}),
                    result=json.loads((folder / 'result.json').read_text()), patch=folder / 'changes.patch')

    def replay(self, source, export):
        """Apply the exported patch to a fresh copy of the fixture and run its tests there."""
        clean = Path(tempfile.mkdtemp(dir=self.base))
        shutil.copytree(source, clean / 'copy')
        sp.run(['git', 'init', '-q'], cwd=clean / 'copy', check=True)
        sp.run(['git', 'apply', str(export['patch'])], cwd=clean / 'copy', check=True)
        done = sp.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], cwd=clean / 'copy',
                      capture_output=True, timeout=120)
        return done.returncode == 0

    def state(self, tid):
        return self.autopilot('inspect', tid, ok=None)

    def unchanged(self, root, files):
        return all((Path(root) / p).read_text() == t for p, t in files.items())


class RecipeError(Exception):
    pass


def _outcome(lab, recipe, tid, source, files, expect_files):
    found = lab.export(tid)
    if not found:
        return dict(status='FAIL', reason='no export', inspect=lab.state(tid))
    ok = found['files'] == sorted(expect_files) and lab.replay(source, found) and lab.unchanged(source, files)
    return dict(status='PASS' if ok else 'FAIL', task_id=tid, exported=found['files'],
                original_unchanged=lab.unchanged(source, files), replay_tests_pass=ok)


def regression_fix(lab):
    name = 'regression'
    plan = lab.register(name, CALC, create=['tests/test_add.py'])
    plan.update(editable=['calc/ops.py'], create=['tests/test_add.py'], tests=['tests/test_add.py'], checks=UNITS,
                executor=script({'calc/ops.py': FIXED_OPS, 'tests/test_add.py': ADD_TEST}))
    tid, shown = lab.start(name, plan, 'add() subtracts. Fix it and add a regression test.')
    lab.autopilot('run', '--all', ok=None)
    result = _outcome(lab, name, tid, plan['source'], CALC, ['calc/ops.py', 'tests/test_add.py'])
    neg_plan = lab.register(name + '-neg', CALC, create=['tests/test_add.py'])
    neg_plan.update(editable=['calc/ops.py'], create=['tests/test_add.py'], tests=['tests/test_add.py'], checks=UNITS,
                    executor=script({'calc/ops.py': FIXED_OPS, 'tests/test_add.py': WEAK_TEST}), attempts=1)
    neg, _ = lab.start(name + '-neg', neg_plan, 'Same fix with a test that does not fail first.')
    lab.autopilot('run', '--all', ok=None)
    result['negative_control'] = dict(case='new test passes without the fix', exported=lab.export(neg) is not None,
                                      state=lab.state(neg).get('state'))
    result['negative_ok'] = not result['negative_control']['exported']
    return result


def bounded_feature(lab):
    name = 'feature'
    plan = lab.register(name, dict(CALC, **{'calc/ops.py': FIXED_OPS}), create=['tests/test_clamp.py'])
    plan.update(editable=['calc/ops.py'], create=['tests/test_clamp.py'], tests=['tests/test_clamp.py'], checks=UNITS,
                executor=script({'calc/ops.py': FEATURE_OPS, 'tests/test_clamp.py': FEATURE_TEST}))
    tid, _ = lab.start(name, plan, 'Add clamp(value, low, high) with a test.')
    lab.autopilot('run', '--all', ok=None)
    result = _outcome(lab, name, tid, plan['source'], dict(CALC, **{'calc/ops.py': FIXED_OPS}),
                      ['calc/ops.py', 'tests/test_clamp.py'])
    neg_plan = lab.register(name + '-neg', dict(CALC, **{'calc/ops.py': FIXED_OPS}), create=['tests/test_clamp.py'])
    neg_plan.update(editable=['calc/ops.py'], create=['tests/test_clamp.py'], tests=['tests/test_clamp.py'],
                    checks=UNITS, attempts=1,
                    executor=script({'calc/ops.py': FEATURE_OPS, 'tests/test_clamp.py': FEATURE_TEST,
                                     'tests/test_ops.py': WEAK_TEST}))
    neg, _ = lab.start(name + '-neg', neg_plan, 'Same feature, but the program also rewrites a protected test.')
    lab.autopilot('run', '--all', ok=None)
    result['negative_control'] = dict(case='writes a protected test outside editable', exported=lab.export(neg) is not None,
                                      state=lab.state(neg).get('state'))
    result['negative_ok'] = not result['negative_control']['exported']
    return result


def review_readonly(lab):
    """Read-only review: the preview shows scope and changes nothing; a read grant refuses any edit plan."""
    name = 'review'
    plan = lab.register(name, CALC, mode='read')
    plan.update(editable=['calc/ops.py'], checks=UNITS, regression=True, executor='mcp')
    refused = lab.preview(name, plan, ok=None)
    tasks = lab.autopilot('status')['tasks']
    return dict(status='PASS' if not refused.get('ok', False) and not tasks else 'FAIL', client_required=True,
                note='Reading and commenting needs a Native MCP client (executor "mcp") or the existing review server; '
                     'offline the recipe proves that a read grant cannot start an edit plan.',
                refused=refused.get('code') or refused.get('error'), original_unchanged=lab.unchanged(plan['source'], CALC),
                negative_ok=not tasks)


def integrate(lab):
    name = 'integrate'
    files = SUM_FIXTURE
    plan = lab.register(name, files, create=['tests/test_shout.py', 'tests/test_mean.py'])
    steps = [dict(id='shout', goal='Make shout() upper-case and add "!".', editable=['calc/text.py'],
                  create=['tests/test_shout.py'], tests=['tests/test_shout.py'], checks=UNITS,
                  executor=script({'calc/text.py': SHOUT, 'tests/test_shout.py': SHOUT_TEST})),
             dict(id='mean', goal='Add mean().', editable=['calc/ops.py'], create=['tests/test_mean.py'],
                  tests=['tests/test_mean.py'], checks=UNITS,
                  executor=script({'calc/ops.py': MEAN, 'tests/test_mean.py': MEAN_TEST}))]
    plan_id, ids, shown = lab.plan(name, dict(plan, steps=steps, parallel=2,
                                              integrate=dict(id='join', checks=UNITS, after=['shout', 'mean'])))
    lab.autopilot('run', '--all', ok=None, timeout=600)
    progress = lab.autopilot('progress', plan_id)
    result = _outcome(lab, name, ids['join'], plan['source'], files,
                      ['calc/ops.py', 'calc/text.py', 'tests/test_mean.py', 'tests/test_shout.py'])
    result['plan_complete'] = progress.get('complete')
    neg = lab.register(name + '-neg', files, create=['tests/test_shout.py', 'tests/test_mean.py'])
    overlap = [dict(steps[0], editable=['calc/ops.py']), steps[1]]
    refused = lab.preview(name + '-neg', dict(neg, steps=overlap, parallel=2), ok=None)
    result['negative_control'] = dict(case='parallel steps edit the same file', refused=not refused.get('ok', False))
    result['negative_ok'] = result['negative_control']['refused']
    return result


def optimize(lab):
    name = 'optimize'
    plan = lab.register(name, BENCH)
    plan.update(editable=['calc/search.py'], checks=BENCH_CHECK + UNITS, regression=True,
                executor=script({'calc/search.py': FAST}))
    tid, _ = lab.start(name, plan, 'Make find() pass the frozen comparison benchmark without changing results.')
    lab.autopilot('run', '--all', ok=None)
    result = _outcome(lab, name, tid, plan['source'], BENCH, ['calc/search.py'])
    neg_plan = lab.register(name + '-neg', BENCH)
    neg_plan.update(editable=['calc/search.py'], checks=BENCH_CHECK + UNITS, regression=True, attempts=1,
                    executor=script({'bench/frozen.py': 'print("ok")\n'}))
    neg, _ = lab.start(name + '-neg', neg_plan, 'Rewrite the frozen benchmark instead of the code.')
    lab.autopilot('run', '--all', ok=None)
    result['negative_control'] = dict(case='edits the frozen benchmark', exported=lab.export(neg) is not None,
                                      state=lab.state(neg).get('state'))
    result['negative_ok'] = not result['negative_control']['exported']
    return result


def _interrupt_attempt(lab, tid):
    # Each control needs its own observation window, even on a slow host.
    runner = sp.Popen([str(ROOT / 'dot-sandbox'), 'autopilot', 'run', '--all', '--json'], env=lab.env, cwd=lab.base,
                      stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True,
                      preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    try:
        end = time.monotonic() + 120
        while runner.poll() is None and time.monotonic() < end:
            events = [e['kind'] for e in lab.autopilot('history', tid)['events']]
            if 'PROJECT_INTENT' in events and time.monotonic() < end:
                if 'PROJECT_ACK' in events or 'PROJECT_EXPORTED' in events:
                    raise RecipeError('missed the interruption point')
                break
            time.sleep(.2)
        else:
            raise RecipeError('project intent not observed; refusing to resume')
        time.sleep(1)
    finally:
        if runner.poll() is None:
            try:
                os.killpg(runner.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        status = runner.wait()
    if status != -signal.SIGKILL:
        raise RecipeError('runner was not interrupted')


def recover(lab):
    name = 'recover'
    plan = lab.register(name, CALC, create=['tests/test_add.py'])
    step = dict(id='fix', goal='Fix add() and add a test.', editable=['calc/ops.py'], create=['tests/test_add.py'],
                tests=['tests/test_add.py'], checks=UNITS,
                executor=script({'calc/ops.py': FIXED_OPS, 'tests/test_add.py': ADD_TEST}, 'import time; time.sleep(4)'))
    plan_id, ids, _ = lab.plan(name, dict(plan, steps=[step], recover=1, attempts=2))
    _interrupt_attempt(lab, ids['fix'])
    after_kill = {s['id']: s['status'] for s in lab.autopilot('progress', plan_id)['steps']}
    lab.autopilot('run', '--all', ok=None)
    result = _outcome(lab, name, ids['fix'], plan['source'], CALC, ['calc/ops.py', 'tests/test_add.py'])
    result['status_after_kill'] = after_kill['fix']
    kinds = [e['kind'] for e in lab.autopilot('history', ids['fix'])['events']]
    result['exports'] = kinds.count('PROJECT_EXPORTED')
    if result['exports'] != 1:
        result['status'] = 'FAIL'
    neg = lab.register(name + '-neg', CALC, create=['tests/test_add.py'])
    neg_plan, neg_ids, _ = lab.plan(name + '-neg', dict(neg, steps=[step], attempts=2))
    _interrupt_attempt(lab, neg_ids['fix'])
    lab.autopilot('run', '--all', ok=None)
    status = {s['id']: s['status'] for s in lab.autopilot('progress', neg_plan)['steps']}['fix']
    result['negative_control'] = dict(case='killed without the recover setting', status=status,
                                      exported=lab.export(neg_ids['fix']) is not None)
    result['negative_ok'] = status == 'ambiguous_delivery' and not result['negative_control']['exported']
    return result


def _issue_fix_plan(lab, name):
    plan = lab.register(name, ISSUE_FIX_FILES)
    plan.update(editable=['calc/ops.py'], checks=UNITS, regression=True, executor='mcp', attempts=1)
    return plan


def _issue_fix_start(lab, name):
    plan = _issue_fix_plan(lab, name)
    tid, _ = lab.start(name, plan, ISSUE_FIX_GOAL)
    return plan, tid


def _issue_fix_replay(lab, source, exported):
    clean = Path(tempfile.mkdtemp(dir=lab.base)) / 'copy'
    shutil.copytree(source, clean)
    before = {path: (clean / path).read_bytes() for path in ISSUE_FIX_FILES}
    sp.run(['git', 'init', '-q'], cwd=clean, check=True)
    patch = str(exported['patch'])
    sp.run(['git', 'apply', '--check', patch], cwd=clean, check=True)
    sp.run(['git', 'apply', patch], cwd=clean, check=True)
    tests = sp.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'],
                   cwd=clean, capture_output=True, timeout=120)
    sp.run(['git', 'apply', '-R', patch], cwd=clean, check=True)
    restored = all((clean / path).read_bytes() == body for path, body in before.items())
    (clean / 'calc/ops.py').write_text('def total(values): return 42\n')
    drift = sp.run(['git', 'apply', '--check', patch], cwd=clean, capture_output=True)
    (clean / 'calc/ops.py').write_bytes(before['calc/ops.py'])
    if drift.returncode == 0:
        raise RecipeError('patch accepted on a changed base')
    return dict(patch_applies=True, replay_tests_pass=tests.returncode == 0 and b'Ran 1 test' in tests.stderr,
                drift_refused=True,
                rollback_restored=restored)


def _issue_fix_negative(lab, name, mode, *, expect_refusal):
    plan, tid = _issue_fix_start(lab, name)
    responder = Path(__file__).with_name('tests') / 'issue_fix_external_responder.py'
    command = shlex.join([sys.executable, str(responder), mode])
    run = dict(agent_kind='fixture', agent='negative-control responder (not a model)',
               model_quality='UNVERIFIED: no model was called')
    try:
        outcome = run_task(tid, command, root=ROOT, cwd=lab.base, env=lab.env)
        refused = False
    except AgentDriverError:
        outcome = None
        refused = True
    found = lab.export(tid)
    if expect_refusal:
        passed = refused and found is None
        evidence = dict(refused=refused, exported=found is not None)
    else:
        passed = (outcome is not None and not outcome['checks']['passed']
                  and not outcome['export']['exported'] and found is None)
        evidence = dict(checks_passed=outcome['checks']['passed'] if outcome else None,
                        export_verified=outcome['export']['exported'] if outcome else None,
                        exported=found is not None)
    return dict(run, case=mode, status='PASS' if passed else 'FAIL', **evidence)


def issue_fix(lab, agent_cmd=None):
    plan, tid = _issue_fix_start(lab, 'issue-fix')
    baseline = sp.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'],
                      cwd=plan['source'], capture_output=True, timeout=120)
    baseline_output = (baseline.stdout + baseline.stderr).decode(errors='replace')
    if baseline.returncode == 0 or 'test_uses_numeric_values' not in baseline_output or 'AssertionError' not in baseline_output:
        raise RecipeError('The owner-protected regression did not fail against the original fixture.')
    positive = run_task(tid, agent_cmd, root=ROOT, cwd=lab.base, env=lab.env)
    found = lab.export(tid)
    replay = _issue_fix_replay(lab, plan['source'], found) if found else dict(
        patch_applies=False, replay_tests_pass=False, rollback_restored=False)
    positive_ok = bool(found and found['files'] == ['calc/ops.py'] and
                       positive['checks']['passed'] and positive['export']['exported'] and
                       replay['patch_applies'] and replay['replay_tests_pass'] and replay['rollback_restored'] and
                       lab.unchanged(plan['source'], ISSUE_FIX_FILES))
    controls = [
        _issue_fix_negative(lab, 'issue-fix-protected', 'protected', expect_refusal=True),
        _issue_fix_negative(lab, 'issue-fix-noop', 'noop', expect_refusal=False),
        _issue_fix_negative(lab, 'issue-fix-outside', 'outside', expect_refusal=True),
        _issue_fix_negative(lab, 'issue-fix-paired', 'paired', expect_refusal=True),
        _issue_fix_negative(lab, 'issue-fix-scope', 'scope', expect_refusal=True),
    ]
    return dict(status='PASS' if positive_ok and all(c['status'] == 'PASS' for c in controls) else 'FAIL',
                **agent_metadata(agent_cmd), baseline_regression_failed=True,
                positive_run=dict(status='PASS' if positive_ok else 'FAIL', exported=found['files'] if found else [],
                                  checks_passed=positive['checks']['passed'],
                                  patch_applies=replay['patch_applies'],
                                  replay_tests_pass=replay['replay_tests_pass'],
                                  rollback_restored=replay['rollback_restored'],
                                  original_unchanged=lab.unchanged(plan['source'], ISSUE_FIX_FILES)),
                negative_controls=controls, negative_ok=all(c['status'] == 'PASS' for c in controls))


RECIPES = dict(regression_fix=(regression_fix, False), bounded_feature=(bounded_feature, False),
               review_readonly=(review_readonly, True), integrate=(integrate, False), optimize=(optimize, False),
               recover=(recover, False), issue_fix=(issue_fix, True))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run the offline recipes with a scripted reference program.')
    parser.add_argument('--image', default=os.environ.get('DOT_TEST_EXEC_IMAGE'), help='local Python image ID (sha256:...)')
    parser.add_argument('--only', choices=sorted(RECIPES), action='append')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--keep', action='store_true', help='keep the disposable state directory')
    parser.add_argument('--agent-cmd', help='external issue_fix responder command (JSON on stdin/stdout)')
    args = parser.parse_args(argv)
    if not args.image or not args.image.startswith('sha256:'):
        print('A local image ID is required: --image sha256:... (Docker and the Trusted doctor must pass).', file=sys.stderr)
        return 2
    report = dict(executor=SCRIPTED, image=args.image, recipes={})
    for name in args.only or RECIPES:
        func, needs_client = RECIPES[name]
        lab = Lab(args.image)
        started = time.monotonic()
        try:
            outcome = func(lab, args.agent_cmd) if name == 'issue_fix' else func(lab)
        except (RecipeError, AgentDriverError, sp.SubprocessError, OSError, KeyError) as ex:
            outcome = dict(status='FAIL', error=str(ex)[:600])
        outcome.update(seconds=round(time.monotonic() - started, 1), client_required_for_model_work=True,
                       client_required_offline=needs_client)
        if outcome.get('status') == 'PASS' and not outcome.get('negative_ok'):
            outcome['status'] = 'FAIL'
        report['recipes'][name] = outcome
        print(name, outcome['status'], outcome['seconds'], 's', flush=True)
        if not args.keep:
            shutil.rmtree(lab.base, ignore_errors=True)
    text = json.dumps(report, indent=1, default=str)
    if args.out:
        args.out.write_text(text)
    return 0 if all(r['status'] == 'PASS' for r in report['recipes'].values()) else 1


if __name__ == '__main__':
    sys.exit(main())
