"""Trusted loops, plans, checkpoints, stop and Native MCP through the public CLI.

Set DOT_TEST_EXEC_IMAGE to a local Python image. DOT_TEST_IMAGE adds the Node profile
and DOT_TEST_PYTEST_IMAGE the pytest profile.
"""
import json
import os
from pathlib import Path
import select
import subprocess as sp
import threading
import time
import unittest
from unittest.mock import patch

from autopilot import job_container, project_runner, release
from autopilot.verify46 import _patch
from native_mcp074.trusted import Broker
from native_mcp074.workspace import Public
from sandbox_next.test_project_grant import EDITABLE, FILES, IMAGE, ROOT, SELECTED, Trusted as Base

NODE = os.getenv('DOT_TEST_IMAGE')
PYTEST = os.getenv('DOT_TEST_PYTEST_IMAGE')
# Assembled at run time, so this file itself never matches the secret rules.
MARKER = 'gh' + 'p_' + 'SYNTHETICmarker0123456789abcdefghijkl'
STORE = FILES['settings/store.py'].replace(
    'self.data[key] = value\n', 'self.data[key] = value\n        self.path.write_text(json.dumps(self.data))\n')
PREFERENCES = FILES['settings/preferences.py'].replace("'ui.theme'", "'theme'")
REGRESSION = '''import subprocess
import sys
import tempfile
import unittest


class Restart(unittest.TestCase):
    def test_survives_restart(self):
        code = 'import sys; from settings import preferences as p; '
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/s.json'
            subprocess.run([sys.executable, '-c', code + 'p.set_theme(sys.argv[1], "dark")', path], check=True)
            out = subprocess.check_output([sys.executable, '-c', code + 'print(p.get_theme(sys.argv[1]))', path])
        self.assertEqual(out, b'dark\\n')
'''
NEW = 'tests/test_restart.py'
UNITS = [dict(id='units', profile='python-unittest')]


def script(files, before=''):
    """An executor that writes fixed files. None deletes one."""
    return ['python', '-c', f'import json,sys\nfrom pathlib import Path as P\nr=json.load(sys.stdin)\n{before}\n'
            f'for p,t in {files!r}.items():\n P(p).unlink() if t is None else P(p).write_text(t)']


class Client:
    """Minimal stdio client. It speaks the wire protocol and trusts nothing else."""
    def __init__(self, case, tid):
        self.proc = sp.Popen([ROOT/'dot-sandbox', 'autopilot', 'mcp', tid], env=case.env, stdin=sp.PIPE,
                             stdout=sp.PIPE, stderr=sp.DEVNULL)
        case.addCleanup(self.close)
        self.count = 0
        self.rpc('initialize', protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='t', version='1'))
        self.send(method='notifications/initialized')

    def send(self, **fields):
        self.proc.stdin.write(json.dumps(dict(jsonrpc='2.0', **fields)).encode() + b'\n')
        self.proc.stdin.flush()

    def read(self, timeout=60):
        if not select.select([self.proc.stdout], [], [], timeout)[0]:
            raise TimeoutError
        line = self.proc.stdout.readline()
        if not line:
            raise EOFError
        return json.loads(line)

    def rpc(self, method, **params):
        self.count += 1
        self.send(id=self.count, method=method, params=params)
        reply = self.read()
        assert reply['id'] == self.count
        return reply['result']

    def call(self, name, ok=True, **args):
        result = self.rpc('tools/call', name=name, arguments=args)
        assert result['isError'] is not ok, result['structuredContent']
        return result['structuredContent']

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
        self.proc.stdout.close()

    def kill(self):
        self.proc.kill()
        self.proc.wait()


class Case(Base):
    def plan(self, name, kind='folder', extra=('--create', NEW, 'settings/__main__.py', '--delete', 'settings/store.py'),
             **changes):
        plan = self.project(name, kind, extra=extra)
        plan.update(create=[NEW], tests=[NEW], checks=UNITS, regression=False, editable=EDITABLE[:2], attempts=2,
                    executor=script({'settings/store.py': STORE, 'settings/preferences.py': PREFERENCES,
                                     NEW: REGRESSION}))
        plan.update(changes)
        return plan

    def result(self, tid):
        export = self.base/'state/autopilot/exports'/tid
        self.assertEqual({p.name for p in export.iterdir()}, {'changes.patch', 'tests.log', 'result.json'})
        return json.loads((export/'result.json').read_text()), (export/'changes.patch').read_text()

    def everything(self):
        """All stored and exported bytes outside the project folders."""
        return b''.join(p.read_bytes() for top in ('state', 'registry') for p in (self.base/top).rglob('*') if p.is_file())

    def work_plan(self, steps, name='app', **changes):
        plan = self.plan(name, **changes)
        for key in ('executor', 'create', 'tests', 'checks', 'editable'):
            plan.pop(key)
        config = self.base/'steps.json'
        config.write_text(json.dumps(dict(plan, steps=steps)))
        config.chmod(0o600)
        digest = self.autopilot('preview', 'example', '--config', config)['preview']['approval']
        return self.autopilot('plan', 'example', '--config', config, '--approve', digest)


class Offline(unittest.TestCase):
    def test_runner_output_needs_real_tests(self):
        unit, pytest, node = (job_container.PROFILES[k][1] for k in ('python-unittest', 'python-pytest', 'node-test'))
        self.assertEqual(unit('..\nRan 2 tests in 0.0s\n\nOK (skipped=1)\n'), (2, 1, True))
        self.assertEqual(unit('Ran 2 tests in 0.0s\n\nFAILED (failures=1)\n'), (2, 0, False))
        self.assertEqual(unit('\nRan 0 tests in 0.0s\n\nNO TESTS RAN\n'), (0, 0, False))
        self.assertIsNone(unit('No module named unittest'))
        self.assertEqual(pytest('2 passed, 1 skipped in 0.1s'), (3, 1, True))
        self.assertEqual(pytest('1 failed, 2 passed in 0.1s'), (3, 0, False))
        self.assertIsNone(pytest('no tests ran in 0.1s'))
        self.assertIsNone(pytest('No module named pytest'))
        self.assertIsNone(node('TAP version 13'))
        self.assertEqual(node('# tests 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n'), (1, 0, True))

    def test_deletion_patch_must_match(self):
        body = b'a\nb\n'
        width = '0'*40
        patch = (f'diff --git a/x.py b/x.py\ndeleted file mode 100644\nindex {_patch._blob_id(body, 40).decode()}..{width}\n'
                 '--- a/x.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-a\n-b\n').encode()
        _patch.verify_patch(patch, {'x.py': ((body, False), None)}, source_commit=width)
        for bad in ({'x.py': ((body, True), None)}, {'x.py': ((b'a\nc\n', False), None)},
                    {'x.py': ((body, False), b'')}, {'y.py': ((body, False), None)}):
            with self.assertRaises(ValueError):
                _patch.verify_patch(patch, bad, source_commit=width)
        with self.assertRaises(ValueError):
            _patch.patch_paths(patch)


class Rules(Case):
    def test_create_and_delete_need_their_own_permission(self):
        plan = self.plan('app', extra=())
        self.start(plan, False)
        plan.update(create=[], tests=[], regression=True, delete=['settings/store.py'])
        self.start(plan, False)
        good = self.plan('good')
        self.start(dict(good, create=[NEW, 'other.py']), False)
        self.start(dict(good, delete=['settings/__init__.py']), False)
        self.start(dict(good, tests=[]), False)
        self.start(dict(good, checks=[dict(id='units', profile='unknown')]), False)
        self.start(dict(good, operator={}), False)
        self.assertEqual(self.autopilot('status')['tasks'], [])

    def test_preview_lists_the_scope_and_binds_approval(self):
        plan = self.plan('app')
        config = self.base/'plan.json'
        config.write_text(json.dumps(plan))
        config.chmod(0o600)
        seen = self.autopilot('preview', 'example', '--config', config)['preview']
        self.assertEqual((seen['readable'], seen['network'], seen['outbound'], seen['reference']),
                         (SELECTED, 'none', 'Nothing leaves this machine.', None))
        step, = seen['steps']
        self.assertEqual((step['writable'], step['creatable'], step['deletable']), (EDITABLE[:2], [NEW], []))
        self.assertEqual(step['checks'][0]['command'][:4], ['python', '-B', '-m', 'unittest'])
        self.assertIn('stop task app-fix', seen['stop'])
        self.assertEqual(self.autopilot('status')['tasks'], [])
        for approve in ([], ['--approve', '0'*64]):
            self.autopilot('start', 'example', '--goal', 'Fix it now please', '--config', config, *approve, success=False)
        plan['attempts'] = 1
        config.write_text(json.dumps(plan))
        self.autopilot('start', 'example', '--goal', 'Fix it', '--config', config, '--approve', seen['approval'],
                       success=False)

    def test_stop_everything_survives_restart(self):
        first, second = self.start(self.plan('one')), self.start(self.plan('two'))
        self.assertEqual(self.projects('stop', 'all')['grants_revoked'], ['one-fix', 'two-fix'])
        for tid in (first, second):
            self.assertEqual(self.autopilot('run', tid, success=False)['state'], 'NEEDS_INPUT')
            self.assertIn('grant', self.refused(tid))
        root = self.base/'three'
        root.mkdir()
        (root/'a.py').write_text('a = 1\n')
        revision = self.projects('add', 'three', root, 'a.py')['revision']
        self.projects('grant', 'three', revision, 'worker', 'new', '60', 'edit-copy', 'a.py', status=2)
        self.projects('allow', 'all')
        self.projects('grant', 'three', revision, 'worker', 'new', '60', 'edit-copy', 'a.py')
        self.projects('stop', 'executor', 'worker')
        self.projects('grant', 'three', revision, 'worker', 'newer', '60', 'edit-copy', 'a.py', status=2)
        self.projects('grant', 'three', revision, 'other', 'newest', '60', 'edit-copy', 'a.py')
        self.projects('allow', 'executor', 'worker')
        self.autopilot('recover', first, success=False)
        self.assertEqual([e['action'] for e in self.projects('activity', 'one-fix')], ['claim', 'stop', 'hold'])

    def test_export_and_revocation_cannot_interleave(self):
        from sandbox_next.project_grant import held
        tid = self.start(self.plan('app'))
        plan = json.loads((self.base/'state/autopilot/plans'/(tid + '.json')).read_text())
        done = threading.Event()
        revoke = threading.Thread(target=lambda: (self.projects('revoke', 'app-fix'), done.set()))
        with held(plan, tid):
            revoke.start()
            self.assertFalse(done.wait(1.5))
        revoke.join()
        self.assertTrue(done.is_set())
        with self.assertRaises(ValueError), held(plan, tid):
            self.fail('A revoked grant was accepted.')

    def without_docker(self):
        """A real refused connection where Docker is installed, and a missing client where it is not."""
        return patch.dict(job_container._ENV, DOCKER_HOST=f'unix://{self.base}/absent.sock')

    def test_grant_reason_does_not_depend_on_docker(self):
        for name in ('revoked', 'changed'):
            plan = self.plan(name)
            tid = self.start(plan)
            if name == 'revoked':
                self.projects('revoke', 'revoked-fix')
            else:
                (Path(plan['source'])/'settings/store.py').write_text('changed = 1\n')
            with self.subTest(case=name), self.without_docker():
                self.assertEqual(project_runner.run(self.base/'state', tid)['state'], 'NEEDS_INPUT')
                self.assertIn('grant is revoked', self.refused(tid))
                with self.assertRaisesRegex(release.ReleaseError, 'grant is revoked'):
                    project_runner.recover(self.base/'state', tid)
            self.assertIs(self.projects('activity', tid)[-1]['detail']['containers_cleared'], False)

    def test_unavailable_runtime_is_not_an_uncertain_attempt(self):
        tid = self.start(self.plan('app'))
        with self.without_docker():
            self.assertEqual(project_runner.run(self.base/'state', tid)['state'], 'NEEDS_INPUT')
            reason = self.refused(tid)
            self.assertIn('Docker is unavailable', reason)
            self.assertIn('No new attempt was started', reason)
            with self.assertRaisesRegex(release.ReleaseError, 'Docker is unavailable'):
                project_runner.recover(self.base/'state', tid)
        self.assertEqual(self.autopilot('inspect', tid)['reason'], reason)
        self.assertNotIn('PROJECT_INTENT', [e['kind'] for e in self.autopilot('history', tid)['events']])

    def test_native_session_reports_why_it_was_refused(self):
        tid = self.start(self.plan('app', executor='mcp'))
        with self.without_docker():
            with self.assertRaisesRegex(Public, 'Docker is unavailable'):
                Broker(self.base/'state', tid)
            self.assertEqual(self.autopilot('inspect', tid)['state'], 'CREATED')
            self.projects('revoke', 'app-fix')
            with self.assertRaisesRegex(Public, 'grant is revoked'):
                Broker(self.base/'state', tid)
        self.refused(tid)

    def test_doctor_without_an_image_is_unknown(self):
        report = self.projects('doctor', status=3)
        self.assertEqual((report['trusted_ready'], report['checks']['runtime']['status']), (False, 'unknown'))

    def test_plan_rejects_bad_graphs(self):
        base = self.plan('app')
        for key in ('executor', 'create', 'tests', 'checks', 'editable'):
            base.pop(key)
        step = dict(goal='Fix the theme setting.', editable=EDITABLE[:2], checks=UNITS, regression=True,
                    executor=['true'])
        for steps in ([], [dict(step, id='a', after=['b']), dict(step, id='b')], [dict(step, id='a')]*2,
                      [dict(step, id='a', after=['a'])], [dict(step, id='a', trusted={})],
                      [dict(step, id='a', create=['secret.py'])]):
            config = self.base/'steps.json'
            config.write_text(json.dumps(dict(base, steps=steps)))
            config.chmod(0o600)
            self.autopilot('preview', 'example', '--config', config, success=False)


@unittest.skipUnless(IMAGE, 'requires a local Python image')
class Loop(Case):
    def test_new_regression_test_must_fail_first(self):
        plans = [self.plan('repo', 'git'), self.plan('folder')]
        tids = [self.start(p) for p in plans]
        weak = self.start(self.plan('weak', attempts=1, executor=script(
            {'settings/store.py': STORE, NEW: 'import unittest\n\n\nclass T(unittest.TestCase):\n'
             '    def test_nothing(self):\n        pass\n'})))
        self.autopilot('run', '--all', success=False)
        for tid in tids:
            result, patch = self.result(tid)
            self.assertEqual((result['changed'], result['tests']['units']['run']), (sorted([*EDITABLE[:2], NEW]), 2))
            self.assertIn('new file mode 100644', patch)
            log = (self.base/'state/autopilot/exports'/tid/'tests.log').read_text().splitlines()
            self.assertEqual(log, ['candidate 1 units PASSED', 'reproduce 1 units FAILED', 'replay 1 units PASSED'])
        self.assertEqual(self.autopilot('inspect', weak)['state'], 'FAILED')
        self.refused(weak)

    def test_delete_and_move(self):
        moved = 'settings/__main__.py'
        fixed = PREFERENCES.replace('settings.store', 'settings.__main__')
        plan = self.plan('app', create=[NEW, moved], delete=['settings/store.py'], editable=['settings/preferences.py'],
                         executor=script({'settings/store.py': None, moved: STORE, 'settings/preferences.py': fixed,
                                          NEW: REGRESSION}))
        before = self.snapshot(plan['source'])
        tid = self.start(plan)
        self.assertEqual(self.autopilot('run', tid)['state'], 'COMPLETED')
        result, patch = self.result(tid)
        self.assertEqual(result['deleted'], ['settings/store.py'])
        self.assertIn('deleted file mode 100644', patch)
        self.assertEqual(self.snapshot(plan['source']), before)
        clean = self.base/'clean'
        for path in SELECTED:
            (clean/path).parent.mkdir(parents=True, exist_ok=True)
            (clean/path).write_text(FILES[path])
        self.git(clean, 'init', '-q')
        self.git(clean, 'apply', self.base/'state/autopilot/exports'/tid/'changes.patch')
        self.assertFalse((clean/'settings/store.py').exists())
        self.assertEqual((clean/moved).read_text(), STORE)
        unlisted = self.start(self.plan('unlisted', executor=script({'settings/__init__.py': None})))
        self.assertEqual(self.autopilot('run', unlisted, success=False)['state'], 'NEEDS_INPUT')
        self.refused(unlisted)

    def test_retry_continues_and_reads_failures(self):
        before = ('if r["attempt"] == 1:\n P("settings/store.py").write_text(%r); P(%r).write_text(%r); sys.exit()\n'
                  'assert "dark" in r["failures"]["units"] and "write_text" in P("settings/store.py").read_text()\n'
                  % (STORE, NEW, REGRESSION))
        tid = self.start(self.plan('app', executor=script({'settings/preferences.py': PREFERENCES}, before)))
        done = self.autopilot('run', tid)
        self.assertEqual((done['state'], done['attempts']), ('COMPLETED', 2))
        points = self.autopilot('checkpoints', tid)['checkpoints']
        self.assertEqual([p['label'] for p in points], ['start', 'attempt 1', 'attempt 2'])
        actions = [(e['action'], e['outcome']) for e in self.projects('activity', tid)]
        for item in (('isolation', 'VERIFIED'), ('execute', 'STARTED'), ('check', 'FAILED'), ('checkpoint', 'SAVED'),
                     ('check', 'PASSED'), ('export', 'PASSED')):
            self.assertIn(item, actions)

    def test_repeated_failure_stops_early(self):
        plan = self.plan('app', attempts=3, executor=script({'settings/store.py': STORE + '# note\n', NEW: REGRESSION.replace(
            'subprocess.check_output(', 'sys.exit("same") or (')}))
        config_tid = self.start_extended(plan)
        done = self.autopilot('run', config_tid, success=False)
        self.assertEqual((done['state'], done['attempts']), ('FAILED', 2))
        self.assertIn('retry', [e['action'] for e in self.projects('activity', config_tid)])

    def start_extended(self, plan):
        config = self.base/'plan.json'
        config.write_text(json.dumps(plan))
        config.chmod(0o600)
        options = ['--config', config, '--profile', 'Extended']
        digest = self.autopilot('preview', 'example', *options)['preview']['approval']
        return self.autopilot('start', 'example', '--goal', 'Keep the theme after a restart.', *options,
                              '--approve', digest)['task_id']

    def test_no_tests_is_not_a_pass(self):
        plan = self.plan('app', attempts=1, tests=[], create=[], regression=True, editable=EDITABLE, executor=script(
            {'settings/store.py': STORE, 'settings/preferences.py': PREFERENCES, 'tests/test_settings.py': '# empty\n'}),
            checks=UNITS + [dict(id='missing', profile='python-pytest')])
        tid = self.start(plan)
        self.assertEqual(self.autopilot('run', tid, success=False)['state'], 'FAILED')
        self.refused(tid)

    def test_synthetic_secret_never_leaves_the_container(self):
        printed = self.plan('printed', attempts=2, executor=script(
            {NEW: f'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n'
                  f'        self.fail("gh" + "p_" + {MARKER[4:]!r})\n'},
            'assert r["attempt"] == 1 or "withheld" in r["failures"]["units"]'))
        # The executor joins the marker at run time, as a leaking program would.
        written = self.plan('written', executor=script(
            {}, f'P("settings/store.py").write_text("x = 1  # gh" + "p_" + {MARKER[4:]!r} + "\\n")'))
        first, second = self.start(printed), self.start(written)
        self.autopilot('run', '--all', success=False)
        self.assertEqual(self.autopilot('inspect', first)['state'], 'FAILED')
        self.assertEqual(self.autopilot('inspect', second)['state'], 'NEEDS_INPUT')
        self.assertNotIn(MARKER.encode(), self.everything())
        for tid in (first, second):
            self.refused(tid)
            self.assertNotIn(MARKER, json.dumps(self.projects('activity', tid)))

    def test_doctor_checks_a_real_container(self):
        report = self.projects('doctor', IMAGE)
        self.assertEqual((report['trusted_ready'], report['execution_authorized']), (True, False))

    @unittest.skipUnless(PYTEST, 'requires a local pytest image')
    def test_pytest_profile(self):
        plan = self.plan('app', image=PYTEST, checks=[dict(id='units', profile='python-pytest')])
        tid = self.start(plan)
        self.assertEqual(self.autopilot('run', tid)['state'], 'COMPLETED')
        self.assertEqual(self.result(tid)[0]['tests'], dict(units=dict(run=2, skipped=0)))

    @unittest.skipUnless(NODE, 'requires a local Node image')
    def test_node_profile(self):
        root = self.base/'js'
        (root/'test').mkdir(parents=True)
        (root/'sum.js').write_text('module.exports = (a, b) => a - b\n')
        revision = self.projects('add', 'js', root, 'sum.js')['revision']
        self.projects('grant', 'js', revision, 'worker', 'js-fix', '600', 'edit-copy', 'sum.js', '--create', 'test/sum.test.js')
        test = ("const test = require('node:test'), assert = require('assert')\n"
                "test('adds', () => assert.equal(require('../sum.js')(2, 3), 5))\n")
        tid = self.start(dict(
            source=str(root), source_kind='folder', image=NODE, files=['sum.js'], editable=['sum.js'],
            create=['test/sum.test.js'], tests=['test/sum.test.js'], checks=[dict(id='node', profile='node-test')],
            executor=['node', '-e', "const f=require('fs');f.mkdirSync('test',{recursive:true});"
                      f"f.writeFileSync('test/sum.test.js',{json.dumps(test)});"
                      "f.writeFileSync('sum.js','module.exports = (a, b) => a + b\\n')"],
            trusted=dict(state=str(self.base/'registry'), project='js', actor='worker', task='js-fix')))
        self.assertEqual(self.autopilot('run', tid)['state'], 'COMPLETED')
        self.assertEqual(self.result(tid)[0]['tests'], dict(node=dict(run=1, skipped=0)))


@unittest.skipUnless(IMAGE, 'requires a local Python image')
class Plans(Case):
    FIX = dict(id='fix', goal='Keep the theme after a restart.', editable=EDITABLE[:2], create=[NEW], tests=[NEW],
               checks=UNITS, executor=script({'settings/store.py': STORE, 'settings/preferences.py': PREFERENCES,
                                              NEW: REGRESSION}))
    # Runs on the result of the first step and adds its own test case.
    NEXT = dict(id='document', after=['fix'], goal='Describe the store class in a docstring.',
                editable=['settings/store.py'], create=[NEW], tests=[NEW], checks=UNITS, executor=script(
                    {'settings/store.py': STORE.replace('class Store:\n', 'class Store:\n    """Saved settings."""\n\n'),
                     NEW: REGRESSION + '\n    def test_documented(self):\n        from settings.store import Store\n'
                                       '        self.assertTrue(Store.__doc__)\n'},
                    f'assert P({NEW!r}).exists()'))
    SLEEP = ['python', '-c', 'import subprocess as s; s.run(["sleep","60"])']

    def ids(self, plan):
        return {s['id']: s['task_id'] for s in plan['steps']}

    def test_steps_build_on_verified_results(self):
        plan = self.work_plan([self.FIX, self.NEXT])
        ids = self.ids(plan)
        self.autopilot('run', ids['document'], success=False)
        self.assertEqual([t['state'] for t in self.autopilot('run', '--all')['tasks']], ['COMPLETED', 'COMPLETED'])
        done = self.autopilot('progress', plan['plan_id'])
        self.assertTrue(done['complete'])
        self.assertTrue(all(s['patch_sha256'] and s['attempts'] == 1 and s['checkpoints'] for s in done['steps']))
        result, patch = self.result(ids['document'])
        self.assertEqual(result['changed'], sorted([*EDITABLE[:2], NEW]))
        self.assertIn('Saved settings', patch)
        # A second wakeup finds nothing to do.
        self.assertEqual(self.autopilot('run', '--all')['tasks'], [])

    def crash(self, tid):
        runner = sp.Popen([ROOT/'dot-sandbox', 'autopilot', 'run', '--all', '--json'], env=self.env,
                          stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True)
        end = time.monotonic() + 60
        while 'PROJECT_INTENT' not in [e['kind'] for e in self.autopilot('history', tid)['events']] \
                or not self.containers(tid):
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        # A second runner at the same time is refused, not queued behind the first.
        self.autopilot('run', '--all', success=False)
        os.killpg(runner.pid, 9)
        runner.wait()

    def test_restart_keeps_verified_steps_and_recovers_the_rest(self):
        flaky = dict(self.NEXT, executor=['python', '-c', 'import json,sys,subprocess as s\nraw=sys.stdin.read()\n'
                                          'if json.loads(raw)["attempt"] == 1: s.run(["sleep","60"])\n'
                                          f's.run([sys.executable,"-c",{self.NEXT["executor"][2]!r}],input=raw,text=True,check=True)'])
        last = dict(self.NEXT, id='last', after=['document'])
        last['executor'] = script({'settings/__init__.py': '"""Settings."""\n'})
        last['editable'], last['tests'], last['regression'] = ['settings/__init__.py'], [], True
        last['checks'] = UNITS + [dict(id='doc', argv=['python', '-c', 'import settings; print(bool(settings.__doc__))'],
                                       stdout='True\n')]
        plan = self.work_plan([self.FIX, flaky, last])
        ids = self.ids(plan)
        other = self.start(self.plan('second'))
        self.crash(ids['document'])
        receipt = self.result(ids['fix'])[0]
        states = {t['task_id']: t['state'] for t in self.autopilot('run', '--all', success=False)['tasks']}
        self.assertEqual(states, {ids['document']: 'NEEDS_INPUT', ids['last']: 'CREATED', other: 'COMPLETED'})
        steps = {s['id']: s for s in self.autopilot('progress', plan['plan_id'])['steps']}
        self.assertEqual((steps['fix']['verified'], steps['last']['blocked_by']), (True, ['document']))
        self.assertEqual(self.autopilot('recover', ids['document'])['state'], 'VERIFYING')
        self.autopilot('run', '--all')
        self.assertTrue(self.autopilot('progress', plan['plan_id'])['complete'])
        self.assertEqual(self.result(ids['fix'])[0], receipt)
        kinds = [e['kind'] for e in self.autopilot('history', ids['fix'])['events']]
        self.assertEqual(kinds.count('PROJECT_INTENT'), 1)

    def test_crash_cleanup_with_a_revoked_grant_or_without_docker(self):
        lost, revoked = (self.start(self.plan(name, executor=self.SLEEP, attempts=2)) for name in ('lost', 'revoked'))
        self.crash(lost)
        with patch.dict(job_container._ENV, DOCKER_HOST=f'unix://{self.base}/absent.sock'):
            self.assertEqual(project_runner.run(self.base/'state', lost)['state'], 'NEEDS_INPUT')
            # An attempt was handed out, so this stays an uncertain result.
            self.assertIn('Do not resend', self.refused(lost))
            with self.assertRaisesRegex(release.ReleaseError, 'Docker is unavailable'):
                project_runner.recover(self.base/'state', lost)
        self.assertTrue(self.containers(lost))
        self.autopilot('recover', lost)
        self.assertFalse(self.containers(lost))
        self.autopilot('cancel', lost)
        self.crash(revoked)
        self.projects('revoke', 'revoked-fix')
        self.assertTrue(self.containers(revoked))
        self.autopilot('run', '--all', success=False)
        self.assertFalse(self.containers(revoked))
        self.refused(revoked)
        self.autopilot('recover', revoked, success=False)
        kinds = [e['kind'] for e in self.autopilot('history', revoked)['events']]
        self.assertEqual(kinds.count('PROJECT_INTENT'), 1)

    def test_runtime_lost_before_work_recovers(self):
        tid = self.start(self.plan('app'))
        with patch.dict(job_container._ENV, DOCKER_HOST=f'unix://{self.base}/absent.sock'):
            project_runner.run(self.base/'state', tid)
        self.autopilot('recover', tid)
        done = self.autopilot('run', tid)
        self.assertEqual((done['state'], done['attempts']), ('COMPLETED', 1))

    def test_failed_or_changed_step_blocks_the_next(self):
        bad = dict(self.FIX, attempts=1, executor=script({'settings/store.py': STORE, NEW: REGRESSION}))
        plan = self.work_plan([bad, self.NEXT])
        ids = self.ids(plan)
        self.autopilot('run', '--all', success=False)
        self.assertEqual(self.autopilot('progress', plan['plan_id'])['steps'][1]['blocked_by'], ['fix'])
        plan = self.work_plan([self.FIX, self.NEXT], 'second')
        ids = self.ids(plan)
        self.autopilot('run', ids['fix'])
        export = self.base/'state/autopilot/exports'/ids['fix']/'changes.patch'
        export.write_bytes(export.read_bytes() + b'\n')
        self.autopilot('run', ids['document'], success=False)
        step = self.autopilot('progress', plan['plan_id'])['steps'][1]
        self.assertEqual((step['state'], step['blocked_by']), ('CREATED', ['fix']))

    def test_pause_survives_restart_and_checkpoint_restores_only_the_copy(self):
        plan = self.plan('app', attempts=2, executor=self.SLEEP)
        tid = self.start(plan)
        self.crash(tid)
        self.autopilot('pause', tid)
        self.assertEqual(self.autopilot('run', '--all')['tasks'], [])
        notes = Path(plan['source'])/'notes.txt'
        notes.write_text('edited by the owner\n')
        first = self.autopilot('checkpoints', tid)['checkpoints'][0]['checkpoint']
        self.autopilot('checkpoints', tid, '--restore', str(first))
        self.assertEqual(notes.read_text(), 'edited by the owner\n')
        self.projects('revoke', 'app-fix')
        self.autopilot('checkpoints', tid, '--restore', str(first), success=False)
        self.autopilot('recover', tid, success=False)


@unittest.skipUnless(IMAGE, 'requires a local Python image')
class Native(Case):
    def mcp(self, name, kind='folder', **changes):
        return self.start(self.plan(name, kind, executor='mcp', **changes))

    def write(self, client, path, text, key, ok=True):
        files = client.call('list_files')['files']
        sha = client.call('read_file', path=path)['sha256'] if path in files else ''
        return client.call('write_file', ok, path=path, sha256=sha, content=text, operation_id=key)

    def test_round_trip_reconnect_and_export(self):
        for kind in ('git', 'folder'):
            with self.subTest(kind=kind):
                tid = self.mcp('app-' + kind, kind)
                self.assertIn('Native MCP', self.autopilot('inspect', tid)['reason'])
                self.assertEqual(self.autopilot('run', '--all')['tasks'], [])
                self.autopilot('run', tid, success=False)
                client = Client(self, tid)
                self.assertIn('export_task', [t['name'] for t in client.rpc('tools/list')['tools']])
                self.assertEqual(client.call('read_task')['editable'], EDITABLE[:2])
                self.assertEqual(client.call('search_files', query='ui.theme')['matches'],
                                 [dict(path='settings/preferences.py', line=9)])
                self.write(client, NEW, REGRESSION, 'a1')
                checked = client.call('run_checks')
                self.assertEqual((checked['passed'], checked['failed']), (False, ['units']))
                self.assertIn('dark', checked['output']['units'])
                self.assertFalse(client.call('export_task')['exported'])
                store = client.call('read_file', path='settings/store.py')
                change = dict(path='settings/store.py', sha256=store['sha256'], before='self.data[key] = value\n',
                              after='self.data[key] = value\n        self.path.write_text(json.dumps(self.data))\n',
                              operation_id='a2')
                client.call('edit_file', **change)
                saved = client.call('checkpoint', label='store fixed')
                client.kill()
                client = Client(self, tid)
                # The lost reply is asked for again. The change is not applied twice.
                self.assertTrue(client.call('edit_file', **change)['repeated'])
                client.call('edit_file', False, **dict(change, after='other'))
                self.write(client, 'settings/preferences.py', 'broken(\n', 'a3')
                client.call('restore_checkpoint', checkpoint=str(saved['checkpoint']), operation_id='a4')
                self.write(client, 'settings/preferences.py', PREFERENCES, 'a5')
                self.assertTrue(client.call('run_checks')['passed'])
                self.assertIn('ui.theme', client.call('git_diff')['diff'])
                receipt = client.call('export_task')
                self.assertTrue(receipt['exported'])
                self.assertEqual(self.result(tid)[0]['patch_sha256'], receipt['patch_sha256'])
                self.write_refused(client)
                client.kill()
                again = Client(self, tid)
                self.assertEqual(again.call('export_task')['patch_sha256'], receipt['patch_sha256'])
                kinds = [e['kind'] for e in self.autopilot('history', tid)['events']]
                self.assertEqual((kinds.count('PROJECT_INTENT'), kinds.count('PROJECT_EXPORTED')), (1, 1))
                self.assertEqual(self.autopilot('report', tid)['report']['status'], 'PASSED')

    def write_refused(self, client):
        client.call('write_file', False, path='settings/store.py', sha256='', content='x', operation_id='late')

    def test_scope_sessions_and_reference(self):
        library = self.base/'library'
        library.mkdir()
        (library/'api.py').write_text('LIMIT = 5\n')
        revision = self.projects('add', 'library', library, 'api.py')['revision']
        plan = self.plan('app', executor='mcp')
        self.projects('reference', 'library', revision, 'worker', 'app-fix', '300', 'read', 'api.py')
        tid, other = self.start(plan), self.mcp('other')
        client, second = Client(self, tid), Client(self, other)
        with self.assertRaises((EOFError, BrokenPipeError)):
            Client(self, tid)
        self.assertEqual(client.call('read_task')['reference'], dict(project='library', files=['api.py']))
        self.assertEqual(client.call('read_reference', path='api.py')['content'], 'LIMIT = 5\n')
        second.call('read_reference', False, path='api.py')
        for path in ('notes.txt', '../other/notes.txt', 'api.py', '/etc/passwd'):
            client.call('read_file', False, path=path)
            client.call('write_file', False, path=path, sha256='', content='x = 1\n', operation_id='n' + str(len(path)))
        self.write(client, 'tests/test_settings.py', '# weakened\n', 'p1', ok=False)
        self.write(client, 'settings/store.py', f'x = "{MARKER}"\n', 'p2', ok=False)
        client.call('delete_file', False, path='settings/__init__.py', operation_id='p3',
                    sha256=client.call('read_file', path='settings/__init__.py')['sha256'])
        self.write(client, 'settings/store.py', STORE, 'p4')
        self.assertEqual(second.call('read_file', path='settings/store.py')['content'], FILES['settings/store.py'])
        self.assertNotIn(MARKER.encode(), self.everything())
        self.assertIn(('change', 'DENIED'), [(e['action'], e['outcome']) for e in self.projects('activity', tid)])
        # Revoking one task does not stop the other.
        self.projects('stop', 'task', 'app-fix')
        self.assertIn('revoked', client.call('read_file', False, path='settings/store.py')['error'])
        client.call('export_task', False)
        second.call('read_task')

    def test_cancel_a_check_then_the_task(self):
        tid = self.mcp('app', checks=[dict(id='slow', argv=['python', '-c', 'import time; time.sleep(60)'], stdout='x\n')])
        client = Client(self, tid)
        self.write(client, 'settings/store.py', STORE, 'c1')
        client.send(id=900, method='tools/call', params=dict(name='run_checks', arguments={}))
        end = time.monotonic() + 30
        while not self.containers(tid):
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        client.send(method='notifications/cancelled', params=dict(requestId=900))
        while self.containers(tid):
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        time.sleep(1)
        self.assertEqual(client.call('task_status')['state'], 'RUNNING')
        client.call('cancel_task')
        self.assertIn('ended', client.call('run_checks', False)['error'])
        self.assertEqual(self.autopilot('inspect', tid)['state'], 'CANCELLED')

    def test_pause_then_recover(self):
        tid = self.mcp('app')
        client = Client(self, tid)
        self.write(client, 'settings/store.py', STORE, 'c1')
        self.autopilot('pause', tid)
        client.call('read_file', False, path='settings/store.py')
        self.autopilot('recover', tid, success=False)
        client.close()
        self.autopilot('recover', tid)
        client = Client(self, tid)
        self.assertEqual(client.call('read_file', path='settings/store.py')['content'], STORE)


def load_tests(loader, _tests, _pattern):
    """Skip the cases inherited from the shared helper class."""
    suite = unittest.TestSuite()
    inherited = set(loader.getTestCaseNames(Base))
    for case in (Offline, Rules, Loop, Plans, Native):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name not in inherited)
    return suite


if __name__ == '__main__':
    unittest.main()
