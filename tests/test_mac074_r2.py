"""Regressions for real Hermes preset launch and oversized tool maps."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'provider061'))

import manage
import server


class PresetLaunch(unittest.TestCase):
    def test_hermes_preset_clears_unset_effort(self):
        self.assertEqual(
            manage.hermes_args(['chat', '--provider', 'custom:dot-local', '-m', 'astra-6.2-ultra']),
            ['chat', '--provider', 'custom:dot-local', '-m', 'astra-6.2-ultra', '--reasoning', 'none'],
        )

    def test_explicit_reasoning_is_preserved(self):
        args = ['chat', '-m', 'astra-6.2-ultra', '--reasoning', 'high']
        self.assertEqual(manage.hermes_args(args), args)

    def test_thinking_model_is_not_rewritten(self):
        args = ['chat', '--provider', 'custom:dot-thinking', '-m', 'gpt-6.2-astra']
        self.assertEqual(manage.hermes_args(args), args)

    def test_preset_conflict_still_rejected(self):
        with self.assertRaises(ValueError):
            server.prepare({'model': 'astra-6.2-ultra', 'reasoning_effort': 'medium',
                            'messages': [{'role': 'user', 'content': 'hello'}]})

    def test_hermes_wire_none_preserves_only_fixed_preset(self):
        wire = {'model': 'astra-6.2-ultra', 'reasoning_effort': 'none',
                'stream': True, 'stream_options': {'include_usage': True},
                'messages': [{'role': 'user', 'content': 'hello'}]}
        self.assertEqual(server.prepare(wire)[4], 'ultra')
        for override in ({'model': 'gpt-6.2-astra'}, {'reasoning_effort': 'max'},
                         {'reasoning': {'effort': 'medium'}}, {'reasoning': {'effort': 'none'}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                server.prepare({**wire, **override})
        with self.assertRaises(ValueError):
            server.prepare(wire, hermes=True)

    def test_omitted_effort_uses_preset(self):
        parts = server.prepare({'model': 'astra-6.2-ultra',
                                'messages': [{'role': 'user', 'content': 'hello'}]})
        self.assertEqual(parts[4], 'ultra')


class FreshHomePath(unittest.TestCase):
    def test_missing_parents_canonicalize_for_first_run(self):
        sys.path.insert(0, str(ROOT))
        from darwin074.paths import canonical
        root = Path(tempfile.mkdtemp(prefix='mac074-r2-home-', dir='/tmp'))
        target = root / 'Library' / 'Application Support' / 'Dot Provider'
        resolved = canonical(target)
        self.assertEqual(resolved, target.resolve())
        self.assertFalse(target.exists())


class FreshHomeChrome(unittest.TestCase):
    def test_darwin_launch_uses_system_keychain_and_keeps_sandbox(self):
        source = (ROOT / 'provider061/transport.py').read_text()
        self.assertNotIn("--use-mock-keychain", source)
        self.assertNotIn('--no-sandbox', source)


@unittest.skipUnless(sys.platform == 'darwin', 'Darwin owned restart')
class OwnedRestart(unittest.TestCase):
    def test_owned_darwin_restart_keeps_boundary_external_still_explicit(self):
        import asyncio
        from types import SimpleNamespace
        sys.path.insert(0, str(ROOT))
        import binding071
        async def run(driver):
            with tempfile.TemporaryDirectory() as name:
                root = Path(name)
                marker = root / 'existing-boundary'
                marker.write_bytes(b'a' * 64)
                marker.chmod(0o600)
                await binding071.discover(driver, root, timeout=0.2)
        owned = SimpleNamespace(chrome=object(), attach_path=None, context=SimpleNamespace(pages=[]))
        with self.assertRaises(RuntimeError):
            asyncio.run(run(owned))
        external = SimpleNamespace(chrome=None, attach_path=None, context=SimpleNamespace(pages=[]))
        with self.assertRaises(ValueError):
            asyncio.run(run(external))


@unittest.skipUnless(sys.platform == 'darwin' and __import__('os').getenv('DOT_INTERACTIVE_KEYCHAIN_QA') == '1',
                     'requires disposable interactive macOS keychain')
class DisposableKeychain(unittest.TestCase):
    def test_missing_home_gets_login_keychain_only(self):
        import subprocess
        sys.path.insert(0, str(ROOT))
        from darwin074.keychain import ensure_login
        before = subprocess.check_output(['security', 'default-keychain'], text=True)
        root = Path(tempfile.mkdtemp(prefix='mac074-kc-', dir='/tmp'))
        created = ensure_login(root)
        self.assertEqual(created, root / 'Library' / 'Keychains' / 'login.keychain-db')
        self.assertTrue(created.is_file())
        self.assertFalse(created.is_symlink())
        tool = '/usr/bin/security'
        subprocess.run([tool, 'add-generic-password', '-a', 'fixture', '-s', 'test074', '-w', 'synthetic', str(created)], check=True)
        subprocess.run([tool, 'lock-keychain', str(created)], check=True)
        again = ensure_login(root)
        self.assertEqual(subprocess.check_output([tool, 'find-generic-password', '-a', 'fixture', '-s', 'test074', '-w', str(again)]).strip(), b'synthetic')
        self.assertEqual(again, created)
        after = subprocess.check_output(['security', 'default-keychain'], text=True)
        self.assertEqual(before, after)


class DarwinInstaller(unittest.TestCase):
    def test_installer_prefers_python_with_pinned_wheels(self):
        script = (ROOT / 'install074.sh').read_text()
        self.assertIn('python3.14 python3.13 python3.12 python3.11 python3', script)
        self.assertIn('(3, 14)', script)
        self.assertIn('--require-hashes -r "$here/provider061/runtime.lock"', script)
        lock = (ROOT / 'provider061/runtime.lock').read_text().lower()
        self.assertIn('PyYAML==6.0.3'.lower(), lock)
        self.assertRegex(lock, r'(?m)^pyyaml==6\.0\.3 .*\n +--hash=sha256:[a-f0-9]{64}')


class ToolPromptBudget(unittest.TestCase):
    def test_long_tool_descriptions_fit_and_keep_schema(self):
        tools = [{
            'type': 'function',
            'function': {
                'name': 'read_file',
                'description': 'D' * 25000,
                'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']},
            },
        }, {
            'type': 'function',
            'function': {
                'name': 'search_files',
                'description': 'S' * 25000,
                'parameters': {'type': 'object', 'properties': {'pattern': {'type': 'string'}}, 'required': ['pattern']},
            },
        }]
        body = {'model': 'astra-6.2-ultra', 'messages': [{'role': 'user', 'content': 'read the note'}], 'tools': tools}
        parts = server.prepare(body)
        prompt, _, _ = server.prompt(body, parts, 'abcd', None)
        self.assertLessEqual(len(prompt), 45000)
        self.assertIn('read_file', prompt)
        self.assertIn('"path"', prompt)
        self.assertNotIn('D' * 100, prompt)
        self.assertEqual(parts[1]['read_file']['description'], 'D' * 25000)


if __name__ == '__main__':
    unittest.main()
