"""Full-tree integration without Docker, uv, TCP, installed profiles or external agents."""
import io
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
import dot
import review
from host_setup import file_review
from host_setup import wizard as wizard
from autopilot import setup_wizard as pilot
from provider061 import clients071, setup071 as service


class Integration(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.home/'project'
        self.project.mkdir()
        self.file = self.project/'app.py'
        self.file.write_bytes(b'print(1)\n')
        self.state = self.home/'provider'
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), DOT_HOME=str(self.state),
            DOT_PORT='19331', TMPDIR=str(self.home), PATH=f'{Path(sys.executable).parent}:/usr/bin:/bin',
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='', clear=True))
        self.out = self.enterContext(patch('sys.stdout', io.StringIO()))
        self.err = self.enterContext(patch('sys.stderr', io.StringIO()))

    def cli(self, *args, expected=0):
        p = sp.run(args, cwd=self.home, input=b'', capture_output=True, timeout=15)
        self.assertEqual(p.returncode, expected, p.stderr)
        self.assertNotIn(b'Traceback',p.stderr)
        return p.stdout + p.stderr

    def test_shell_and_python_management_without_installed_dependencies(self):
        shell = ROOT/'dot-sandbox'
        models = self.cli(shell, 'provider', 'models')
        self.assertIn(service.DEFAULT.encode(), models)
        self.assertEqual(models, self.cli(sys.executable, '-IBS', ROOT/'provider061/manage.py', 'models'))
        self.assertEqual(models, self.cli(sys.executable, '-IB', ROOT/'dot.py', 'provider', 'models'))
        self.assertFalse(self.state.exists())
        for args in (['provider','--help'], ['connect','--help'], ['autopilot','setup','--help']):
            self.assertIn(b'--',self.cli(shell,*args))
        self.assertIn(b'--task',self.cli(shell,'connect','--help'))
        self.assertIn(b'--config',self.cli(shell,'autopilot','start','--help'))
        self.assertEqual(json.loads(self.cli(shell,'autopilot','status','--json'))['tasks'],[])
        for args in (['provider','up','--cline'], ['provider','up','--hermes','--hermes'],
                     ['provider','up','--private=synthetic-input'], ['connect','--key','synthetic-input'],
                     ['provider','key'], ['autopilot','setup']):
            self.assertNotIn(b'synthetic-input',self.cli(shell,*args,expected=1))
        self.assertFalse(self.state.exists())

    def test_legacy_manage_setup_and_unchanged_private_state(self):
        cmd = [sys.executable,'-IB',ROOT/'provider061/manage.py','setup']
        self.cli(*cmd)
        before = service.key(self.state)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        for name in ('hermes/config.yaml','opencode.json'):
            raw = (self.state/name).read_bytes()
            self.assertIn(b'127.0.0.1:19331/v1',raw)
            self.assertNotIn(before.encode(),raw)
        self.assertNotIn(before.encode(),self.cli(*cmd))
        self.assertEqual(before,service.key(self.state))
        self.assertNotIn(before.encode(),self.cli(ROOT/'dot-sandbox','provider','key',expected=1))
        self.assertNotIn(before.encode(),self.cli(ROOT/'dot-sandbox','provider','logs'))

    def test_dispatch_preserves_existing_legacy_arguments(self):
        for command in (['serve','--accessible'], ['serve','--desktop'], ['pair'], ['setup'],
                        ['hermes','chat'], ['opencode','run','--format=json'], ['autopilot','--help']):
            with patch.object(sys,'argv',['dot.py','provider',*command]), patch.object(dot.sp,'call',return_value=9) as call:
                self.assertEqual(dot.main(),9)
                call.assert_called_once_with(['sh',str(ROOT/'dot-sandbox'),'provider',*command])

    def test_existing_noninteractive_config_is_pinned_without_running(self):
        cfg = self.home/'project.json'
        plan = dict(source=str(self.project),source_kind='folder',image='sha256:'+'1'*64,
                    files=['app.py'],editable=['app.py'],executor=['offline-only'],
                    checks=[dict(id='result',argv=['python','app.py'],stdout='2\n')])
        core.atomic_json(cfg,plan)
        cmd = [ROOT/'dot-sandbox','autopilot']
        start = json.loads(self.cli(*cmd,'start','example','--goal','Change the printed value to two',
                                    '--config',cfg,'--json'))
        self.assertEqual(start['state'],'CREATED')
        queued, = json.loads(self.cli(*cmd,'status','--json'))['tasks']
        self.assertEqual(queued['task_id'],start['task_id'])
        self.assertEqual(self.file.read_bytes(),b'print(1)\n')
        self.assertNotIn(str(self.project),str(start))

    def test_prepared_descriptor_never_follows_a_member_link(self):
        import policy
        fd = os.open(self.home,os.O_DIRECTORY|os.O_NOFOLLOW)
        self.addCleanup(os.close,fd)
        body = self.file.read_bytes()
        self.assertEqual(policy.read_member(Path('project'),'app.py',anchor_fd=fd)[0],body)
        if os.getuid()==0:
            pinned = Path('/proc/self/fd')/str(fd)
            with patch.object(dot,'_pinned_task',pinned):
                dot.verify_inputs(pinned/'project',dot.blob_hashes([('app.py',body,False)]))
        (self.home/'alias').symlink_to(self.project)
        with self.assertRaises(OSError):
            policy.read_member(Path('alias'),'app.py',anchor_fd=fd)
        with self.assertRaises(ValueError):
            policy.read_member(Path('../project'),'app.py',anchor_fd=fd)

    def test_selected_git_blobs_exclude_a_synthetic_finding_not_reopened_paths(self):
        # A Git tree fixture, no commit/ref creation. Only revision resolution
        # is injected; ls-tree, cat-file, policy and the consent menu are real.
        secret = self.project/'extra.py'
        secret.write_text('value = "'+'gh'+'p_'+'a'*36+'"')
        dot.git(self.project,'init','--template=','-q')
        dot.git(self.project,'add','--','app.py','extra.py')
        tree = dot.git(self.project,'write-tree')
        self.file.write_bytes(b'changed later')
        git = dot.git
        def revision(repo,*args,**kwargs):
            return tree if args[0]=='rev-parse' else git(repo,*args,**kwargs)
        with patch.object(dot,'git',side_effect=revision),patch.object(sys.stdin,'isatty',return_value=True), \
             patch.object(sys.stdout,'isatty',return_value=True),patch('builtins.input',side_effect=['1','n','y']):
            _, selected = dot.source_files(self.project,'HEAD',['app.py','extra.py'],
                                           review_recipient='demo',required=['app.py'])
            self.assertEqual(selected,[(Path('app.py'),b'print(1)\n',False)])
            with self.assertRaises(ValueError):
                dot.source_files(self.project,'HEAD',['extra.py'])
        self.assertNotIn('a'*36,self.out.getvalue()+self.err.getvalue())

    def test_doctor_preserves_redacted_json_no_live_turn(self):
        result = json.loads(self.cli(ROOT/'dot-sandbox','provider','doctor',expected=1))
        self.assertFalse(result['ready'])
        self.assertFalse(result['server'])
        self.assertEqual(result['endpoint'],'http://127.0.0.1:19331/v1')
        self.assertFalse(self.state.exists())

    def test_real_client_dispatch_targeted_skip_and_manual_only_cline(self):
        self.state.mkdir(mode=0o700)
        for name, value in [('key','a'*64),('owner','dot061')]:
            (self.state/name).write_text(value)
            (self.state/name).chmod(0o600)
        for rel in ('.hermes/config.yaml','.config/opencode/opencode.json','.openclaw/openclaw.json',
                    '.continue/config.yaml','.vscode/extensions/continue.continue-1/package.json',
                    '.vscode/extensions/saoudrizwan.claude-dev-1/package.json'):
            p = self.home/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text('{}')
        with patch.object(clients071,'status',side_effect=AssertionError), patch('builtins.input',return_value='no'):
            for agent in ('hermes','opencode','openclaw','continue'):
                self.out.seek(0)
                self.out.truncate()
                self.assertEqual(service.clients(['connect','--'+agent]),0)
                self.assertIn('1. '+agent+':',self.out.getvalue())
                self.assertNotIn('2. ',self.out.getvalue())
            self.assertNotEqual(service.clients(['connect','--cline']),0)
            self.assertIn('SecretStorage',self.out.getvalue())
        self.assertFalse(list((self.state/'clients071').iterdir()))
        self.assertNotIn('a'*64,self.out.getvalue())

    def test_unverified_rotation_and_challenge_never_send_authorization(self):
        for method,path in [('POST','/v1/credentials/rotate'), ('HEAD','/v1/client-check'), ('GET','/v1/models')]:
            with patch.object(service.runtime,'owner',side_effect=[11]+[12]*10), patch('time.sleep'), \
                 patch('http.client.HTTPConnection') as conn:
                self.assertEqual(clients071.status(19331,'a'*64,method,path),0)
                conn.return_value.request.assert_not_called()
                conn.return_value.close.assert_called_once()

    def test_terminal_only_mcp_and_autopilot_routing(self):
        with patch.object(wizard,'connect',return_value=7) as entry, patch.object(sys,'argv',
                ['dot.py','connect','--task',str(self.project),'--session','demo','--reconfigure']):
            self.assertEqual(dot.main(),7)
            args = entry.call_args.args[0]
            self.assertEqual((args.task,args.session,args.reconfigure),(self.project,'demo',True))
        with patch.object(pilot,'setup',return_value=9) as entry, patch.object(sys,'argv',['dot.py','autopilot','setup']):
            self.assertEqual(dot.main(),9)
            entry.assert_called_once_with()

    def test_review_exclusions_to_real_meter_and_mcp_stdio(self):
        bad = self.project/'bad.py'
        marker = 'gh'+'p_'+'a'*36
        bad.write_text('value = "'+marker+'"')
        with patch('builtins.input',side_effect=['1','n','y']):
            approved = wizard.freeze(self.project,['bad.py','app.py','.env'])
        self.assertEqual(approved,(('app.py',b'print(1)\n',False),))
        self.file.write_text('print(2)')
        challenge = dict(path='probe_test.py',answer='synthetic-reply')
        profile = wizard.publish(self.home,approved,challenge)
        snap = review.selected_snapshot(review.load_profile(profile))
        runner = self.home/'runner'
        runner.mkdir(mode=0o700)
        wizard.stage_runner(runner)
        for name in ('review.py','policy.py','intelligence.py'):
            self.assertEqual((runner/name).stat().st_mode & 0o777,0o444)
        core.atomic_json(self.home/'probe.json',challenge)
        requests = [dict(id=1,method='initialize',params=dict(protocolVersion='2025-03-26',capabilities={},
                    clientInfo=dict(name='test',version='1'))),dict(method='notifications/initialized')]
        for num,path in enumerate(('bad.py','app.py',challenge['path']),2):
            requests.append(dict(id=num,method='tools/call',params=dict(name='read_file',arguments=dict(path=path))))
        data = b''.join(json.dumps(dict(r,jsonrpc='2.0')).encode()+b'\n' for r in requests)
        proc = sp.run([sys.executable,'-IB',runner/'wire_meter.py',self.home/'metrics.json',
                       sys.executable,'-IB',runner/'review.py','--mcp',snap],input=data,
                      cwd=self.home,capture_output=True,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr)
        replies = {r['id']:r for r in map(json.loads,proc.stdout.splitlines())}
        self.assertTrue(replies[2]['result']['isError'])
        self.assertIn('print(1)',str(replies[3]))
        self.assertIn(challenge['answer'],str(replies[4]))
        self.assertEqual(json.loads((self.home/'access.json').read_bytes()),{'path':challenge['path']})
        self.assertNotIn(marker,self.out.getvalue()+str(proc.stdout)+str(proc.stderr))
        self.assertIn(marker,bad.read_text())

    def test_edited_snapshot_rejected_even_when_manifest_rehashed(self):
        challenge = dict(path='probe_test.py',answer='sample')
        profile = wizard.publish(self.home,(('app.py',b'x = 1',False),),challenge)
        with patch.object(wizard,'load_connector') as connector, self.assertRaises(wizard.Problem):
            wizard.relay(profile,challenge,'sha256:'+'1'*64,None,False,tree=(('app.py',b'x = 2',False),))
        connector.return_value.connect_review.assert_not_called()
        snap = review.selected_snapshot(review.load_profile(profile))
        file,manifest = snap/'files/app.py',snap/'manifest.json'
        for p in (file,manifest):
            p.chmod(0o600)
        file.write_bytes(b'x = 2')
        data = json.loads(manifest.read_bytes())
        data['files'][0]['sha256'] = review.digest(file.read_bytes())
        manifest.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            review.arm(snap)

    def test_project_handler_revocation_and_original_bytes(self):
        calls = []
        def serve(recipient,task,session,bearer,request,revoke):
            self.file.write_text('print(2)')
            args = task,session,'tools/call',dict(name='read_file',arguments=dict(path='app.py'))
            with self.assertRaises(file_review.Refused):
                request(None,*args)
            auth = 'Bearer '+bearer
            calls.append(request(auth,*args)['content'][0]['text'])
            revoke()
            with self.assertRaises(file_review.Refused):
                request(auth,*args)
        with patch.object(sys.stdin,'isatty',return_value=True),patch.object(sys.stdout,'isatty',return_value=True), \
             patch('builtins.input',side_effect=['1','y']):
            result = dot.project071(self.project,['app.py'],task='t',session='s',recipient='demo',serve=serve)
        self.assertEqual(result,b'')
        self.assertEqual(calls,['print(1)\n'])
