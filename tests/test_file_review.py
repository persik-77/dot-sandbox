"""Synthetic local consent and policy fixtures. No project configuration or network."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import policy
from host_setup import file_review as security


MARK = b'Z' * 36
BOT = b'123456789:' + MARK


class Policy(unittest.TestCase):
    def test_synthetic_signatures_and_redacted_diagnostics(self):
        samples = [BOT, b'ghp_' + MARK, b'github_pat_' + MARK, b'sk-proj-' + MARK,
                   b'AKIA' + MARK[:16], b'ya29.' + MARK, b'Bearer ' + MARK,
                   b'export API_KEY=' + MARK, b'"oauth_token": "' + MARK + b'"',
                   b'password=' + MARK, b'const password = "' + MARK + b'!";',
                   b'Cookie: sid=' + MARK, b'Set-Cookie: x=' + MARK + b'; HttpOnly',
                   b'cookies = {"id":"' + MARK + b'"}', b'postgres://x:' + MARK + b'@host.invalid/db',
                   b'redis://:' + MARK + b'@host.invalid', b'-----BEGIN OPENSSH PRIVATE KEY-----\n' + MARK,
                   b'1' + MARK * 10, b'session_string="' + MARK + b'"', b'StringSession("' + MARK + b'")',
                   b'wallet_private_key="' + MARK + b'"', b'0x' + b'a' * 64, b'K' + b'Z' * 51,
                   b'seed phrase: ' + b'sample ' * 12, b' '.join([b'example'] * 24)]
        for i, sample in enumerate(samples):
            with self.subTest(case=i):
                content = b'ordinary\n' + sample + b'\n'
                self.assertEqual(policy.findings(content)[0][0], 2)
                with self.assertRaisesRegex(ValueError, 'main.py.*:2') as error:
                    policy.scan(content, path='main.py')
                self.assertNotIn(MARK.decode(), str(error.exception))
                self.assertNotIn(sample.decode(), str(error.exception))

    def test_normal_code(self):
        for text in [b'password = os.getenv("PASSWORD")', b'BOT_TOKEN = os.environ["BOT_TOKEN"]',
                     b'api_key = "${KEY}"', b'def login(password: str, token=None): pass',
                     b'curl https://example.invalid/path', b'cookie = request.cookies.get("sid")',
                     b'print("seed phrase")', b'from telethon.sessions import StringSession',
                     b'wallet_key = None', b'client_secret = get_secret()', b'apiKey: process.env.API_KEY']:
            with self.subTest(case=text):
                self.assertIsNone(policy.scan(text))

    def test_unsupported_and_failed_check(self):
        for raw in (b'a\x00b', b'\xff', b'\x01\x02', None):
            with self.assertRaises(ValueError):
                policy.scan(raw)
        with patch.object(policy, '_RULES', []), self.assertRaises(ValueError):
            policy.scan(b'ok')
        with patch.object(policy, 'MAX_FILE', 1), self.assertRaises(ValueError):
            policy.scan(b'ab')

    def test_patch_paths_and_both_sides(self):
        header = b'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n'
        policy.patch_scan(header + b'-one\n+two\n')
        for raw in (header + b'-' + BOT, header + b'+Cookie: sid=' + MARK,
                    header + b' API_KEY="' + MARK + b'"', header.replace(b'a.py', b'.env.test'),
                    header.replace(b'a.py', b'folder/x.session'), b'GIT binary patch\nliteral 4\n',
                    b'--- a/file\n+++ b/../file\n', b'diff --git a/a.py b/b.py\n'):
            with self.assertRaises(ValueError) as error:
                policy.patch_scan(raw)
            self.assertNotIn(MARK.decode(), str(error.exception))

    def test_workspace_paths_and_contents(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            base = Path(folder)
            (base / 'main.py').write_bytes(b'print(1)')
            policy.workspace(base)
            for i, name in enumerate(('.config', 'api.session-wal', 'id_rsa', 'x.token', 'other.txt')):
                tree = base / str(i)
                tree.mkdir()
                (tree / name).write_bytes(BOT if name == 'other.txt' else b'ordinary')
                with self.assertRaises(ValueError):
                    policy.workspace(tree)

    def test_synthetic_git_object_inventory_without_commit(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            base = Path(folder)
            env = {'PATH': os.defpath, 'HOME': folder, 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ALLOW_PROTOCOL': ''}
            def git(*args):
                subprocess.run(['git', *args], cwd=base, env=env, capture_output=True, check=True, timeout=5)
            git('init', '--quiet', '--template=')
            main = base / 'main.py'
            main.write_bytes(b'clean')
            git('add', 'main.py')
            git('write-tree')
            policy.workspace(base)
            main.write_bytes(BOT)
            git('add', 'main.py')
            main.write_bytes(b'clean')
            with self.assertRaisesRegex(ValueError, 'Git blob'):
                policy.workspace(base)
        for member in (b'100644 .private', b'120000 link', b'100644 test.session'):
            with self.assertRaises(ValueError):
                policy._scan_tree(member + b'\x00' + b'A' * 20, 20)


class Selection(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.root = self.base / 'source'
        self.root.mkdir()
        self.home = self.base / 'state'
        self.enterContext(patch.dict(os.environ, {'DOT_HOME': str(self.home)}))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.main = self.root / 'main.py'
        self.main.write_bytes(b'print(1)\n')
        self.bad = self.root / 'bad.txt'
        self.bad.write_bytes(BOT + b'\nCookie: sid=' + MARK)

    def ask(self, answers, names=('main.py', 'bad.txt'), **kw):
        with patch('builtins.input', side_effect=answers) as prompt:
            value = security.review(self.root, names, **kw)
        self.assertIn('Share', prompt.call_args.args[0])
        return value

    def test_full_exclusion_count_and_rescan(self):
        originals = self.bad.read_bytes()
        names = ['main.py', 'bad.txt']
        for i in range(22):
            name = f'{i}.py'
            (self.root / name).write_bytes(BOT if i == 0 else b'a')
            names.append(name)
        names.extend(f'.private/{i}' for i in range(18))
        with patch.object(policy, 'findings', wraps=policy.findings) as scan:
            result = self.ask(['2', '3', '2', '3', '1', '1', 'n', 'y'], names)
            self.assertGreaterEqual(sum(c.args[0] == b'print(1)\n' for c in scan.call_args_list), 2)
        self.assertIs(type(result), tuple)
        self.assertEqual(len(result), 22)
        self.assertEqual(self.bad.read_bytes(), originals)
        log = self.log.getvalue()
        for label in ('24 files selected · 18 excluded · 2 flagged', 'Final selection: 30 bytes',
                      "'bad.txt':1", "'bad.txt':2", 'masked', 'print(1)'):
            self.assertIn(label, log)
        self.assertNotIn(MARK.decode(), log)

    def test_required_empty_cancel_eof(self):
        for answers, files, required in [(['1'], ['bad.txt'], []), (['1'], ['main.py', 'bad.txt'], ['bad.txt']),
                                        (['5'], ['main.py'], []), (['1', ''], ['main.py'], []),
                                        (['1', 'y', 'n'], ['main.py', 'bad.txt'], []),
                                        (['1', EOFError()], ['main.py'], []), ([], ['main.py'], ['missing'])]:
            with self.assertRaises(security.Refused):
                self.ask(answers, files, required=required)
        self.assertFalse(self.home.exists())

    def test_persistence_manual_changes_and_new_detection(self):
        self.assertEqual(self.ask(['1', 'y', 'y']), ('main.py',))
        file, = self.home.rglob('*.json')
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        stored = json.loads(file.read_bytes())
        self.assertEqual(len(stored), 1)
        self.assertNotIn('bad.txt', str(stored))
        self.assertNotIn(MARK.decode(), str(stored))
        self.bad.write_bytes(b'fixed')
        self.assertEqual(self.ask(['1', 'y']), ('main.py',))
        self.assertEqual(self.ask(['4', 'reset', '1', 'y']), ('main.py', 'bad.txt'))
        self.assertEqual(self.ask(['4', '1', '1', 'y', 'y']), ('bad.txt',))
        other = self.base / 'other'
        other.mkdir()
        (other / 'main.py').write_bytes(b'clean')
        with patch('builtins.input', side_effect=['1', 'y']):
            self.assertEqual(security.review(other, ['main.py']), ('main.py',))
        security.forget_exclusions(self.root)
        self.main.write_bytes(BOT)
        self.assertEqual(self.ask(['1', 'n', 'y']), ('bad.txt',))

    def test_path_controls_and_sensitive_filename(self):
        for name in ['../main.py', 'a//b', './main.py', '/main.py', 'x\\y', 'a\n', 'a\x1b', 'a/../b',
                     '.env.example', 'foo/.config/private', 'one.session/file', 'TASK.md', 'output/x']:
            with self.assertRaises(security.Refused):
                self.ask([], [name])
        self.assertEqual(self.ask(['3', '', '1', 'y'], ['ghp_' + MARK.decode(), 'main.py']), ('main.py',))
        self.assertNotIn(MARK.decode(), self.log.getvalue())

    def test_bad_local_state_does_not_restore_access(self):
        self.ask(['1', 'y', 'y'])
        record, = self.home.rglob('*.json')
        record.chmod(0o644)
        with self.assertRaises(security.Refused):
            self.ask(['1', 'y'])

    def test_fresh_consent_for_different_recipient_and_rights(self):
        with patch('builtins.input', side_effect=['1', 'y', '1', 'n', '1', 'n']) as prompt:
            first = security.review_snapshot(self.root, ['main.py'], recipient='client-a')
            self.assertEqual((first.recipient, first.profile), ('client-a', 'read-only'))
            for opts in ({'recipient': 'client-b'}, {'recipient': 'client-a', 'profile': 'edit',
                                                     'editable': ['main.py']}):
                with self.assertRaises(security.Refused):
                    security.review_snapshot(self.root, ['main.py'], **opts)
            self.assertEqual(sum('Share ' in c.args[0] for c in prompt.call_args_list), 3)
        self.assertIn('editable copy', self.log.getvalue())

    def test_no_links_fifos_or_unreadable_files(self):
        outside = self.base / 'outside'
        outside.write_bytes(b'not selected')
        (self.root / 'link').symlink_to(outside)
        (self.root / 'parent').symlink_to(self.base)
        os.link(outside, self.root / 'hard')
        os.mkfifo(self.root / 'pipe')
        (self.root / 'binary').write_bytes(b'\xff')
        for name in ('link', 'parent/outside', 'hard', 'pipe', 'missing', 'binary'):
            with self.assertRaises(security.Refused):
                self.ask(['1', 'y'], [name])
        with patch.object(policy, 'findings', side_effect=RuntimeError(MARK.decode())):
            with self.assertRaises(security.Refused) as err:
                self.ask(['1', 'y'], ['main.py'])
        self.assertNotIn(MARK.decode(), str(err.exception) + self.log.getvalue())

    def test_replaced_at_confirmation_and_pinned_bytes(self):
        def swap(prompt):
            if 'Share' in prompt:
                other = self.root / 'new.py'
                other.write_bytes(self.main.read_bytes())
                other.replace(self.main)
                return 'y'
            return '1'
        with self.assertRaises(security.Refused):
            self.ask(swap, ['main.py'])
        with patch('builtins.input', side_effect=['1', 'y']):
            snapshot = security.review_snapshot(self.root, ['main.py'])
        self.main.write_bytes(BOT)
        self.assertEqual(snapshot.files[0][1], b'print(1)\n')
        self.assertNotIn('print', repr(snapshot))
        with patch('builtins.input', side_effect=['1', 'y']):
            pinned = security.review_blobs(self.root, [(Path('main.py'), b'committed', True)])
        self.assertEqual(pinned.files, (('main.py', b'committed', True),))

    def test_change_during_menu_and_patch_preflight(self):
        def change(_):
            self.main.write_bytes(BOT)
            return '1'
        with self.assertRaises(security.Refused):
            self.ask(change, ['main.py'])
        (self.root / 'change.patch').write_bytes(b'--- a/.env\n+++ b/.env\n')
        with self.assertRaises(security.Refused):
            self.ask(['1', 'y'], ['change.patch'])


if __name__ == '__main__':
    unittest.main()
