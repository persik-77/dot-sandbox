"""An explicit private Provider state must not eagerly resolve an unavailable user home."""
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class ProviderHome(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, 'path', [str(ROOT), str(ROOT/'provider061'), *sys.path]))
        import ntboot
        from provider061 import clients071, setup071
        self.service, self.client = setup071, clients071
        self.home = ROOT/'isolated-provider-fixture'
        self.enterContext(patch.dict(os.environ, {'DOT_HOME': str(self.home)}, clear=True))
        self.lookup = self.enterContext(patch.object(ntboot, 'user_home', side_effect=RuntimeError('no home')))

    def test_explicit_state_before_dispatch(self):
        self.assertEqual(self.service.settings(), (self.home, 18861))
        self.lookup.assert_not_called()

    def test_status_checks_ownership_in_explicit_state(self):
        with patch.object(self.client.runtime, 'connect_owned', side_effect=OSError) as connect:
            self.assertEqual(self.client.status(18861, 'fixture'), 0)
        self.assertEqual(connect.call_args.args[1:], (self.home, 18861))
        self.lookup.assert_not_called()

    def test_legacy_entry_state_before_serve(self):
        # Import the real entry point without loading optional browser/HTTP dependencies.
        unused = SimpleNamespace(web=None, Accessible=None, Browser=None, Desktop=None,
                                 app=None, MODELS=None, EFFORTS=None)
        with patch.dict(sys.modules, dict.fromkeys(('aiohttp', 'server', 'transport', 'performance070'), unused)):
            module = runpy.run_path(str(ROOT/'provider061/manage.py'))
        self.assertEqual(module['ROOT'], self.home)
        self.lookup.assert_not_called()

    def test_default_and_invalid_paths(self):
        del os.environ['DOT_HOME']
        with self.assertRaisesRegex(RuntimeError, 'no home'):
            self.service.settings()
        self.lookup.side_effect = None
        self.lookup.return_value = ROOT
        self.assertEqual(self.service.settings()[0], ROOT/'.local/share/dot061')
        for value in ('', 'relative'):
            os.environ['DOT_HOME'] = value
            with self.assertRaises(self.service.Problem):
                self.service.settings()
