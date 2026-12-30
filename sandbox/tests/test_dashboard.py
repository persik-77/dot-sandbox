import json
import os
import unittest
from pathlib import Path

from sandbox import dashboard_fixture, dashboard_model as dm

PROTO = Path(__file__).resolve().parents[1] / 'prototypes'


class Model(unittest.TestCase):
    def setUp(self):
        self.model = dashboard_fixture.fixture()
        self.steps = {(p['name'], s['id']): s for p in self.model['projects'] for pl in p['plans'] for s in pl['steps']}

    def test_versioned_read_only_multi_project(self):
        self.assertEqual((self.model['schema'], self.model['read_only']), ('dot-sandbox.dashboard/1', True))
        self.assertEqual([p['name'] for p in self.model['projects']], ['billing', 'calc', 'docs-site', 'notes'])
        self.assertEqual(self.model['stages'], list(dm.STAGES))

    def test_stages_come_only_from_receipts(self):
        join = self.steps['calc', 'join']['stages']
        self.assertEqual([join[k] for k in dm.STAGES], ['yes', 'yes', 'not_recorded', 'yes', 'not_recorded', 'not_recorded'])
        working = self.steps['billing', 'refund-api']['stages']
        self.assertEqual((working['tests_passed'], working['integrated']), ('no', 'no'))
        # A verified step whose join has not run is not integrated.
        self.assertEqual(self.steps['billing', 'invoice-rounding']['stages']['integrated'], 'no')

    def test_dependencies_blockers_next_and_progress(self):
        billing = self.model['projects'][0]['plans'][0]
        self.assertEqual(billing['progress'], dict(verified=1, total=4))
        self.assertEqual(self.steps['billing', 'join']['blocked_by'], ['refund-api', 'csv-export'])
        self.assertEqual(billing['current_blocker'], 'The MCP client is not connected.')
        self.assertIn('Sandbox cannot start a turn', self.steps['billing', 'csv-export']['next'])

    def test_stale_and_offline(self):
        self.assertTrue(self.steps['billing', 'refund-api']['stale'])
        self.assertFalse(self.steps['billing', 'csv-export']['stale'])
        self.assertTrue(self.model['projects'][2]['offline'])

    def test_changed_files_checks_roles_and_no_bodies(self):
        join = self.steps['calc', 'join']
        self.assertEqual((join['changed_count'], join['checks'], join['actor']), (4, ['units'], 'integrator'))
        text = json.dumps(self.model)
        for word in ('def ', 'diff --git', 'return a +'):
            self.assertNotIn(word, text)

    def test_secrets_markup_and_long_values_are_cleaned(self):
        status, progresses, results = dashboard_fixture.documents()
        step = next(iter(progresses.values()))['steps'][0]
        step['reason'] = 'see ' + 'gh' + 'p_' + 'x' * 36
        step['status'] = 'blocked'
        step['next'] = '<img src=x onerror=alert(1)>' + 'y' * 900
        model = dm.build(status, progresses, results, now_ms=dashboard_fixture.NOW)
        found = model['projects'][1]['plans'][0]['steps'][0]
        self.assertEqual(found['blocker'], '[redacted]')
        self.assertNotIn('<', found['next'])
        self.assertLessEqual(len(found['next']), 300)

    def test_actions_are_existing_commands_and_grant_nothing(self):
        actions = self.steps['billing', 'refund-api']['actions']
        self.assertEqual(set(actions), {'pause', 'resume', 'cancel', 'revoke', 'approve'})
        self.assertTrue(all(a.startswith('./dot-sandbox ') for a in actions.values()))
        self.assertNotIn('--approve ' + 'DIGEST', actions['pause'])

    def test_missing_state_is_offline(self):
        model = dm.collect('/nonexistent/sandbox-state')
        self.assertTrue(model['offline'] if 'offline' in model else model['projects'] == [])

    def test_fixture_file_matches_generator(self):
        saved = json.loads((PROTO / 'fixture.json').read_text())
        self.assertEqual(saved, json.loads(json.dumps(self.model)))


class Prototypes(unittest.TestCase):
    def test_both_use_the_same_fixture_and_no_external_assets(self):
        fixture = (PROTO / 'fixture.json').read_text().strip()
        for name in ('prototype-a.html', 'prototype-b.html'):
            html = (PROTO / name).read_text()
            self.assertIn(json.dumps(json.loads(fixture), separators=(',', ':')), html)
            for bad in ('http://', 'https://', '<link', 'src="', "src='", '@import', 'fetch(', 'XMLHttpRequest'):
                self.assertNotIn(bad, html, (name, bad))
            self.assertIn('name="viewport"', html)
            self.assertIn('PROTOTYPE', html)


@unittest.skipUnless(os.getenv('DOT_TEST_EXEC_IMAGE'), 'requires Docker for a real recipe run')
class Adapter(unittest.TestCase):
    def test_collect_from_a_real_integrate_run(self):
        from sandbox import recipes
        import shutil
        lab = recipes.Lab(os.environ['DOT_TEST_EXEC_IMAGE'])
        self.addCleanup(shutil.rmtree, lab.base, True)
        self.assertEqual(recipes.integrate(lab)['status'], 'PASS')
        model = dm.collect(lab.base / 'state')
        plans = [pl for p in model['projects'] if p['name'] == 'integrate' for pl in p['plans']]
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]['progress'], dict(verified=3, total=3))
        self.assertEqual(sorted(s['id'] for s in plans[0]['steps']), ['join', 'mean', 'shout'])
        self.assertTrue(all(s['stages']['integrated'] == 'yes' for s in plans[0]['steps']))


if __name__ == '__main__':
    unittest.main()
