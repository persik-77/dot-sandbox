import os
from pathlib import Path
import shlex
import shutil
import sys
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from sandbox import agent_driver
from sandbox.agents.fixture_responder import LABEL


def command_string(*parts):
    values = [str(part) for part in parts]
    return subprocess.list2cmdline(values) if os.name == 'nt' else shlex.join(values)


class ResponderContract(unittest.TestCase):
    def setUp(self):
        self.payload = dict(problem='Aggregate supplied values.',
                            files={'calc/ops.py': 'def total(values):\n    return len(values)\n'},
                            editable=['calc/ops.py'], creatable=[], tests=['tests/test_ops.py'])

    def test_fixture_responder_is_labeled_and_returns_a_source_edit(self):
        self.assertEqual(agent_driver.metadata(),
                         dict(agent_kind='fixture', agent=LABEL,
                              model_quality='UNVERIFIED: no model was called'))
        edits = agent_driver._responder(self.payload, None, env=os.environ.copy(), cwd=Path.cwd())
        self.assertEqual([edit['path'] for edit in edits], ['calc/ops.py'])
        self.assertIn('return sum(values)', edits[0]['content'])

    def test_no_matching_fixture_returns_noop(self):
        payload = dict(self.payload, files={'calc/ops.py': 'def total(values):\n    return values[0]\n'})
        self.assertEqual(agent_driver._responder(payload, None, env=os.environ.copy(), cwd=Path.cwd()), [])

    def test_external_responder_uses_json_contract(self):
        script = Path(__file__).with_name('issue_fix_external_responder.py')
        with tempfile.TemporaryDirectory(prefix='issue fix responder ') as directory:
            spaced_script = Path(directory) / script.name
            shutil.copyfile(script, spaced_script)
            command = command_string(sys.executable, spaced_script)
            edits = agent_driver._responder(self.payload, command, env=os.environ.copy(), cwd=directory)
        self.assertEqual([edit['path'] for edit in edits], ['calc/ops.py'])
        self.assertIn('return sum(values)', edits[0]['content'])
        self.assertEqual(agent_driver.metadata(command),
                         dict(agent_kind='external', agent='external responder', model_quality='operator-run'))

    def test_invalid_responder_output_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'bad.py'
            script.write_text('print("{}")\n')
            with self.assertRaises(agent_driver.AgentDriverError):
                agent_driver._responder(self.payload, command_string(sys.executable, script),
                                        env=os.environ.copy(), cwd=directory)

    def test_subprocess_command_preserves_windows_path_and_splits_posix(self):
        windows = r'C:\Program Files\Agent\python.exe responder.py'
        result = SimpleNamespace(returncode=0, stdout=b'{"edits":[]}')
        with mock.patch.object(agent_driver.subprocess, 'run', return_value=result) as run:
            with mock.patch.object(agent_driver.os, 'name', 'nt'):
                agent_driver._responder(self.payload, windows, env={}, cwd='.')
        self.assertEqual(run.call_args.args[0], windows)

        posix = "'/tmp/Agent Python/python' responder.py"
        with mock.patch.object(agent_driver.subprocess, 'run', return_value=result) as run:
            with mock.patch.object(agent_driver.os, 'name', 'posix'):
                agent_driver._responder(self.payload, posix, env={}, cwd='.')
        self.assertEqual(run.call_args.args[0], ['/tmp/Agent Python/python', 'responder.py'])


class DriverArguments(unittest.TestCase):
    def test_task_and_external_command_arguments(self):
        args = agent_driver.parse_args(['task-id', '--agent-cmd', 'python responder.py'])
        self.assertEqual((args.task, args.agent_cmd), ('task-id', 'python responder.py'))
        args = agent_driver.parse_args(['task-id'])
        self.assertIsNone(args.agent_cmd)
