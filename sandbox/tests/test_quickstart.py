import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sandbox import quickstart as qs

SCRIPT = Path(qs.__file__)
FACTS = dict(os='Linux', machine='x86_64', python='3.10.12', python311=None, uv=None, git='/usr/bin/git',
             docker=None, docker_access=None, image=None, chrome=None, display=False, admin=False, wsl=False,
             source='/src', version='0.14.4')


@unittest.skipIf(qs._admin(), 'quickstart refuses root/Administrator by design')
class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='qs with spaces '))
        self.addCleanup(__import__('shutil').rmtree, self.tmp, True)
        self.state = self.tmp / 'state dir'

    def cli(self, *args, env=None, python=sys.executable):
        done = subprocess.run([python, '-I', '-B', str(SCRIPT), '--state', str(self.state), '--json', *args],
                              capture_output=True, env=dict(os.environ, **(env or {})), timeout=120)
        out = done.stdout.decode() or done.stderr.decode()
        return done.returncode, json.loads(out)

    def test_check_writes_nothing(self):
        code, out = self.cli()
        self.assertEqual((code, out['ready']), (0, True))
        self.assertFalse(self.state.exists())

    def test_first_task_exports_a_proven_change(self):
        code, out = self.cli('--yes')
        self.assertEqual(code, 0, out)
        result = out['result']
        self.assertTrue(result['failed_before'] and result['passed_after'] and result['original_unchanged'])
        self.assertFalse(result['isolated'])
        self.assertEqual(result['changed'], ['calc/ops.py', 'tests/test_add.py'])
        export = Path(result['export'])
        self.assertEqual(sorted(p.name for p in export.iterdir()), ['changes.patch', 'result.json', 'tests.log'])
        self.assertIn('+    return a + b', (export / 'changes.patch').read_text())
        self.assertLess(result['seconds'], 30)
        digest = __import__('hashlib').sha256((export / 'changes.patch').read_bytes()).hexdigest()
        self.assertEqual(digest, result['patch_sha256'])
        if os.name != 'nt':
            self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)

    def test_sample_files_use_lf_and_patch_applies(self):
        git = shutil.which('git')
        if not git:
            self.skipTest('git is not installed')
        created, result = qs.local_task(qs.State(self.state))
        original = self.state / created[0] / 'original'
        copy = self.state / created[0] / 'copy'
        for root in (original, copy):
            for path in root.rglob('*'):
                if path.is_file():
                    self.assertNotIn(b'\r', path.read_bytes(), str(path))
        done = subprocess.run([git, '-c', 'core.autocrlf=false', 'apply', '--check',
                               str(Path(result['export']) / 'changes.patch')],
                              cwd=str(original), capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))

    def test_rerun_preserves_state_and_undo_restores_config(self):
        self.cli('--yes')
        first = sorted((self.state / 'exports').iterdir())
        self.cli('--yes')
        manifest = json.loads((self.state / 'manifest.json').read_text())
        self.assertEqual(manifest['runs'], 2)
        self.assertTrue(set(first) <= set((self.state / 'exports').iterdir()))
        config = json.loads((self.state / 'config.json').read_text())
        config['mode'] = 'older'
        (self.state / 'config.json').write_text(json.dumps(config))
        self.cli('--yes')
        self.assertEqual(json.loads((self.state / 'config.json').read_text())['mode'], 'local')
        code, out = self.cli('--undo')
        self.assertEqual((code, out['config']['mode']), (0, 'older'))
        self.assertEqual(self.cli('--undo')[0], 4)

    def test_interrupted_run_is_rolled_back_on_the_next_run(self):
        for point, partial in (('copy', 1), ('export', 2)):
            code, out = self.cli('--yes', env=dict(DOT_QUICKSTART_FAIL_AFTER=point))
            self.assertEqual(code, 9)
            self.assertTrue((self.state / 'journal.json').exists())
            code, out = self.cli('--recover')
            self.assertEqual(len(out['recovered']), partial)
            self.assertTrue(all((self.state/p).exists() for p in out['recovered']))
            self.assertEqual(list((self.state / 'work').iterdir()), [])
            self.assertFalse((self.state / 'journal.json').exists())

    def test_unowned_or_modified_state_stays(self):
        self.state.mkdir()
        other=self.state/'keep'
        other.write_text('mine')
        self.assertEqual(self.cli('--uninstall')[0],5)
        self.assertEqual(other.read_text(),'mine')
        other.unlink()
        self.assertEqual(self.cli('--yes')[0],0)
        other.write_text('mine')
        self.assertEqual(self.cli('--uninstall')[0],5)
        self.assertTrue(other.is_file())

    def test_check_does_not_consume_a_recovery_journal(self):
        self.assertEqual(self.cli('--yes',env=dict(DOT_QUICKSTART_FAIL_AFTER='copy'))[0],9)
        journal=self.state/'journal.json'
        before=journal.read_bytes()
        self.cli('--check')
        self.assertEqual(journal.read_bytes(),before)

    def test_interruption_preserves_user_edits(self):
        self.assertEqual(self.cli('--yes',env=dict(DOT_QUICKSTART_FAIL_AFTER='export'))[0],9)
        partial=next((self.state/'exports').iterdir())
        (partial/'user.txt').write_text('my work')
        self.assertEqual(self.cli()[0],0)
        self.assertTrue((partial/'user.txt').is_file())
        self.assertEqual(self.cli('--yes')[0],0)
        self.assertEqual([x.read_text() for x in self.state.rglob('user.txt')],['my work'])
        self.assertEqual(self.cli('--uninstall')[0],5)

    def test_sparse_backups_are_never_replaced(self):
        self.assertEqual(self.cli('--yes')[0],0)
        for version in ('one','two','three'):
            (self.state/'config.json').write_text(json.dumps(dict(version=version)))
            if version=='three':(self.state/'config.json.bak-1').unlink()
            self.assertEqual(self.cli('--yes')[0],0)
        self.assertEqual(json.loads((self.state/'config.json.bak-2').read_text())['version'],'two')

    def test_uninstall_removes_only_the_state(self):
        self.cli('--yes')
        code, out = self.cli('--uninstall')
        self.assertEqual(code, 0)
        self.assertFalse(self.state.exists())
        self.assertTrue(SCRIPT.exists())

    def test_symlinked_state_is_refused(self):
        if os.name == 'nt':
            self.skipTest('symlinks need privileges on Windows')
        real = self.tmp / 'real'
        real.mkdir()
        self.state.symlink_to(real)
        code, out = self.cli('--yes')
        self.assertEqual(code, 5)
        self.assertEqual(list(real.iterdir()), [])

    def test_runs_on_python_older_than_the_main_cli(self):
        for name in ('python3.10', 'python3.9', 'python3.8', '/usr/bin/python3'):
            path = __import__('shutil').which(name)
            if path:
                code, out = self.cli('--yes', python=path)
                self.assertEqual(code, 0, (path, out))
                return
        self.skipTest('no older Python on this host')


class Plan(unittest.TestCase):
    def kinds(self, mode, **facts):
        return [(s['kind'], s['what'].split(' ')[0]) for s in qs.plan(mode, dict(FACTS, **facts))]

    def test_local_needs_nothing(self):
        self.assertTrue(qs.ready(qs.plan('local', FACTS)))

    def test_missing_python_docker_browser_and_display_are_named(self):
        steps = qs.plan('both', FACTS)
        text = json.dumps(steps)
        for word in ('Python 3.11', 'Docker Engine', 'uv', 'Chrome', 'desktop session', 'Sign in'):
            self.assertIn(word, text)
        self.assertFalse(qs.ready(steps))
        self.assertIn(('privileged', 'Install'), self.kinds('sandbox'))

    def test_docker_stages(self):
        self.assertIn(('privileged', 'Give'), self.kinds('sandbox', docker='/d', docker_access=False))
        self.assertIn(('download', 'Build'), self.kinds('sandbox', docker='/d', docker_access=True))
        ok = qs.plan('sandbox', dict(FACTS, python311='/p', docker='/d', docker_access=True, image='sha256:' + 'a' * 64))
        self.assertTrue(qs.ready(ok))

    def test_non_linux_sandbox_points_to_the_vm(self):
        self.assertIn(('manual', 'Sandbox'), self.kinds('sandbox', os='Darwin'))

    def test_sign_in_is_a_user_step_not_a_blocker(self):
        steps = qs.plan('provider', dict(FACTS, python311='/p', uv='/u', chrome='/c', display=True))
        self.assertTrue(qs.ready(steps))
        self.assertEqual(steps[-1]['kind'], 'login')
        self.assertEqual(steps[2]['what'], 'Chrome found: /c (Provider expects Google Chrome Stable)')

    def test_admin_is_warned(self):
        self.assertIn(('manual', 'You'), self.kinds('local', admin=True))

    def test_integrity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(qs.integrity(root)['status'], 'not_verified')
            (root / 'a').write_text('x')
            (root / 'SHA256SUMS').write_text('0' * 64 + '  a\n')
            self.assertEqual(qs.integrity(root)['status'], 'mismatch')

    def test_no_network_or_install_calls(self):
        calls = []
        with mock.patch.object(qs, '_run', side_effect=lambda argv, timeout=8: calls.append(argv) or (1, '')):
            qs.detect()
        self.assertTrue(all(Path(a[0]).stem.lower() in ('docker', 'python3.14', 'python3.13', 'python3.12', 'python3.11',
                                                 'python3', 'python', 'py') for a in calls), calls)
        self.assertFalse(any('install' in a or 'pull' in a for a in calls))


if __name__ == '__main__':
    unittest.main()