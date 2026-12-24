import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from host_setup import wizard as wizard
import host_setup.common as common
from autopilot import setup_wizard as pilot


class WizardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, XDG_CONFIG_HOME=temp.name, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_handlers(self):
        with patch.object(wizard, 'connect', return_value=7) as connect:
            self.assertEqual(wizard.main(['connect']), 7)
            connect.assert_called_once()
        with patch.object(pilot, 'setup', return_value=9) as setup:
            self.assertEqual(wizard.main(['autopilot', 'setup']), 9)
            setup.assert_called_once()
        with patch('sys.stderr', io.StringIO()):
            self.assertNotEqual(wizard.main(['autopilot', 'run']), 0)

    def test_stack_never_executes(self):
        with patch('subprocess.run', side_effect=AssertionError):
            self.assertIn('unknown', pilot.detect(self.home))
            (self.home/'package.json').write_text('{"scripts":{"test":"touch unsafe"}}')
            self.assertIn('javascript', pilot.detect(self.home))
            (self.home/'app.py').touch()
            self.assertIn('python', pilot.detect(self.home))
            self.assertFalse((self.home/'unsafe').exists())

    def test_refused_install(self):
        with patch('shutil.which', side_effect=lambda name: None if name=='docker' else name), \
             patch('builtins.input', return_value='no'), patch('subprocess.run') as run, \
             self.assertRaises(common.Problem):
            common.docker()
        run.assert_not_called()

    def test_bad_arguments_are_not_echoed(self):
        with patch('sys.stderr', io.StringIO()) as err:
            self.assertNotEqual(wizard.main(['connect','--runtime-key','not-for-output']), 0)
            self.assertNotIn('not-for-output', err.getvalue())

    def test_reject_invalid_tunnel_settings(self):
        connector = wizard.load_connector()
        with self.assertRaises(connector.ConnectError):
            connector.validate(dict(tunnel_id='wrong', runtime_key='not-a-runtime-key'))
        with self.assertRaises(connector.ConnectError):
            connector.validate(dict(tunnel_id='tunnel_'+'x'*32, runtime_key='sk-admin-not-allowed'))
