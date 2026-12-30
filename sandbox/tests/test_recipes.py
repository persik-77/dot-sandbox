import contextlib
import io
import os
import unittest
from unittest import mock

from sandbox import recipes

IMAGE = os.getenv('DOT_TEST_EXEC_IMAGE')


class RecoveryBoundary(unittest.TestCase):
    def test_slow_positive_does_not_consume_negative_window(self):
        lab = mock.Mock()
        lab.register.return_value = {'source': 'fixture'}
        lab.plan.side_effect = [('first', {'fix': 'one'}, {}), ('second', {'fix': 'two'}, {})]
        clock, observed = [0], []

        def command(verb, task, **options):
            if verb == 'history':
                observed.append(task)
                return {'events': [{'kind': 'PROJECT_INTENT'}, {'kind': 'PROJECT_EXPORTED'}]
                        if len(observed) == 2 else [{'kind': 'PROJECT_INTENT'}]}
            if verb == 'progress':
                status = 'retry_delay' if task == 'first' else 'ambiguous_delivery'
                return {'steps': [{'id': 'fix', 'status': status}]}
            clock[0] += 300

        lab.autopilot.side_effect = command
        lab.export.return_value = None
        runner = mock.Mock(pid=123)
        runner.poll.return_value = None
        runner.wait.return_value = -9
        with mock.patch.object(recipes.sp, 'Popen', return_value=runner), \
             mock.patch.object(recipes.signal, 'SIGKILL', 9, create=True), \
             mock.patch.object(recipes.os, 'killpg', create=True) as kill, \
             mock.patch.object(recipes.time, 'monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(recipes.time, 'sleep'), \
             mock.patch.object(recipes, '_outcome', return_value={'status': 'PASS'}):
            self.assertTrue(recipes.recover(lab)['negative_ok'])
        self.assertIn('two', observed)
        self.assertEqual(kill.call_count, 2)

    def test_missing_intent_stops_before_resume(self):
        runner = mock.Mock(pid=123)
        runner.poll.return_value = None
        runner.wait.return_value = -9
        lab = mock.Mock()
        lab.autopilot.return_value = {'events': []}
        with mock.patch.object(recipes.sp, 'Popen', return_value=runner), \
             mock.patch.object(recipes.signal, 'SIGKILL', 9, create=True), \
             mock.patch.object(recipes.os, 'killpg', create=True) as kill, \
             mock.patch.object(recipes.time, 'monotonic', side_effect=[0, 1, 121]), \
             mock.patch.object(recipes.time, 'sleep'), \
             self.assertRaisesRegex(recipes.RecipeError, 'intent not observed'):
            recipes._interrupt_attempt(lab, 'missing')
        lab.autopilot.assert_called_once_with('history', 'missing')
        kill.assert_called_once_with(123, 9)
        runner.wait.assert_called_once()


class Definitions(unittest.TestCase):
    def test_every_required_recipe_exists_and_is_labeled_scripted(self):
        self.assertEqual(set(recipes.RECIPES), {'regression_fix', 'bounded_feature', 'review_readonly', 'integrate',
                                                'optimize', 'recover', 'issue_fix'})
        self.assertIn('not a model', recipes.SCRIPTED)
        self.assertIn('SCRIPTED REFERENCE PROGRAM', recipes.__doc__)

    def test_agent_command_is_passed_to_issue_fix(self):
        seen = []
        def fake_issue_fix(lab, agent_cmd):
            seen.append(agent_cmd)
            return dict(status='PASS', negative_ok=True)
        with mock.patch.object(recipes, 'RECIPES', {'issue_fix': (fake_issue_fix, True)}), \
             mock.patch.object(recipes, 'Lab', return_value=object()), \
             contextlib.redirect_stdout(io.StringIO()):
            result = recipes.main(['--image', 'sha256:test', '--only', 'issue_fix',
                                  '--agent-cmd', 'python responder.py', '--keep'])
        self.assertEqual(result, 0)
        self.assertEqual(seen, ['python responder.py'])

    def test_missing_image_is_refused(self):
        self.assertEqual(recipes.main(['--image', 'latest']), 2)


@unittest.skipUnless(IMAGE, 'requires DOT_TEST_EXEC_IMAGE and Docker')
class Run(unittest.TestCase):
    def run_recipe(self, name):
        func, _ = recipes.RECIPES[name]
        lab = recipes.Lab(IMAGE)
        self.addCleanup(__import__('shutil').rmtree, lab.base, True)
        result = func(lab)
        self.assertEqual(result['status'], 'PASS', result)
        self.assertTrue(result['negative_ok'], result)
        return result

    def test_regression_fix(self):
        self.run_recipe('regression_fix')

    def test_bounded_feature(self):
        self.run_recipe('bounded_feature')

    def test_review_readonly(self):
        self.run_recipe('review_readonly')

    def test_integrate(self):
        self.assertTrue(self.run_recipe('integrate')['plan_complete'])

    def test_optimize(self):
        self.run_recipe('optimize')

    def test_recover(self):
        result = self.run_recipe('recover')
        self.assertEqual((result['status_after_kill'], result['exports']), ('retry_delay', 1))

    def test_issue_fix(self):
        result = self.run_recipe('issue_fix')
        self.assertEqual(result['agent_kind'], 'fixture')
        self.assertEqual(result['agent'], 'fixture responder (not a model)')
        self.assertEqual(result['model_quality'], 'UNVERIFIED: no model was called')
        self.assertEqual(result['positive_run']['exported'], ['calc/ops.py'])
        self.assertTrue(result['positive_run']['rollback_restored'])


if __name__ == '__main__':
    unittest.main()
