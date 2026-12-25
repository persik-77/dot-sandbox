"""Multi-file Trusted tasks through the public CLI. Set DOT_TEST_EXEC_IMAGE for the container cases."""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.getenv('DOT_TEST_EXEC_IMAGE')
GOAL = 'Keep the theme preference in settings after the application restarts.'
# The setting is written under one key and read under another, and save() never flushes the store.
FILES = {
    'settings/__init__.py': '',
    'settings/store.py': '''import json
from pathlib import Path


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self, key, value):
        self.data[key] = value
''',
    'settings/preferences.py': '''from settings.store import Store


def set_theme(path, value):
    Store(path).save('theme', value)


def get_theme(path):
    return Store(path).data.get('ui.theme', 'light')
''',
    'tests/test_settings.py': '''import tempfile
import unittest
from settings import preferences


class Settings(unittest.TestCase):
    def test_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(preferences.get_theme(tmp + '/s.json'), 'light')
''',
    'notes.txt': 'owner notes\n',
}
EDIT = '''
import os
from pathlib import Path as P
assert os.getuid() != 0 and os.listdir('/sys/class/net') == ['lo']
assert not P('/var/run/docker.sock').exists() and not P('notes.txt').exists()
assert int(P('/sys/fs/cgroup/memory.max').read_text()) <= 536870912
assert int(P('/sys/fs/cgroup/pids.max').read_text()) <= 128
def sub(path, old, new):
    text = P(path).read_text()
    assert text.count(old) == 1
    P(path).write_text(text.replace(old, new))
sub('settings/store.py', 'self.data[key] = value\\n', 'self.data[key] = value\\n        self.path.write_text(json.dumps(self.data))\\n')
sub('settings/preferences.py', "'ui.theme'", "'theme'")
P('tests/test_settings.py').open('a').write("""
    def test_survives_restart(self):
        import subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/s.json'
            preferences.set_theme(path, 'dark')
            out = subprocess.check_output([sys.executable, '-c',
                'import sys; from settings import preferences as p; print(p.get_theme(sys.argv[1]))', path])
            self.assertEqual(out, b'dark\\\\n')
""")
'''
# Owner checks. The restart probe stays outside the project, so the executor cannot change it.
RESTART = ('import subprocess as s,sys; r=lambda c: s.check_output([sys.executable,"-c",'
           '"from settings import preferences as p; "+c]).decode(); '
           'r("p.set_theme(\'/tmp/s.json\',\'dark\')"); print("theme", r("print(p.get_theme(\'/tmp/s.json\'))").strip())')
UNITS = ('import sys,unittest; sys.path.insert(0,"."); '
         'r=unittest.TextTestRunner(stream=open("/dev/null","w")).run(unittest.defaultTestLoader.discover("tests")); '
         'print("tests", r.testsRun if r.wasSuccessful() and not r.skipped else "failed")')
SELECTED = [p for p in FILES if p != 'notes.txt']
EDITABLE = ['settings/store.py', 'settings/preferences.py', 'tests/test_settings.py']


class Trusted(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.base/'registry').mkdir(mode=0o700)
        self.env = dict(PATH=os.environ['PATH'], HOME=str(self.base), TMPDIR=str(self.base),
                        DOT_SANDBOX_AUTOPILOT_ROOT=str(self.base/'state'))
        self.projects('init')

    def projects(self, *args, status=0):
        done = sp.run([ROOT/'dot-sandbox', 'projects', self.base/'registry', *args], env=self.env,
                      capture_output=True, timeout=30)
        self.assertEqual(done.returncode, status, done.stderr[:200])
        return json.loads(done.stdout) if done.stdout else None

    def autopilot(self, *args, success=True):
        done = sp.run([ROOT/'dot-sandbox', 'autopilot', *args, '--json'], env=self.env, cwd=self.base,
                      capture_output=True, timeout=120)
        self.assertEqual(done.returncode == 0, success, (args[0], done.stdout[:300], done.stderr[:200]))
        return json.loads(done.stdout)

    def git(self, root, *args):
        return sp.check_output(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', *args],
                               cwd=root, env=self.env)

    def project(self, name, kind='folder', ttl='600', mode='edit-copy', paths=None, extra=()):
        root = self.base/name
        for path, text in FILES.items():
            (root/path).parent.mkdir(parents=True, exist_ok=True)
            (root/path).write_text(text)
        if kind == 'git':
            self.git(root, 'init', '-q')
            self.git(root, 'add', '.')
            self.git(root, 'commit', '-qm', 'base')
        revision = self.projects('add-git' if kind == 'git' else 'add', name, root, *SELECTED)['revision']
        self.projects('grant', name, revision, 'worker', name + '-fix', ttl, mode, *(paths or SELECTED), *extra)
        return dict(source=str(root), source_kind=kind, image=IMAGE or 'sha256:' + '0'*64, files=SELECTED,
                    editable=EDITABLE, executor=['python', '-c', EDIT], regression=True, attempts=1,
                    checks=[dict(id='restart', argv=['python', '-c', RESTART], stdout='theme dark\n'),
                            dict(id='units', argv=['python', '-c', UNITS], stdout='tests 2\n')],
                    trusted=dict(state=str(self.base/'registry'), project=name, actor='worker', task=name + '-fix'))

    def start(self, plan, success=True):
        config = self.base/'plan.json'
        config.write_text(json.dumps(plan))
        config.chmod(0o600)
        seen = self.autopilot('preview', 'example', '--config', config, success=success)
        digest = seen['preview']['approval'] if success else '0'*64
        return self.autopilot('start', 'example', '--goal', GOAL, '--config', config, '--approve', digest,
                              success=success).get('task_id')

    def snapshot(self, root):
        return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                for p in Path(root).rglob('*') if p.is_file() and '.git' not in p.parts}

    def refused(self, tid):
        self.assertFalse((self.base/'state/autopilot/exports'/tid).exists())
        return self.autopilot('inspect', tid)['reason']

    def containers(self, tid):
        return sp.check_output(['docker', 'ps', '-aq', '--filter', 'label=dot.trusted.job=' + tid]).split()

    def test_scope_is_refused_before_queueing(self):
        plan = self.project('app', paths=['settings/store.py'])
        self.start(plan, False)
        read = self.project('readonly', mode='read')
        self.start(read, False)
        good = self.project('good')
        for change in (dict(create=['new.py']), dict(regression=False), dict(files=SELECTED + ['notes.txt']),
                       dict(source=read['source']), dict(trusted=dict(good['trusted'], actor='other')),
                       dict(trusted=dict(good['trusted'], project='readonly')),
                       dict(trusted=dict(good['trusted'], extra='x'))):
            with self.subTest(change=list(change)):
                self.start({**good, **change}, False)
        self.projects('revoke', 'good-fix')
        self.start(good, False)
        self.assertEqual(self.autopilot('status')['tasks'], [])

    def test_grant_serves_one_task(self):
        plan = self.project('app')
        self.start(plan)
        self.start(plan, False)
        self.assertEqual(len(self.autopilot('status')['tasks']), 1)
        fixed = b'"""Changed."""\n'
        done = sp.run([ROOT/'dot-sandbox', 'autopilot', 'trusted-copy', self.base/'registry', 'enqueue', 'app',
                       'worker', 'app-fix', 'settings/store.py', 'sha256:' + '0'*64, '0'*64],
                      env=self.env, input=fixed, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 2)

    def test_revoked_expired_or_stale_before_run(self):
        revoked = self.start(self.project('revoked'))
        self.projects('revoke', 'revoked-fix')
        expired = self.start(self.project('expired', ttl='3'))
        stale_plan = self.project('stale')
        stale = self.start(stale_plan)
        (Path(stale_plan['source'])/'settings/store.py').write_text('changed = 1\n')
        time.sleep(3)
        states = {t['task_id']: t['state'] for t in self.autopilot('run', '--all', success=False)['tasks']}
        self.assertEqual(states, dict.fromkeys((revoked, expired, stale), 'NEEDS_INPUT'))
        for tid in states:
            self.assertIn('grant', self.refused(tid))
            self.assertNotIn('PROJECT_INTENT', [e['kind'] for e in self.autopilot('history', tid)['events']])

    @unittest.skipUnless(IMAGE, 'requires a local Python image')
    def test_multi_file_fix_and_replay(self):
        plans = [self.project('repo', 'git'), self.project('folder')]
        before = [self.snapshot(p['source']) for p in plans]
        tids = [self.start(p) for p in plans]
        done = self.autopilot('run', '--all')['tasks']
        self.assertEqual([(t['task_id'], t['state']) for t in done], [(t, 'COMPLETED') for t in tids])
        for plan, tid, original in zip(plans, tids, before):
            export = self.base/'state/autopilot/exports'/tid
            self.assertEqual({p.name for p in export.iterdir()}, {'changes.patch', 'tests.log', 'result.json'})
            result = json.loads((export/'result.json').read_text())
            self.assertEqual((result['status'], result['changed'], result['checks']),
                             ('PASSED', sorted(EDITABLE), ['restart', 'units']))
            self.assertEqual((result['grant']['task'], result['limits']['network']),
                             (plan['trusted']['task'], 'none'))
            self.assertNotIn(str(self.base), json.dumps(result))
            log = (export/'tests.log').read_text().splitlines()
            self.assertEqual(log, ['baseline 0 restart FAILED', 'baseline 0 units FAILED',
                                   'candidate 1 restart PASSED', 'candidate 1 units PASSED',
                                   'replay 1 restart PASSED', 'replay 1 units PASSED'])
            self.assertEqual(self.autopilot('report', tid)['report']['status'], 'PASSED')
            self.assertEqual(self.snapshot(plan['source']), original)
            self.assertFalse(self.containers(tid))
            clean = self.base/('clean-' + plan['trusted']['project'])
            for path in SELECTED:
                (clean/path).parent.mkdir(parents=True, exist_ok=True)
                (clean/path).write_text(FILES[path])
            test = [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests']
            self.git(clean, 'init', '-q')
            self.git(clean, 'apply', '--include=tests/*', export/'changes.patch')
            failing = sp.run(test, cwd=clean, env=self.env, capture_output=True)
            self.assertIn(b'FAILED (failures=1)', failing.stderr)
            self.git(clean, 'apply', '--exclude=tests/*', export/'changes.patch')
            self.assertEqual(sp.run(test, cwd=clean, env=self.env, capture_output=True).returncode, 0)

    @unittest.skipUnless(IMAGE, 'requires a local Python image')
    def test_protected_file_is_refused(self):
        plan = self.project('app')
        plan.update(editable=EDITABLE[:2])
        tid = self.start(plan)
        self.assertEqual(self.autopilot('run', tid, success=False)['state'], 'NEEDS_INPUT')
        self.refused(tid)

    @unittest.skipUnless(IMAGE, 'requires a local Python image')
    def test_revoke_and_cancel_stop_running_work(self):
        for name in ('revoke', 'stop', 'cancel', 'edit'):
            with self.subTest(action=name):
                plan = self.project(name)
                plan.update(executor=['python', '-c', 'import subprocess as s; s.run(["sleep","60"])'])
                neighbor = self.project(name + '-next')
                tid, after = self.start(plan), self.start(neighbor)
                outcome = {}
                runner = threading.Thread(target=lambda: outcome.update(p=sp.run(
                    [ROOT/'dot-sandbox', 'autopilot', 'run', tid, '--json'], env=self.env, capture_output=True, timeout=90)))
                runner.start()
                end = time.monotonic() + 40
                while 'PROJECT_INTENT' not in [e['kind'] for e in self.autopilot('history', tid)['events']] \
                        or not self.containers(tid):
                    self.assertLess(time.monotonic(), end)
                    time.sleep(.1)
                stopped = time.monotonic()
                if name == 'revoke':
                    self.projects('revoke', 'revoke-fix')
                elif name == 'stop':
                    self.assertTrue(self.projects('stop', 'task', 'stop-fix')['containers_cleared'])
                elif name == 'cancel':
                    self.autopilot('cancel', tid)
                else:
                    (Path(plan['source'])/'settings/store.py').write_text('changed = 1\n')
                runner.join()
                self.assertLess(time.monotonic() - stopped, 15)
                self.assertNotEqual(outcome['p'].returncode, 0)
                self.assertFalse(self.containers(tid))
                state = self.autopilot('inspect', tid)['state']
                self.assertEqual(state, 'CANCELLED' if name == 'cancel' else 'NEEDS_INPUT')
                self.refused(tid)
                self.assertEqual(self.autopilot('run', after)['state'], 'COMPLETED')

    @unittest.skipUnless(IMAGE, 'requires a local Python image')
    def test_killed_runner_is_not_replayed(self):
        plan = self.project('app')
        plan.update(executor=['python', '-c', 'import subprocess as s; s.run(["sleep","60"])'])
        tid, after = self.start(plan), self.start(self.project('second'))
        runner = sp.Popen([ROOT/'dot-sandbox', 'autopilot', 'run', tid, '--json'], env=self.env,
                          stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True)
        end = time.monotonic() + 40
        while 'PROJECT_INTENT' not in [e['kind'] for e in self.autopilot('history', tid)['events']] \
                or not self.containers(tid):
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        os.killpg(runner.pid, 9)
        runner.wait()
        self.assertTrue(self.containers(tid))
        tasks = {t['task_id']: t['state'] for t in self.autopilot('run', '--all', success=False)['tasks']}
        self.assertEqual(tasks, {tid: 'NEEDS_INPUT', after: 'COMPLETED'})
        self.assertFalse(self.containers(tid))
        kinds = [e['kind'] for e in self.autopilot('history', tid)['events']]
        self.assertEqual(kinds.count('PROJECT_INTENT'), 1)
        self.refused(tid)

    @unittest.skipUnless(IMAGE, 'requires a local Python image')
    def test_limits_stop_the_task(self):
        for name, code in (('memory', 'x = bytearray(700 << 20)'),
                           ('disk', 'open("/tmp/x", "wb").write(bytes(140 << 20))'),
                           ('processes', 'import os,time\nfor _ in range(200):\n if not os.fork(): time.sleep(20); os._exit(0)'),
                           ('time', 'import time; time.sleep(60)')):
            with self.subTest(limit=name):
                plan = self.project(name)
                # Without the limit the edit after it would complete the task.
                plan.update(executor=['python', '-c', code + '\n' + EDIT])
                if name == 'time':
                    plan.update(timeout=8)
                tid = self.start(plan)
                self.assertEqual(self.autopilot('run', tid, success=False)['state'], 'NEEDS_INPUT')
                self.assertIn('PROJECT_INTENT', [e['kind'] for e in self.autopilot('history', tid)['events']])
                self.assertFalse(self.containers(tid))
                self.refused(tid)

    def test_missing_isolation_blocks_execution(self):
        from autopilot import job_container
        from unittest.mock import patch
        good = dict(MemoryLimit=True, SwapLimit=True, PidsLimit=True, CpuCfsQuota=True,
                    SecurityOptions=['name=seccomp,profile=builtin'])
        for change in ({}, dict(SwapLimit=False), dict(PidsLimit=None), dict(SecurityOptions=[])):
            with patch.object(job_container.sp, 'check_output', return_value=json.dumps({**good, **change}).encode()):
                if change:
                    self.assertRaises(ValueError, job_container.inspect_host)
                else:
                    job_container.inspect_host()


if __name__ == '__main__':
    unittest.main()
