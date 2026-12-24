"""Offline CLI regression. Set DOT_TEST_IMAGE to a local TypeScript profile ID."""
import hashlib
import json
import os
from pathlib import Path
import subprocess as sp
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.getenv('DOT_TEST_IMAGE')
GOAL = 'Change the greeting in app.py and verify the resulting output.'


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / 'source'
        self.repo.mkdir()
        self.state = self.base / 'state'
        self.env = dict(PATH=os.environ['PATH'], HOME=str(self.base), TMPDIR=str(self.base),
                        DOT_SANDBOX_AUTOPILOT_ROOT=str(self.state))
        for path, data in {'app.py': 'print("old")\n', 'app.ts': 'console.log("old")\n',
                           'app.js': 'console.log("old")\n', 'label.txt': 'old\n'}.items():
            (self.repo / path).write_text(data)
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=Offline', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
        self.cfg = self.base / 'config.json'
        self.plan: dict = dict(source=str(self.repo), image=IMAGE or 'sha256:' + '0'*64,
                         files=['app.py', 'app.js', 'app.ts', 'label.txt'], editable=['app.py'],
                         prepare=[['python', '-c', 'open("/tmp/ready","x").close()']], build=[],
                         executor=['python', '-c', 'from pathlib import Path; p=Path("app.py"); p.write_text(p.read_text().replace("old","new"))'],
                         checks=[dict(id='output', argv=['python', 'app.py'], stdout='new\n')])

    def plain(self):
        self.repo = self.base/'plain'
        self.repo.mkdir()
        (self.repo/'app.js').write_text('console.log("old")\n')
        self.plan.update(source=str(self.repo), source_kind='folder', files=['app.js'],
                         editable=['app.js'], prepare=[], executor=['sed','-i','s/old/new/', 'app.js'],
                         checks=[dict(id='output', argv=['node','app.js'], stdout='new\n')])

    @unittest.skipUnless(IMAGE, 'requires Node image')
    def test_folder_js(self):
        self.plain()
        before = (self.repo/'app.js').read_bytes()
        tid = self.start()['task_id']
        self.cli('run', '--all')
        self.assertEqual(self.cli('report',tid)['report']['status'], 'PASSED')
        export = self.state/'autopilot'/'exports'/tid
        self.git('apply','--check',str(export/'changes.patch'))
        self.assertIn('replay', (export/'tests.log').read_text())
        self.assertEqual(list(self.repo.iterdir()), [self.repo/'app.js'])
        self.assertEqual(before,(self.repo/'app.js').read_bytes())

    @unittest.skipUnless(IMAGE, 'requires Node image')
    def test_folder_js_failed_verification_preserves_source(self):
        self.plain()
        (self.repo/'unselected.txt').write_text('not in scope')
        original = {p.name:p.read_bytes() for p in self.repo.iterdir()}
        self.plan.update(attempts=1, executor=['node','-e',
            'const fs=require("fs");if(fs.existsSync("unselected.txt")) process.exit(2);'
            'fs.writeFileSync("app.js", "console.log(42)\\n")'])
        tid = self.start()['task_id']
        self.assertEqual(self.cli('run', tid, success=False)['state'], 'FAILED')
        self.assertEqual(self.cli('report', tid)['report']['status'], 'FAILED')
        self.assertFalse((self.state/'autopilot'/'exports'/tid).exists())
        self.assertEqual(original, {p.name:p.read_bytes() for p in self.repo.iterdir()})

    def test_folder_drift(self):
        self.plain()
        tid = self.start()['task_id']
        f = self.repo/'app.js'
        f.write_text('changed')
        self.assertEqual(self.cli('run', tid, success=False)['state'], 'NEEDS_INPUT')
        self.assertEqual(f.read_text(), 'changed')
        self.assertEqual(list(self.repo.iterdir()), [f])

    def test_git_and_folder_refuse_same_private_assignment(self):
        # The same explicitly selected text must not become shareable after git init.
        for folder in (False, True):
            if folder:
                self.plain()
            (self.repo/'app.js').write_text('ACCESS_TOKEN=' + 'x'*20 + '\n')
            if not folder:
                self.git('add', 'app.js')
                self.git('-c','user.name=Offline','-c','user.email=test@example.invalid','commit','-qm','fixture')
            with self.subTest(folder=folder):
                self.start(False)
        self.assertEqual(self.cli('status')['tasks'], [])

    def test_folder_path_aliases_and_links(self):
        self.plain()
        before = (self.repo/'app.js').read_bytes()
        (self.repo/'linked').symlink_to(self.base/'source', target_is_directory=True)
        os.link(self.base/'source'/'app.js', self.repo/'hard.js')
        for name in ('../source/app.js', 'linked/app.js', 'hard.js', './app.js', '.env'):
            with self.subTest(path=name):
                self.plan.update(files=[name], editable=[name])
                self.start(False)
        self.assertEqual(before, (self.repo/'app.js').read_bytes())
        self.assertFalse((self.repo/'.git').exists())
        self.assertEqual(self.cli('status')['tasks'], [])

    def test_folder_rejects(self):
        self.plain()
        f = self.repo/'app.js'
        f.write_text('PASSWORD='+'a'*20)
        self.start(False)
        f.unlink()
        f.symlink_to(self.base/'source'/'app.js')
        self.start(False)
        self.assertTrue(f.is_symlink())
        self.assertFalse((self.repo/'.git').exists())

    def git(self, *args):
        return sp.check_output(['git', *args], cwd=self.repo, env=self.env)

    def cli(self, *args, success=True):
        p = sp.run([ROOT/'dot-sandbox', 'autopilot', *args, '--json'], cwd=self.base,
                   env=self.env, stdout=sp.PIPE, stderr=sp.PIPE, timeout=100)
        self.assertEqual(p.returncode == 0, success, (args[0], p.stdout[:300], p.stderr[:100]))
        return json.loads(p.stdout)

    def start(self, success=True):
        self.cfg.write_text(json.dumps(self.plan))
        self.cfg.chmod(0o600)
        return self.cli('start', 'example', '--goal', GOAL, '--config', self.cfg, success=success)

    def test_requires_explicit_environment(self):
        del self.plan['image']
        self.assertIn('image', self.start(False)['error'])
        self.assertEqual(self.cli('status')['tasks'], [])

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_explicit_direct_and_local_verification(self):
        from autopilot import project_runner
        self.plan.update(executor='direct', display_hash='b'*64)
        tid = self.start()['task_id']
        self.assertFalse(self.cli('run', '--all')['tasks'])
        self.cli('run', tid, success=False)
        self.assertEqual(self.cli('inspect', tid)['state'], 'CREATED')
        paired = self.base/'pair'
        paired.mkdir(mode=0o700)
        for key, value in [('owner', 'dot061'), ('display', self.plan['display_hash'])]:
            (paired/key).write_text(value)
            (paired/key).chmod(0o600)
        prompts = []
        class Offline:
            async def turn(self, prompt, tag, cancel):
                prompts.append(prompt)
                answer = json.dumps({'attempt_id': tag, 'files': {'app.py': 'print("new")\n'}})
                # Outside a code block the chat renderer removes quote escapes.
                if 'fenced code block' not in prompt:
                    answer = answer.replace(r'\"', '"')
                yield answer
        with patch.dict(os.environ, DOT_HOME=str(paired)), patch.object(project_runner, '_driver', return_value=Offline()), \
             patch('sys.stdin.isatty',return_value=True), patch('sys.stdout.isatty',return_value=True), \
             patch('builtins.input',side_effect=['1','y']):
            result = project_runner.run(self.state, tid, share=True)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(len(prompts), 1)
        self.assertNotIn(str(self.repo), prompts[0])
        self.assertNotIn(self.plan['display_hash'], prompts[0])
        self.assertNotIn('"checks":', prompts[0])
        self.assertEqual(self.git('status','--porcelain'), b'')

    def test_missing_image_is_actionable(self):
        self.plan.update(image='sha256:'+'1'*64)
        tid=self.start()['task_id']
        self.assertEqual(self.cli('run',tid,success=False)['state'], 'NEEDS_INPUT')
        self.assertIn('image',self.cli('inspect',tid)['reason'])
        self.assertNotIn('PROJECT_INTENT', [e['kind'] for e in self.cli('history', tid)['events']])

    def test_drift_before_run(self):
        t = self.start()['task_id']
        (self.repo/'app.py').write_text('drift')
        self.assertEqual(self.cli('run', t, success=False)['state'], 'NEEDS_INPUT')
        self.assertEqual(self.cli('inspect', t)['state'], 'NEEDS_INPUT')

    def test_project_budget_visible_and_pinned(self):
        self.plan.update(timeout=25, attempts=1)
        task = self.start()
        tid = task['task_id']
        for info in (task, self.cli('inspect', tid)):
            self.assertEqual(info['limits']['time_s'], 25)
            self.assertEqual(info['limits']['attempts_per_stage'], 1)
        path = self.state/'autopilot'/'plans'/(tid+'.json')
        path.write_bytes(b'{}')
        self.assertEqual(self.cli('run', tid, success=False)['state'], 'NEEDS_INPUT')

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_reject_stale_report(self):
        tid=self.start()['task_id']
        self.cli('run', tid)
        (self.repo/'app.py').write_text('drift')
        self.assertEqual(self.cli('report',tid)['report']['status'], 'UNAVAILABLE')

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_failed_checks_are_not_unavailable(self):
        self.plan.update(attempts=1)
        self.plan['checks'][0]['stdout']='mismatch\n'
        tid=self.start()['task_id']
        self.assertEqual(self.cli('run',tid,success=False)['state'],'FAILED')
        self.assertEqual(self.cli('report',tid)['report']['status'], 'FAILED')

    def test_unsafe_inputs(self):
        for k, v in [('files', ['../outside']), ('timeout', 301), ('editable', ['app.py', 'missing']),
                     ('checks', []), ('config', 'unknown')]:
            saved = self.plan.copy()
            self.plan[k] = v
            self.start(False)
            self.plan = saved
        (self.repo/'app.py').unlink()
        (self.repo/'app.py').symlink_to('app.js')
        self.start(False)
        self.assertEqual(self.cli('status')['tasks'], [])

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_four_stacks_queue_replay(self):
        tasks = []
        for paths, build, cmd in [(['app.py'], [], ['python', 'app.py']),
                (['app.ts'], [['tsc', '--outDir', '/tmp', 'app.ts']], ['node', '/tmp/app.js']),
                (['app.js', 'app.py'], [], ['python', '-c', 'import subprocess as s; assert s.check_output(["node","app.js"])==s.check_output(["python","app.py"]);import app']),
                (['label.txt'], [], ['awk', '{print $1}', 'label.txt'])]:
            self.plan.update(editable=paths, build=build,
                             executor=['python', '-c', 'from pathlib import Path\nfor p in map(Path,'+repr(paths)+'):\n p.write_text(p.read_text().replace("old","new"))'],
                             checks=[dict(id='output', argv=cmd, stdout='new\n')])
            tasks.append(self.start()['task_id'])
        out = self.cli('run', '--all')
        self.assertEqual([x['task_id'] for x in out['tasks']], tasks)
        for tid in tasks:
            record = self.cli('report', tid)
            self.assertEqual(record['state'], 'COMPLETED')
            self.assertEqual(record['report']['status'], 'PASSED')
            export = self.state/'autopilot'/'exports'/tid
            patch = export/'changes.patch'
            self.git('apply', '--check', str(patch))
            result = json.loads((export/'result.json').read_text())
            self.assertEqual(result['patch_sha256'], hashlib.sha256(patch.read_bytes()).hexdigest())
            self.assertIn('replay', (export/'tests.log').read_text())
            patch.write_text('broken')
            self.assertEqual(self.cli('report', tid)['report']['status'], 'UNAVAILABLE')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        self.assertFalse(self.cli('run', '--all')['tasks'])

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_retry_and_isolation(self):
        self.plan['executor'] = ['python', '-c', '''import json,sys,os
from pathlib import Path as P
req=json.load(sys.stdin)
assert os.getuid()!=0 and not P('/var/run/docker.sock').exists() and P('/tmp/ready').exists()
assert os.listdir('/sys/class/net')==['lo'] and not P('/workspace/.git').exists()
assert not P('/tmp/previous').exists() and not os.access('/workspace/app.py',os.W_OK)
assert int(P('/sys/fs/cgroup/memory.max').read_text())<=536870912 and int(P('/sys/fs/cgroup/pids.max').read_text())<=128
quota,period=map(int,P('/sys/fs/cgroup/cpu.max').read_text().split()); assert quota<=period
P('/tmp/previous').touch()
P('app.py').write_text('print("new")\\n' if req['failed']==['output'] else 'print("wrong")\\n')''']
        tid = self.start()['task_id']
        self.assertEqual(self.cli('run', tid)['attempts'], 2)
        kinds = [e['kind'] for e in self.cli('history', tid)['events']]
        self.assertEqual(kinds.count('PROJECT_INTENT'), 2)
        self.assertEqual(kinds.count('PROJECT_ACK'), 2)
        self.cli('run', tid, success=False)

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_interruption_never_reoffers(self):
        from autopilot import project_runner, job_container
        class Cut(BaseException):
            pass
        real = job_container.run
        for stage in ('sent', 'verify', 'export'):
            tid = self.start()['task_id']
            def execute(*args, **kw):
                data = real(*args, **kw)
                if (stage=='sent' and 'request' in kw) or (stage=='verify' and 'check' in kw):
                    raise Cut
                return data
            with patch.object(job_container, 'run', execute), patch.object(project_runner, '_export', side_effect=Cut):
                with self.assertRaises(Cut):
                    project_runner.run(self.state, tid)
            self.assertEqual(self.cli('run', tid, success=False)['state'], 'NEEDS_INPUT')
            self.assertEqual(self.cli('run', '--all')['tasks'], [])
            self.assertEqual(self.cli('report', tid)['report']['status'], 'UNAVAILABLE')
            self.assertEqual(sum(e['kind']=='PROJECT_INTENT' for e in self.cli('history', tid)['events']), 1)

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_regression_and_new_file(self):
        self.plan.update(regression=True, create=['note.txt'])
        self.plan['executor'][-1] += ';Path("note.txt").write_text("done")'
        tid = self.start()['task_id']
        self.assertEqual(self.cli('run', tid)['state'], 'COMPLETED')
        export = self.state/'autopilot'/'exports'/tid
        self.git('apply','--check', str(export/'changes.patch'))
        self.assertIn('baseline 0 output FAILED', (export/'tests.log').read_text())
        self.assertFalse((self.repo/'note.txt').exists())

    @unittest.skipUnless(IMAGE, 'local TypeScript image required')
    def test_bad_output_scope_and_timeout(self):
        for script in ('open("app.js","w").write("bad")',
                       'import os;os.unlink("app.py");os.symlink("/etc/passwd","app.py")',
                       'open("app.py","w").write("pass")', 'import time;time.sleep(20)'):
            self.plan.update(executor=['python','-c',script], timeout=4, attempts=1)
            tid = self.start()['task_id']
            self.cli('run', tid, success=False)
            self.assertNotEqual(self.cli('inspect', tid)['state'], 'COMPLETED')
            self.assertFalse((self.state/'autopilot'/'exports'/tid).exists())
        self.assertEqual(self.git('status', '--porcelain'), b'')
