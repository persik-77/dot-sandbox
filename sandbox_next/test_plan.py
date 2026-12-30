"""Approved plans that run by themselves: parallel steps, integration, limits and recovery, through the public CLI."""
import json
import os
import shutil
import signal
import subprocess as sp
import sys
import time
import unittest
from unittest.mock import patch

from autopilot import job_container, project_runner, release
from autopilot.verification import _patch
from sandbox_next import test_trusted_flow as flow
from sandbox_next.test_project_grant import FILES, IMAGE, ROOT

STORE_TEST, THEME_TEST, NOTES_TEST = 'tests/test_store.py', 'tests/test_theme.py', 'tests/test_notes.py'
UNITS, script = flow.UNITS, flow.script
SAVES = '''import json
import tempfile
import unittest
from pathlib import Path
from settings.store import Store


class Saves(unittest.TestCase):
    def test_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            Store(tmp + '/s.json').save('theme', 'dark')
            self.assertEqual(json.loads(Path(tmp, 's.json').read_text()), {'theme': 'dark'})
'''
READS = '''import tempfile
import unittest
from pathlib import Path
from settings import preferences


class Reads(unittest.TestCase):
    def test_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 's.json').write_text('{"theme": "dark"}')
            self.assertEqual(preferences.get_theme(tmp + '/s.json'), 'dark')
'''
WAIT = 'import time; time.sleep(3)'


def step(name, files, after=(), before='', **changes):
    """One offline step that writes fixed files. New tests must fail without its change."""
    edited = [p for p in files if p in FILES and files[p] is not None]
    created = [p for p in files if p not in FILES]
    result = dict(id=name, goal=f'Complete the {name} step.', editable=edited, create=created, tests=created,
                  checks=UNITS, executor=script(files, before), after=list(after))
    removed = [p for p in files if files[p] is None]
    return dict(result, **({'delete': removed} if removed else {}), **changes)


STORE = step('store', {'settings/store.py': flow.STORE, STORE_TEST: SAVES}, before=WAIT)
THEME = step('theme', {'settings/preferences.py': flow.PREFERENCES, THEME_TEST: READS}, before=WAIT)
JOIN = dict(id='join', checks=UNITS, after=['store', 'theme'])


class Case(flow.Case):
    created = (STORE_TEST, THEME_TEST, NOTES_TEST)
    ttl = '600'

    def project(self, name, kind='folder', **options):
        return super().project(name, kind, ttl=self.ttl, **options)

    def config(self, steps, name='app', **changes):
        # Registering a project issues its grant, so each plan needs its own name.
        plan = self.plan(name, extra=('--create', *self.created, '--delete', 'settings/store.py'))
        for key in ('executor', 'create', 'tests', 'checks', 'editable', 'regression'):
            plan.pop(key)
        config = self.base/(name + '.json')
        config.write_text(json.dumps(dict(plan, steps=steps, **changes)))
        config.chmod(0o600)
        return config

    def begin(self, steps, name='app', **changes):
        config = self.config(steps, name, **changes)
        self.shown = self.autopilot('preview', 'example', '--config', config)['preview']
        plan = self.autopilot('plan', 'example', '--config', config, '--approve', self.shown['approval'])
        self.plan_id, self.source = plan['plan_id'], self.base/name
        return {s['id']: s['task_id'] for s in plan['steps']}

    def progress(self):
        found = self.autopilot('progress', self.plan_id)
        return found, {s['id']: s for s in found['steps']}

    def kinds(self, tid):
        return [e['kind'] for e in self.autopilot('history', tid)['events']]

    def exports(self):
        root = self.base/'state/autopilot/exports'
        return sorted(p.name for p in root.iterdir()) if root.exists() else []

    def untouched(self):
        for path, text in FILES.items():
            self.assertEqual((self.source/path).read_text(), text)
        self.assertFalse(any((self.source/p).exists() for p in self.created))

    def spawn(self):
        runner = sp.Popen([ROOT/'dot-sandbox', 'autopilot', 'run', '--all', '--json'], env=self.env,
                          stdout=sp.PIPE, stderr=sp.DEVNULL, start_new_session=True,
                          # A test run in the background inherits an ignored SIGINT.
                          preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(lambda: (runner.poll() is None and os.killpg(runner.pid, signal.SIGKILL), runner.communicate()))
        return runner

    def until(self, condition, limit=90):
        end = time.monotonic() + limit
        while not condition():
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)


class Settings(Case):
    """Refused before any container starts, so these need no image."""
    def refused_config(self, steps, name, **changes):
        self.autopilot('preview', 'example', '--config', self.config(steps, name, **changes), success=False)

    def test_defaults_keep_the_0_9_0_plan(self):
        ids = self.begin([STORE, THEME])
        self.assertEqual((self.shown['parallel'], self.shown['automatic_recoveries_per_step']), (1, 0))
        self.assertLessEqual(job_container.LIMITS.items(), self.shown['limits'].items())
        plan = json.loads((self.base/'state/autopilot/plans'/(ids['theme'] + '.json')).read_text())
        self.assertNotIn('resources', plan)
        self.assertEqual(set(plan['operator']), {'plan', 'step', 'after'})

    def test_profiles_are_finite_shown_and_part_of_the_approval(self):
        digests = set()
        for n, value in enumerate(('small', 'medium', 'large', dict(memory_bytes=1 << 28))):
            config = self.config([STORE], f'app{n}', resources=value)
            shown = self.autopilot('preview', 'example', '--config', config)['preview']
            self.assertEqual(shown['limits'], dict(job_container.expand(value), swap_bytes=0, network='none'))
            digests.add(shown['approval'])
        self.assertEqual(len(digests), 4)
        # A profile changed after the preview needs a new approval.
        config.write_text(config.read_text().replace(str(1 << 28), str(1 << 29)))
        self.autopilot('plan', 'example', '--config', config, '--approve', shown['approval'], success=False)
        self.assertEqual(self.autopilot('status')['tasks'], [])

    def test_unsafe_settings_are_refused(self):
        big = job_container.RESOURCES['large']
        for n, changes in enumerate([
                dict(resources='unlimited'), dict(resources={}), dict(resources=dict(cpus=0)),
                dict(resources=dict(cpus=True)), dict(resources=dict(network='host')),
                dict(resources=dict(memory_bytes=big['memory_bytes'] + 1)), dict(resources=dict(checks=-1)),
                dict(resources=dict(memory_bytes=1 << 26, tmp_bytes=1 << 27)), dict(resources=dict(files=3)),
                dict(resources=dict(source_bytes=10)), dict(resources=dict(timeout_s=10), timeout=11),
                dict(parallel=0), dict(parallel=5), dict(parallel=True), dict(recover=4), dict(recover=-1),
                dict(integrate=dict(id='store', checks=UNITS)), dict(integrate=dict(id='join')),
                dict(integrate=dict(id='join', checks=UNITS, after=['missing']))]):
            with self.subTest(changes):
                self.refused_config([STORE], f'bad{n}', **changes)
        self.refused_config([dict(STORE, executor='merge')], 'merge')
        self.refused_config([dict(STORE, resources='large')], 'per-step')

    def test_parallel_steps_need_separate_files(self):
        same = step('again', {'settings/store.py': flow.STORE + '\n'}, regression=True)
        self.refused_config([STORE, same], 'overlap', parallel=2)
        self.begin([STORE, dict(same, after=['store'])], 'ordered', parallel=2)
        self.begin([STORE, same], 'sequential')

    def test_missing_runtime_is_retried_a_bounded_number_of_times(self):
        ids = self.begin([STORE], recover=2)
        with (patch.dict(job_container._ENV, DOCKER_HOST=f'unix://{self.base}/absent.sock'),
              patch.object(project_runner.time, 'sleep') as slept, patch.object(release, '_clock') as clock):
            now = [time.time_ns() // 10**6]
            clock.side_effect = lambda: now.__setitem__(0, now[0] + 1) or now[0]
            slept.side_effect = lambda s: now.__setitem__(0, now[0] + int(s * 1000))
            done = project_runner.run(self.base/'state', None)
        waits = [c.args[0] for c in slept.call_args_list if c.args[0] > .5]
        self.assertEqual(len(waits), 2)
        self.assertLess(waits[0], waits[1])
        self.assertEqual([t['state'] for t in done['tasks']], ['NEEDS_INPUT'])
        self.assertNotIn('PROJECT_INTENT', self.kinds(ids['store']))
        found, steps = self.progress()
        self.assertEqual((found['status'], found['complete']), ('retry_delay', False))
        self.assertIn('retry_at_ms', steps['store'])

    def test_host_must_fit_every_parallel_step(self):
        info = dict(NCPU=2, MemTotal=1 << 40)
        plan = dict(resources=job_container.expand(dict(cpus=1)), operator=dict(parallel=2))
        with patch.object(job_container.sp, 'check_output', side_effect=lambda *a, **k: json.dumps(info)):
            job_container.capacity(plan)
            plan['operator']['parallel'] = 3
            with self.assertRaises(ValueError):
                job_container.capacity(plan)
            info.update(NCPU=64, MemTotal=(3 << 29) - 1)
            with self.assertRaises(ValueError):
                job_container.capacity(plan)

    def test_waiting_for_a_client_is_not_success(self):
        ids = self.begin([dict(STORE, executor='mcp'), step('notes', {NOTES_TEST: SAVES}, after=['store'])])
        self.assertEqual([t['state'] for t in self.autopilot('run', '--all', success=False)['tasks']], ['CREATED'])
        found, steps = self.progress()
        self.assertEqual((steps['store']['status'], steps['notes']['status']), ('waiting_for_client', 'waiting_dependency'))
        self.assertEqual((found['status'], found['complete'], found['last_verified']), ('waiting_for_client', False, None))
        self.assertIn(ids['store'], found['next'])
        self.autopilot('cancel', ids['store'])
        self.assertEqual({k: s['status'] for k, s in self.progress()[1].items()}, dict(store='cancelled', notes='blocked'))


class Merge(unittest.TestCase):
    """The deterministic join of verified results, without containers."""
    def join(self, base, steps, last):
        """steps: name -> (after, final tree)."""
        plans = {n: dict(executor=['x'], operator=dict(after=list(after))) for n, (after, _) in steps.items()}
        with (patch.object(project_runner, '_earlier', lambda _, plan: {n: plans[n] for n in plan['operator']['after']}),
              patch.object(project_runner, '_result', lambda _, tid: {p: (b, False) for p, b in steps[tid][1].items()})):
            tree = project_runner._start_tree(None, dict(operator=dict(after=last)), _patch.freeze(
                {p: (b, False) for p, b in base.items()}))
        return {p: b for p, b, _ in tree}

    def test_join(self):
        base = dict(a=b'1', b=b'1', c=b'1')
        first = dict(base, a=b'2')
        cases = [
            # Unrelated files.
            (dict(x=([], dict(base, a=b'2')), y=([], dict(base, b=b'2'))), dict(base, a=b'2', b=b'2')),
            # One branch changes a file again after the common step.
            (dict(o=([], first), x=(['o'], dict(first, a=b'3')), y=(['o'], dict(first, b=b'2'))), dict(base, a=b'3', b=b'2')),
            # A later step puts the original text back.
            (dict(o=([], first), x=(['o'], base), y=(['o'], dict(first, b=b'2'))), dict(base, b=b'2')),
            (dict(x=([], dict(a=b'1', b=b'1')), y=([], dict(base, d=b'4'))), dict(a=b'1', b=b'1', d=b'4')),
        ]
        for steps, expected in cases:
            for last in (['x', 'y'], ['y', 'x'], list(steps)):
                self.assertEqual(self.join(base, steps, last), expected)

    def test_conflicts(self):
        base = dict(a=b'1', b=b'1')
        for one, two in [(dict(a=b'2', b=b'1'), dict(a=b'3', b=b'1')), (dict(b=b'1'), dict(a=b'3', b=b'1')),
                         (dict(base, n=b'1'), dict(base, n=b'2'))]:
            for last in (['x', 'y'], ['y', 'x']):
                with self.assertRaises(project_runner.MergeConflict):
                    self.join(base, dict(x=([], one), y=([], two)), last)


@unittest.skipUnless(IMAGE, 'requires a local Python image')
class Run(Case):
    def spans(self, tid):
        events = self.autopilot('history', tid)['events']
        return [next(e['at_ms'] for e in events if e['kind'] == k) for k in ('PROJECT_INTENT', 'PROJECT_ACK')]

    def replay(self, tid):
        """Apply the exported patch to a fresh copy and run its tests there."""
        clean = self.base/('clean-' + tid)
        shutil.copytree(self.source, clean)
        sp.run(['git', 'init', '-q'], cwd=clean, check=True)
        sp.run(['git', 'apply', self.base/'state/autopilot/exports'/tid/'changes.patch'], cwd=clean, check=True)
        sp.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], cwd=clean, check=True, capture_output=True)
        return clean

    def test_parallel_steps_join_into_one_checked_patch(self):
        broken = step('broken', {NOTES_TEST: 'import unittest\n\n\nclass T(unittest.TestCase):\n'
                                             '    def test_x(self):\n        self.fail()\n'}, attempts=1)
        after = dict(step('after', {'settings/__init__.py': '"""x"""\n'}, after=['broken']), regression=True)
        ids = self.begin([broken, STORE, THEME, after], parallel=2, integrate=JOIN)
        self.assertEqual(self.shown['parallel'], 2)
        self.autopilot('run', '--all', success=False)
        found, steps = self.progress()
        self.assertEqual({k: s['status'] for k, s in steps.items()}, dict(
            broken='failed', store='verified', theme='verified', after='blocked', join='verified'))
        self.assertEqual((found['complete'], found['last_verified']), (False, 'join'))
        (a, b), (c, d) = self.spans(ids['store']), self.spans(ids['theme'])
        self.assertLess(max(a, c), min(b, d))
        self.assertEqual(self.exports(), sorted(ids[k] for k in ('store', 'theme', 'join')))
        result, _ = self.result(ids['join'])
        self.assertEqual(result['changed'], sorted(['settings/store.py', 'settings/preferences.py', STORE_TEST, THEME_TEST]))
        clean = self.replay(ids['join'])
        self.assertEqual((clean/'settings/store.py').read_text(), flow.STORE)
        self.untouched()
        # A second wakeup repeats nothing.
        self.assertEqual([t['attempts'] for t in self.autopilot('run', '--all', success=False)['tasks']], [0])
        self.assertEqual(self.kinds(ids['join']).count('PROJECT_INTENT'), 1)

    def test_steps_that_only_break_together_are_not_exported(self):
        same = 'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        from pathlib import Path\n' \
               '        self.assertTrue(Path("settings/store.py").read_text() != {!r})\n' \
               '        self.assertFalse(Path({!r}).exists())\n'
        one = step('store', {'settings/store.py': flow.STORE, STORE_TEST: same.format(FILES['settings/store.py'], THEME_TEST)})
        ids = self.begin([one, THEME], integrate=JOIN)
        self.autopilot('run', '--all', success=False)
        steps = self.progress()[1]
        self.assertEqual({k: s['status'] for k, s in steps.items()}, dict(store='verified', theme='verified', join='failed'))
        self.assertNotIn(ids['join'], self.exports())

    def test_overlap_and_a_stale_receipt_never_export(self):
        other = step('theme', {'settings/store.py': flow.STORE + '# other\n', THEME_TEST: SAVES})
        ids = self.begin([STORE, other], integrate=JOIN)
        self.autopilot('run', '--all', success=False)
        self.assertNotIn(ids['join'], self.exports())
        self.assertIn('Unrelated steps changed the same file', self.refused(ids['join']))
        self.assertEqual(self.progress()[1]['join']['status'], 'blocked')
        self.assertIn('conflict', [e['detail'].get('reason') for e in self.projects('activity', ids['join'])])
        ids = self.begin([STORE, THEME], 'second', integrate=JOIN)
        for name in ('store', 'theme'):
            self.autopilot('run', ids[name])
        receipt = self.base/'state/autopilot/exports'/ids['store']/'changes.patch'
        receipt.write_bytes(receipt.read_bytes() + b'\n')
        self.autopilot('run', '--all', success=False)
        self.assertNotIn(ids['join'], self.exports())
        self.assertEqual(self.progress()[1]['store']['status'], 'blocked')

    def test_killed_runner_continues_from_one_approval(self):
        ids = self.begin([STORE, THEME], parallel=2, recover=1, attempts=2, integrate=JOIN)
        runner = self.spawn()
        self.until(lambda: all(self.containers(ids[k]) and 'PROJECT_INTENT' in self.kinds(ids[k]) for k in ('store', 'theme')))
        self.assertEqual(self.progress()[1]['store']['status'], 'working')
        # A competing wakeup is refused while the first one works.
        self.assertEqual(self.autopilot('run', '--all', success=False)['code'], 'conflict')
        os.killpg(runner.pid, signal.SIGKILL)
        runner.wait()
        self.assertEqual(self.progress()[1]['store']['status'], 'retry_delay')
        self.autopilot('run', '--all')
        found, steps = self.progress()
        self.assertTrue(found['complete'])
        self.assertEqual([steps[k]['attempts'] for k in ('store', 'theme', 'join')], [2, 2, 1])
        self.assertEqual(self.exports(), sorted(ids.values()))
        for tid in ids.values():
            self.assertEqual(self.kinds(tid).count('PROJECT_EXPORTED'), 1)
            self.assertFalse(self.containers(tid))
        self.replay(ids['join'])
        self.untouched()

    def test_without_the_setting_a_killed_step_waits_for_the_owner(self):
        ids = self.begin([STORE], attempts=2)
        runner = self.spawn()
        self.until(lambda: self.containers(ids['store']) and 'PROJECT_INTENT' in self.kinds(ids['store']))
        os.killpg(runner.pid, signal.SIGKILL)
        runner.wait()
        self.assertEqual(self.progress()[1]['store']['status'], 'ambiguous_delivery')
        self.autopilot('run', '--all', success=False)
        self.assertEqual(self.progress()[1]['store']['status'], 'ambiguous_delivery')
        self.assertEqual(self.exports(), [])

    def test_death_around_the_export_leaves_one_export(self):
        """Simulated death: the process stops at one line, before or after the files are in place."""
        for name, target in (('before', '_export'), ('after', 'release._row')):
            with self.subTest(name):
                ids = self.begin([dict(STORE, executor=script({'settings/store.py': flow.STORE, STORE_TEST: SAVES}))], name,
                                 recover=1, attempts=2)
                tid = ids['store']
                real = project_runner._export

                def die(*args):
                    if name == 'after':
                        real(*args)
                    raise SystemExit
                with patch.object(project_runner, '_export', die), self.assertRaises(SystemExit):
                    project_runner.run(self.base/'state', None)
                self.assertNotIn('PROJECT_EXPORTED', self.kinds(tid))
                self.autopilot('run', '--all')
                self.assertEqual(self.kinds(tid).count('PROJECT_EXPORTED'), 1)
                self.assertEqual(self.result(tid)[0]['attempts'], 2)
                self.assertEqual([p for p in self.exports() if p == tid], [tid])

    def test_stop_during_parallel_work(self):
        for name, act, status in (
                ('revoked', lambda ids: self.projects('stop', 'task', 'revoked-fix'), 'blocked'),
                ('expired', lambda ids: None, 'blocked'),
                ('interrupted', lambda ids: runner.send_signal(signal.SIGINT), 'ambiguous_delivery'),
                ('changed', lambda ids: (self.source/'settings/store.py').write_text('x = 1\n'), 'blocked'),
                ('paused', lambda ids: [self.autopilot('pause', ids[k]) for k in ('store', 'theme')], 'paused')):
            with self.subTest(name):
                self.ttl = '20' if name == 'expired' else '600'
                slow = [dict(s, executor=flow.Plans.SLEEP) for s in (STORE, THEME)]
                ids = self.begin(slow, name, parallel=2, recover=1, attempts=2)
                runner = self.spawn()
                self.until(lambda ids=ids: all(self.containers(ids[k]) and 'PROJECT_INTENT' in self.kinds(ids[k])
                                               for k in ('store', 'theme')))
                act(ids)
                runner.wait(timeout=60)
                steps = self.progress()[1]
                self.assertEqual({s['status'] for s in steps.values()}, {status})
                self.assertFalse(any(self.containers(t) for t in ids.values()))
                # Another wakeup starts nothing.
                self.assertEqual(self.autopilot('run', '--all')['tasks'], [])
                self.assertEqual({k: s['attempts'] for k, s in self.progress()[1].items()}, dict(store=1, theme=1))
        self.assertEqual(self.exports(), [])

    def test_hung_step_ends_and_independent_work_continues(self):
        hung = dict(STORE, executor=flow.Plans.SLEEP, timeout=12)
        ids = self.begin([hung, THEME], attempts=1)
        began = time.monotonic()
        self.autopilot('run', '--all', success=False)
        self.assertLess(time.monotonic() - began, 60)
        self.assertFalse(self.containers(ids['store']))
        self.assertEqual({k: s['status'] for k, s in self.progress()[1].items()},
                         dict(store='ambiguous_delivery', theme='verified'))

    def test_custom_limits_hold_inside_the_container(self):
        tiny = dict(memory_bytes=1 << 27, processes=32, tmp_bytes=1 << 24)
        probe = ('from pathlib import Path as P, os\n'.replace(', os', '') + 'import os\n'
                 "assert P('/sys/fs/cgroup/memory.max').read_text() == '134217728\\n'\n"
                 "assert P('/sys/fs/cgroup/pids.max').read_text() == '32\\n'\n"
                 "s = os.statvfs('/tmp'); assert s.f_blocks * s.f_frsize == 1 << 24")
        ids = self.begin([step('store', {'settings/store.py': flow.STORE, STORE_TEST: SAVES}, before=probe)], resources=tiny)
        self.autopilot('run', '--all')
        self.assertLessEqual(tiny.items(), self.result(ids['store'])[0]['limits'].items())

    def test_too_small_host_holds_before_any_attempt(self):
        ids = self.begin([STORE], resources='small')
        real = job_container.capacity
        with patch.object(job_container, 'capacity', side_effect=ValueError):
            project_runner.run(self.base/'state', None)
        self.assertIn('less CPU or memory', self.refused(ids['store']))
        self.assertNotIn('PROJECT_INTENT', self.kinds(ids['store']))
        self.assertIs(job_container.capacity, real)
        self.autopilot('recover', ids['store'])
        self.autopilot('run', '--all')

    def test_native_sessions_share_the_approved_places(self):
        ids = self.begin([dict(STORE, executor='mcp'), dict(THEME, executor='mcp')], parallel=1, integrate=JOIN)
        first = flow.Client(self, ids['store'])
        self.assertEqual(self.progress()[1]['store']['status'], 'working')
        refused = sp.run([ROOT/'dot-sandbox', 'autopilot', 'mcp', ids['theme']], env=self.env, stdin=sp.DEVNULL,
                         capture_output=True, timeout=60)
        self.assertEqual(refused.returncode, 5)
        self.assertIn(b'approved number', refused.stderr)
        first.kill()
        self.assertEqual(self.progress()[1]['store']['status'], 'waiting_for_client')
        # A client that reconnects by itself repeats the same operation after a lost reply.
        for name, path, before, text, test, body in (
                ('store', 'settings/store.py', FILES['settings/store.py'], flow.STORE, STORE_TEST, SAVES),
                ('theme', 'settings/preferences.py', FILES['settings/preferences.py'], flow.PREFERENCES, THEME_TEST, READS)):
            client = flow.Client(self, ids[name])
            digest = client.call('read_file', path=path)['sha256']
            change = dict(path=path, sha256=digest, content=text, operation_id='edit-1')
            client.call('write_file', **change)
            client.kill()
            client = flow.Client(self, ids[name])
            self.assertTrue(client.call('write_file', **change)['repeated'])
            client.call('write_file', ok=False, **dict(change, content=text + '#'))
            client.call('write_file', path=test, sha256='', content=body, operation_id='edit-2')
            self.assertTrue(client.call('run_checks')['passed'])
            self.assertTrue(client.call('export_task')['exported'])
            client.close()
        self.autopilot('run', '--all')
        self.assertTrue(self.progress()[0]['complete'])
        self.replay(ids['join'])

    def test_check_and_edit_limits_apply_to_a_session(self):
        ids = self.begin([dict(STORE, executor='mcp')], resources=dict(checks=1, edits=1))
        client = flow.Client(self, ids['store'])
        client.call('write_file', path=STORE_TEST, sha256='', content=SAVES, operation_id='a')
        client.call('write_file', ok=False, path=THEME_TEST, sha256='', content=READS, operation_id='b')
        self.assertFalse(client.call('run_checks')['passed'])
        client.call('run_checks', ok=False, operation_id='again')


def load_tests(loader, _tests, _pattern):
    """Skip the cases inherited from the shared helper classes."""
    inherited = set(loader.getTestCaseNames(flow.Case))
    return unittest.TestSuite(case(name) for case in (Settings, Merge, Run)
                              for name in loader.getTestCaseNames(case) if name not in inherited)
