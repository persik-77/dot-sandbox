"""Synthetic projects and the real offline queue, patch replay and read-only review implementation."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_setup import wizard as wizard
import core
import review
from host_setup import file_review
from autopilot import setup_wizard as pilot, project_runner, release
from connect_guide import ReadProof


class Projects(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root/'state'
        self.source = self.root/'project'
        self.source.mkdir()
        self.file = self.source/'a.py'
        self.file.write_bytes(b'print(1)\n')
        self.path = self.state/'projects071/demo.json'
        self.security = Mock(wraps=file_review.review_snapshot)
        self.out = io.StringIO()
        for p in (patch.dict(os.environ, HOME=temp.name, DOT_SANDBOX_AUTOPILOT_ROOT=str(self.state),
                             PATH='/usr/bin:/bin', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', clear=True),
                  patch.object(file_review, 'review_snapshot', self.security),
                  patch('builtins.input', side_effect=['1', 'y', 'y', 'y']),
                  patch('sys.stdout', self.out), patch('sys.stderr', self.out),
                  patch.object(pilot, 'host'), patch.object(pilot, 'docker'),
                  patch.object(pilot, 'image', return_value='sha256:'+'1'*64),
                  patch.object(pilot.job_container, 'inspect_image')):
            p.start()
            self.addCleanup(p.stop)

    def config(self, filename='a.py', kind='folder') -> dict:
        return dict(goal='Change the printed value to two', mode='custom',
                    plan=dict(source=str(self.source), source_kind=kind, files=[filename], editable=[filename],
                              create=[], executor=['offline-fix'], checks=[dict(id='result', argv=['check'], stdout='2\n')],
                              image='sha256:'+'1'*64, attempts=1))

    def test_real_review_and_control_read(self):
        tree = wizard.freeze(self.source, ['a.py'])
        self.assertEqual(self.security.call_count, 1)
        probe = dict(path='probe_test.py', answer='synthetic-echo')
        with tempfile.TemporaryDirectory(dir=self.root) as base:
            profile = wizard.publish(Path(base), tree, probe)
            snap = review.selected_snapshot(review.load_profile(profile))
            self.file.write_bytes(b'print(3)\n')
            _, files = review.arm(snap)
            self.assertEqual(files['a.py'], 'print(1)\n')
            self.assertEqual(set(files), {'a.py', probe['path']})
            proof = ReadProof(**probe)
            args = review.arguments('read_file', dict(path=probe['path']))
            proof.ask(dict(id=23, method='tools/call', params=dict(name='read_file', arguments=args)))
            actual = review.invoke('read_file', args, files)
            self.assertTrue(proof.accept(dict(id=23, result=actual)))
            self.assertFalse(proof.accept(dict(id=23, result=actual)))
            process = Mock()
            process.poll.return_value = None
            with self.assertRaises(wizard.Problem):
                wizard.await_read(process, self.root, probe['path'], 0)
            core.atomic_json(self.root/'access.json', {'path': probe['path']})
            wizard.await_read(process, self.root, probe['path'], 1)

    def test_denial_and_incomplete_selection(self):
        for refusal in (ValueError('not public'), (), ('a.py', 'extra.py')):
            self.security.side_effect = [refusal]
            with self.assertRaises(wizard.Problem):
                wizard.freeze(self.source, ['a.py'])
        self.security.side_effect = [file_review.Snapshot('different-target', 'read-only', (), (),
                                                          (('a.py', self.file.read_bytes(), False),))]
        with self.assertRaises(wizard.Problem):
            wizard.freeze(self.source, ['a.py'])
        self.assertEqual(self.file.read_bytes(), b'print(1)\n')

    def test_existing_tunnel_lifecycle_and_saved_settings(self):
        # Exercise the real connect locks, prompts, session and cleanup.
        # Only Docker, network and the external executable are replaced.
        import platform
        import subprocess as sp
        import sessions
        state = self.root/'config/dot-sandbox'
        os.environ['XDG_CONFIG_HOME'] = str(state.parent)
        tree = wizard.freeze(self.source, ['a.py'])
        challenge = dict(path='probe_fresh.py', answer='synthetic-reply')
        profile = wizard.publish(self.root, tree, challenge)
        entered = ['tunnel_'+'a'*32, 'synthetic-runtime-value']
        process = Mock()
        process.pid = 99999
        process.poll.return_value = None
        process.wait.return_value = 0
        def commands(argv, **kwargs):
            self.assertNotIn(entered[1], str(argv))
            self.assertIn(argv[0], ('docker', '/synthetic/client'))
            return sp.CompletedProcess(argv, 0, stdout='linux/'+platform.machine())
        def started(argv, **kwargs):
            from contextlib import nullcontext
            self.assertNotIn(entered[1], str(argv))
            self.assertEqual(kwargs['env']['CONTROL_PLANE_API_KEY'], entered[1])
            Path(argv[argv.index('--health.url-file')+1]).write_text('http://127.0.0.1:12345')
            probe = json.loads((state/'probe.json').read_text())
            self.assertEqual(probe, challenge)
            core.atomic_json(state/'access.json', {'path':probe['path']})
            return nullcontext(process)
        with patch.object(sys.stdin, 'isatty', return_value=True), patch('getpass.getpass', side_effect=entered) as hidden, \
             patch('shutil.which', return_value='/synthetic/client'), patch.object(sp, 'run', side_effect=commands), \
             patch.object(sp, 'check_output', return_value=''), patch.object(sp, 'Popen', side_effect=started), \
             patch.object(sessions, 'proc_identity', return_value=None), patch('os.killpg', side_effect=AssertionError):
            for attempt in range(2):
                connector = wizard.load_connector()
                with patch.object(connector, 'ready', return_value=True), \
                     patch.object(wizard, 'load_connector', return_value=connector):
                    self.assertEqual(wizard.relay(profile, challenge, 'sha256:'+'1'*64, None, False, tree=tree), 0, self.out.getvalue())
                self.assertFalse((state/'active.json').exists())
                self.assertFalse((state/'probe.json').exists())
                self.assertEqual(hidden.call_count, 2)
                self.assertNotIn(entered[1], self.out.getvalue())
                self.assertEqual((state/'settings.secret').stat().st_mode & 0o777, 0o600)
                self.assertIn('MCP: confirmed', self.out.getvalue())
        self.assertEqual(self.file.read_bytes(), b'print(1)\n')

    def test_refusal_prevents_docker_and_tunnel(self):
        with patch.object(wizard, 'host'), patch.object(sys.stdin, 'isatty', return_value=True), \
             patch.object(sys.stdout, 'isatty', return_value=True), patch('builtins.input', side_effect=[str(self.source),'a.py','n']), \
             patch.object(wizard, 'docker') as docker, patch.object(wizard, 'relay') as relay:
            self.assertNotEqual(wizard.main(['connect']), 0)
            docker.assert_not_called()
            relay.assert_not_called()

    def test_drift_rejected(self):
        tree = wizard.freeze(self.source, ['a.py'])
        self.file.write_bytes(b'print(3)\n')
        with self.assertRaises(wizard.Problem):
            pilot.validated(self.config(), self.path, self.state, tree)

    def test_default_save_reopen_and_backup(self):
        answers = ['demo', str(self.source), 'local', 'a.py', 'a.py', '', 'a.py', '1', '2', '',
                   'python a.py', '2', 'Change the printed value to two', '', '1', 'y', '']
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(sys.stdout, 'isatty', return_value=True), \
             patch.object(pilot.job_container, 'run', return_value=True), patch('builtins.input', side_effect=answers):
            self.assertEqual(pilot.setup(), 0)
        self.assertTrue(self.path.is_file())
        self.assertFalse((self.state/'autopilot').exists())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(sys.stdout, 'isatty', return_value=True), \
             patch.object(pilot.job_container, 'run', return_value=True), patch('builtins.input', side_effect=['demo','yes','1','y','s']):
            self.assertEqual(pilot.setup(), 0)
        self.assertFalse(list(self.path.parent.glob('*.bak.json')))
        config = json.loads(self.path.read_text())
        previous = config['goal']
        config['goal'] = 'Print three instead of two'
        pilot.save(self.path, config)
        backup, = self.path.parent.glob('*.bak.json')
        self.assertEqual(json.loads(backup.read_text())['goal'], previous)
        config['goal'] = 'password=not-for-saving'
        with self.assertRaises(wizard.Problem):
            pilot.save(self.path, config)
        self.assertNotIn('password', self.path.read_text())
        self.assertEqual(self.file.read_bytes(), b'print(1)\n')

    def test_missing_executor(self):
        tree = wizard.freeze(self.source, ['a.py'])
        plan = pilot.validated(self.config(), self.path, self.state, tree)
        with patch.object(pilot.job_container, 'run', return_value=False), self.assertRaises(wizard.Problem):
            pilot.preflight('custom', plan, tree)
        self.assertFalse(self.state.exists())

    def test_cancel_before_upload(self):
        from provider061 import setup071 as provider
        config = self.config()
        config['mode'] = 'provider'
        config['plan']['executor'] = 'provider'
        tree = wizard.freeze(self.source, ['a.py'])
        plan = pilot.validated(config, self.path, self.state, tree)
        with patch('builtins.input', return_value='n'), patch.object(provider, 'completion') as send, self.assertRaises(wizard.Problem):
            pilot.execute(self.state, 'demo', config, plan, tree, self.path)
        send.assert_not_called()
        self.assertFalse(self.state.exists())

    def run_project(self, filename, kind, passed):
        if kind == 'git':
            project_runner._git(self.source, 'init', '-q', '--template=')
            project_runner._git(self.source, 'add', '--', filename)
            project_runner._git(self.source, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'baseline')
        before = (self.source/filename).read_bytes()
        tree = wizard.freeze(self.source, [filename])
        config = self.config(filename, kind)
        plan = pilot.validated(config, self.path, self.state, tree)
        calls = []
        def isolated(plan, files, deadline, *, request=None, check=None):
            calls.append('executor' if request else 'test')
            if request:
                self.assertEqual(files, tree)
                return {filename: (before.replace(b'1', b'2'), False)}
            self.assertEqual(dict((n,b) for n,b,_ in files)[filename], before.replace(b'1', b'2'))
            return passed
        with patch.object(pilot.job_container, 'run', side_effect=isolated):
            code = pilot.execute(self.state, 'demo', config, plan, tree, self.path)
        self.assertEqual(code, int(not passed), self.out.getvalue())
        self.assertEqual(calls, ['executor','test','test'] if passed else ['executor','test'])
        self.assertEqual((self.source/filename).read_bytes(), before)
        task, = release.command('status', state_root=self.state)['tasks']
        self.assertEqual(task['state'], 'COMPLETED' if passed else 'FAILED')
        dest = self.state/'autopilot/exports'/task['task_id']
        if passed:
            self.assertIn(b'@@', (dest/'changes.patch').read_bytes())
            self.assertIn('replay', (dest/'tests.log').read_text())
            self.assertEqual(json.loads((dest/'result.json').read_text())['changed'], [filename])
        else:
            self.assertFalse(dest.exists())

    def test_python_git_real_clean_replay(self):
        self.run_project('a.py', 'git', True)

    def test_js_without_git(self):
        self.file.unlink()
        (self.source/'index.js').write_bytes(b'console.log(1);\n')
        self.run_project('index.js', 'folder', True)

    def test_failed_checks_no_patch(self):
        self.run_project('a.py', 'folder', False)
