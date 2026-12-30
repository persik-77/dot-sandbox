import contextlib
import io
import json
import os
import shlex
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sandbox import fixbench

TASK = dict(
    id='inclusive-limit', file='pkg/limits.py', old='return n <= LIMIT', new='return n < LIMIT', import_path='',
    problem='The size check refuses a request of exactly the maximum size; the maximum itself must be allowed.',
    hidden_test='''import unittest
from pkg import limits

class Hidden(unittest.TestCase):
    def test_maximum_allowed(self):
        self.assertTrue(limits.fits(10))

    def test_regression_over_refused(self):
        self.assertFalse(limits.fits(11))
''')


def command_string(*parts):
    values = [str(part) for part in parts]
    return subprocess.list2cmdline(values) if os.name == 'nt' else shlex.join(values)


@unittest.skipIf(shutil.which('git') is None, 'git apply is required')
class FixBench(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='sandbox-fixbench-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        repo = self.tmp / 'repo'
        (repo / 'pkg').mkdir(parents=True)
        (repo / 'pkg' / '__init__.py').write_text('')
        (repo / 'pkg' / 'limits.py').write_text('LIMIT = 10\n\n\ndef fits(n):\n    """Size check."""\n    return n <= LIMIT\n')
        for i in range(40):
            (repo / 'pkg' / f'a{i:02d}_filler.py').write_text(f'def filler_{i}():\n    return {i}\n' * 200)
        self.repo = repo
        self.snapshot = {p: p.read_bytes() for p in repo.rglob('*') if p.is_file()}

    def run_bench(self, **kw):
        result = fixbench.run(self.repo, [TASK], self.tmp / 'work', **kw)
        self.assertEqual({p: p.read_bytes() for p in self.repo.rglob('*') if p.is_file()}, self.snapshot,
                         'the operator repository must never be modified')
        return {r['strategy']: r for r in result['rows']}, result

    def test_preflight_and_strategies_with_the_oracle(self):
        rows, result = self.run_bench()
        self.assertEqual(result['preflight'], [dict(task='inclusive-limit', clean_passes=True, defect_fails=True,
                                                    valid=True)])
        # Retrieval found the fault in one request; the stale index dropped the changed chunk instead of serving it.
        self.assertTrue(rows['retrieval']['retrieval']['fault_in_context'])
        self.assertEqual(rows['retrieval']['retrieval']['requests'], 1)
        self.assertEqual(rows['retrieval']['retrieval']['sync']['changed'], 1)
        self.assertFalse(rows['retrieval_stale']['retrieval']['fault_in_context'])
        self.assertGreaterEqual(rows['retrieval_stale']['retrieval']['stale_dropped'], 1)
        self.assertFalse(rows['retrieval_stale']['patch']['patch_produced'])
        # Filler files sort before pkg/limits.py, so the budgeted prefix never reaches it.
        self.assertFalse(rows['prefix']['retrieval']['fault_in_context'])
        self.assertTrue(rows['scan']['retrieval']['fault_in_context'])
        self.assertEqual(rows['scan']['retrieval']['requests'], 42)
        for name in ('retrieval', 'scan'):
            patch = rows[name]['patch']
            self.assertEqual((patch['applies'], patch['hidden_pass'], patch['regression_pass'], patch['patch_lines'],
                              patch['files_touched']), (True, True, True, 2, ['pkg/limits.py']), name)

    def test_external_agent_wrong_patch_is_caught_by_hidden_regressions(self):
        agent = self.tmp / 'agent.py'
        # Over-broad "fix": allows everything, so the regression half of the hidden suite fails.
        agent.write_text('import json,sys\njson.load(sys.stdin)\nprint("""--- a/pkg/limits.py\n+++ b/pkg/limits.py\n'
                         '@@ -3,4 +3,4 @@\n \n def fits(n):\n     \\"\\"\\"Size check.\\"\\"\\"\n-    return n < LIMIT\n'
                         '+    return True\n""", end="")\n')
        rows, _ = self.run_bench(agent_cmd=command_string(sys.executable, agent), strategies=('retrieval',))
        patch = rows['retrieval']['patch']
        self.assertTrue(patch['applies'], patch.get('apply_error'))
        self.assertTrue(patch['hidden_pass'] is False and patch['regression_pass'] is False)

    def test_external_command_is_passed_native_on_windows_and_split_on_posix(self):
        windows = r'C:\Agent Directory\python.exe responder.py'
        with mock.patch.object(fixbench.sp, 'run',
                               return_value=SimpleNamespace(returncode=0, stdout=b'')) as run:
            with mock.patch.object(fixbench.os, 'name', 'nt'):
                fixbench.external(windows, TASK, ['context'])
        self.assertEqual(run.call_args.args[0], windows)
        self.assertIsInstance(run.call_args.kwargs['input'], bytes)
        self.assertNotIn('text', run.call_args.kwargs)

        posix = "'/tmp/Agent Directory/python' responder.py"
        with mock.patch.object(fixbench.sp, 'run',
                               return_value=SimpleNamespace(returncode=0, stdout=b'')) as run:
            with mock.patch.object(fixbench.os, 'name', 'posix'):
                fixbench.external(posix, TASK, ['context'])
        self.assertEqual(run.call_args.args[0], ['/tmp/Agent Directory/python', 'responder.py'])
        self.assertIsInstance(run.call_args.kwargs['input'], bytes)
        self.assertNotIn('text', run.call_args.kwargs)

    def test_invalid_task_is_reported_not_scored(self):
        bad = dict(TASK, id='no-op', new='return n <= LIMIT  # same')
        result = fixbench.run(self.repo, [bad], self.tmp / 'work')
        self.assertEqual(result['preflight'][0]['valid'], False)
        self.assertEqual(result['rows'], [])

    def test_report_labels_fixture_results_as_not_model_quality(self):
        tasks = self.tmp / 'tasks.json'
        tasks.write_text(json.dumps(dict(schema=fixbench.SCHEMA, tasks=[TASK])))
        out = self.tmp / 'out'
        with contextlib.redirect_stdout(io.StringIO()):
            code = fixbench.main(['--repo', str(self.repo), '--tasks', str(tasks), '--out', str(out),
                                  '--only', 'retrieval'])
        self.assertEqual(code, 0)
        report = json.loads((out / 'report.json').read_text())
        self.assertEqual(report['agent_kind'], 'fixture')
        self.assertIn('not a model', report['agent'])
        self.assertTrue(report['model_quality'].startswith('UNVERIFIED'))
        self.assertIn('not model quality', (out / 'report.md').read_text())
        self.assertNotIn(str(Path(os.path.expanduser('~'))), (out / 'report.md').read_text())

    def test_shipped_tasks_are_well_formed(self):
        doc = fixbench.load_tasks(fixbench.HERE / 'fixbench_tasks.json')
        self.assertGreaterEqual(len(doc['tasks']), 6)
        for task in doc['tasks']:
            self.assertNotIn(task['file'], task['problem'], 'the statement must not name the file')
            self.assertNotIn(task['old'], task['problem'])
            self.assertIn('def test_regression', task['hidden_test'])


if __name__ == '__main__':
    unittest.main()
