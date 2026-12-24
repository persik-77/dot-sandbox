"""Local, synthetic tool calls only. No listener, relay or system credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import review
from host_setup import mcp_task as mcp
from host_setup.file_review import Refused


class LocalTask(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.root = base / 'project'
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {'DOT_HOME': str(base / 'settings')}))
        self.enterContext(patch.object(mcp.secrets, 'token_hex', side_effect=['a' * 64, 'b' * 64, 'c' * 64]))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.source = self.root / 'file.py'
        self.source.write_bytes(b'old\n')
        (self.root / 'static.py').write_bytes(b'fixed\n')
        (self.root / 'private.py').write_bytes(b'unselected\n')

    def start(self, profile='read-only', task='first', session='one', **opts):
        with patch('builtins.input', side_effect=['1', 'y']):
            handler, key = mcp.open_task(self.root, ['file.py', 'static.py'], task=task, session=session,
                                         recipient='dot-local', profile=profile, **opts)
        self.addCleanup(handler.close)
        return handler, 'Bearer ' + key, task, session

    def call(self, access, tool='read_file', **args):
        handler, *credentials = access
        return handler.request(*credentials, 'tools/call', {'name': tool, 'arguments': args})['content'][0]['text']

    def tools(self, access):
        handler, *credentials = access
        result = handler.request(*credentials, 'tools/list', {})
        return [v['name'] for v in result['tools']]

    def test_existing_read_only_mcp_uses_only_snapshot(self):
        source = {'file.py': 'snapshot'}
        self.assertEqual(review.invoke('read_file', review.arguments('read_file', {'path': 'file.py'}),
                                       source)['content'], 'snapshot')
        for path in ('../file.py', 'private.py'):
            with self.assertRaises(ValueError):
                review.invoke('read_file', review.arguments('read_file', {'path': path}), source)
        self.assertFalse({'exec_command', 'apply_patch'} & review.TOOL_SCHEMAS.keys())

    def test_request_authentication_and_revocation(self):
        calls = []
        access = self.start('autopilot', checks={'unit': lambda files: not calls.append(files)})
        handler, key, task, session = access
        for auth in (None, '', key[7:], 'Bearer ' + 'c' * 64, key + '\n', [key, key]):
            with self.assertRaises(Refused):
                self.call((handler, auth, task, session), 'run_check', operation_id='act', check='unit')
        self.assertFalse(calls)
        self.assertEqual(self.call(access, 'run_check', operation_id='act', check='unit'), 'passed')
        self.assertEqual(self.call(access, path='file.py'), 'old\n')
        handler.revoke()
        with self.assertRaises(Refused):
            self.tools(access)
        with self.assertRaises(Refused):
            self.call(access, 'run_check', operation_id='act2', check='unit')
        self.assertEqual(len(calls), 1)
        self.assertNotIn(key[7:], self.output.getvalue())

    def test_default_and_review_bounds(self):
        access = self.start()
        self.assertEqual(self.tools(access), ['read_file'])
        for name in ('run_check', 'exec_command', 'apply_patch', 'propose_patch', 'other'):
            with self.assertRaises(Refused):
                self.call(access, name, path='file.py', content='new')
        reviewer = self.start('review')
        self.assertIn('propose_patch', self.tools(reviewer))
        delta = self.call(reviewer, 'propose_patch', path='file.py', content='new\n')
        self.assertIn('+new\n', delta)
        self.assertEqual(self.call(reviewer, path='file.py'), 'old\n')
        with self.assertRaises(Refused):
            self.call(reviewer, 'apply_patch', path='file.py', content='new', operation_id='one')
        self.assertEqual(reviewer[0].close(export=True), b'')
        for profile, opts in [('fix', {}), ('review', {'editable': ['file.py']}),
                              ('edit', {'checks': {'unit': lambda _: True}}),
                              ('edit', {'editable': ['private.py']})]:
            with self.assertRaises(Refused):
                self.start(profile, **opts)

    def test_edit_scope_isolation_and_export(self):
        access = self.start('edit', editable=['file.py'])
        self.assertEqual(self.tools(access), ['read_file', 'apply_patch'])
        for path in ('../file.py', 'a/../file.py', '/file.py', 'private.py', 'static.py'):
            with self.assertRaises(Refused):
                self.call(access, 'apply_patch', path=path, content='new', operation_id='one')
        with self.assertRaises(Refused):
            self.call(access, 'run_check', check='unit', operation_id='one')
        self.call(access, 'apply_patch', path='file.py', content='new', operation_id='one')
        self.assertEqual(self.call(access, path='file.py'), 'new')
        self.assertEqual(self.source.read_bytes(), b'old\n')
        access[0].revoke()
        delta = access[0].close(export=True)
        self.assertIn(b'+new\n', delta)
        self.assertNotIn(b'fixed', delta)
        # Git metadata validation only; never apply to a project.
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            env = {'PATH': os.defpath, 'HOME': folder, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_ALLOW_PROTOCOL': '',
                   'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CEILING_DIRECTORIES': str(ROOT)}
            result = subprocess.run(['git', 'apply', '--numstat', '-z', '-'], cwd=folder, env=env,
                                    input=delta, check=True, capture_output=True, timeout=5)
            self.assertEqual(result.stdout, b'1\t1\tfile.py\0')
        self.assertFalse(access[0]._copy)
        self.assertFalse(access[0]._original)
        with self.assertRaises(Refused):
            self.call(access, path='file.py')

    def test_filesystem_not_reopened(self):
        access = self.start('edit', editable=['file.py'])
        self.source.unlink()
        self.source.symlink_to(self.root / 'private.py')
        with self.assertRaises(Refused):
            self.start()
        self.assertEqual(self.call(access, path='file.py'), 'old\n')
        for path in ('private.py', '../file.py', str(self.source)):
            with self.assertRaises(Refused):
                self.call(access, path=path)
        self.call(access, 'apply_patch', path='file.py', content='new', operation_id='one')
        self.assertEqual(self.source.read_bytes(), b'unselected\n')

    def test_parallel_tasks_do_not_share_files_results_or_grants(self):
        first = self.start('edit', editable=['file.py'])
        self.source.write_bytes(b'second')
        second = self.start(task='second', session='two')
        for i in (1, 2, 3):
            wrong = list(first)
            wrong[i] = second[i]
            with self.assertRaises(Refused):
                self.call(wrong, path='file.py')
        with ThreadPoolExecutor(2) as pool:
            edit = pool.submit(self.call, first, 'apply_patch', path='file.py', content='first', operation_id='edit')
            read = pool.submit(self.call, second, path='file.py')
            self.assertEqual(read.result(), 'second')
            edit.result()
        self.assertEqual(self.call(first, path='file.py'), 'first')
        self.assertEqual(second[0].close(export=True), b'')
        self.assertIn(b'+first', first[0].close(export=True))

    def test_idempotency_and_check_allowlist(self):
        calls = []
        def unit(files):
            calls.append(files)
            return True
        def broken(_):
            raise TimeoutError('no diagnostic echo')
        access = self.start('autopilot', editable=['file.py'], checks={'unit': unit, 'broken': broken})
        for args in ({'check': 'unit'}, {'check': 'unit', 'operation_id': 'x', 'cmd': 'test'},
                     {'check': 'unknown', 'operation_id': 'x'}):
            with self.assertRaises(Refused):
                self.call(access, 'run_check', **args)
        self.assertEqual(calls, [])
        def run():
            try:
                return self.call(access, 'run_check', check='unit', operation_id='x')
            except Refused:
                return 'denied'
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual([future.result() for future in [pool.submit(run), pool.submit(run)]],
                                  ['passed', 'denied'])
        self.assertEqual(len(calls), 1)
        self.assertEqual({name for name, _, _ in calls[0]}, {'file.py', 'static.py'})
        with self.assertRaises(Refused):
            self.call(access, 'apply_patch', path='file.py', content='new', operation_id='x')
        self.call(access, 'apply_patch', path='file.py', content='new', operation_id='y')
        with self.assertRaises(Refused):
            self.call(access, 'apply_patch', path='file.py', content='different', operation_id='y')
        self.assertEqual(self.call(access, path='file.py'), 'new')
        with self.assertRaises(Refused) as err:
            self.call(access, 'run_check', check='broken', operation_id='z')
        self.assertNotIn('diagnostic', str(err.exception))
        with self.assertRaises(Refused):
            self.call(access, 'run_check', check='unit', operation_id='z')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.call(access, 'run_check', check='unit', operation_id='other'), 'passed')
        self.assertEqual(calls[-1][0][1], b'new')

    def test_secret_patch_and_resource_limits(self):
        access = self.start('edit', editable=['file.py'])
        for value in ('ghp_' + 'Z' * 36, 'x' * 65537, 'x\x00'):
            with self.assertRaises(Refused) as err:
                self.call(access, 'apply_patch', path='file.py', content=value, operation_id='x')
            self.assertNotIn(value, str(err.exception))
        with patch.object(mcp, '_MAX_ACTIONS', 0), self.assertRaises(Refused):
            self.call(access, 'apply_patch', path='file.py', content='new', operation_id='x')
        self.assertEqual(self.call(access, path='file.py'), 'old\n')
        self.assertEqual(access[0].close(export=True), b'')


if __name__ == '__main__':
    unittest.main()
