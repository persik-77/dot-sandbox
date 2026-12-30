import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from sandbox import overlay_check

SOURCE = 'sample/module.py'
BASE = b'def value():\n    return 1\n'


class OverlayCheck(unittest.TestCase):
    def setUp(self):
        self.base = BASE
        lines = self.base.decode('utf-8').splitlines()
        self.first, self.second = lines[:2]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.target = self.root / 'target'
        (self.target / 'sample').mkdir(parents=True)
        self.file = self.target / SOURCE
        self.file.write_bytes(self.base)
        self.patch = self.root / 'wiring.patch'
        changed = self.first + '  # overlay test'
        patch_text = (
            f'diff --git a/{SOURCE} b/{SOURCE}\n'
            f'--- a/{SOURCE}\n+++ b/{SOURCE}\n'
            f'@@ -1,2 +1,2 @@ test_overlay_hunk\n-{self.first}\n+{changed}\n {self.second}\n'
        )
        self.patch.write_bytes(patch_text.encode('utf-8'))
        manifest = self.root / 'wiring-manifest.txt'
        manifest.write_text(f'{hashlib.sha256(self.base).hexdigest()}  {SOURCE}\n', encoding='utf-8')
        self.manifest = manifest

    def _hash_tree(self):
        return {str(path.relative_to(self.target)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.target.rglob('*')) if path.is_file()}

    def _run(self):
        before = self._hash_tree()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = overlay_check.main(['--target', str(self.target), '--patch', str(self.patch),
                                       '--manifest', str(self.manifest), '--json'])
        self.assertEqual(self._hash_tree(), before, 'overlay check changed the target')
        return code, json.loads(output.getvalue())

    def test_base_target_patch_applies(self):
        code, result = self._run()
        self.assertEqual(code, 0)
        file = result['files'][0]
        self.assertTrue(file['base_hash_match'])
        self.assertEqual(file['whole_file'], 'applies')
        self.assertEqual(file['hunks'][0]['status'], 'applies')
        self.assertEqual(file['hunks'][0]['context'], 'test_overlay_hunk')

    def test_unrelated_earlier_edit_applies_with_offset(self):
        self.file.write_bytes(b'# unrelated earlier edit\n' + self.base)
        code, result = self._run()
        # Git rejects a line-one hunk after a prefix insertion; retain the relocation hint.
        self.assertEqual(code, int(subprocess.run(['git', 'apply', '--check', str(self.patch)],
                         cwd=self.target, capture_output=True).returncode != 0))
        self.assertFalse(result['files'][0]['base_hash_match'])
        self.assertEqual(result['files'][0]['hunks'][0]['status'], 'applies_with_offset')

    def test_crlf_nested_and_repeat(self):
        self.file.write_bytes(self.base.replace(b'\n', b'\r\n'))
        lines = self.patch.read_bytes().splitlines(True)
        self.patch.write_bytes(b''.join(lines[:4] + [v.replace(b'\n', b'\r\n') for v in lines[4:]]))
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        self.assertEqual(self._run()[0], 0)
        self.file.write_bytes(self.file.read_bytes().replace(b'():', b'():  # overlay test'))
        code, result = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(result['files'][0]['whole_file'], 'conflict')

    def test_hunk_conflict_is_named(self):
        self.file.write_bytes(self.base.replace(self.first.encode(), b'# changed hunk line', 1))
        code, result = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(result['files'][0]['hunks'][0]['context'], 'test_overlay_hunk')
        self.assertEqual(result['files'][0]['hunks'][0]['status'], 'conflict')

    def test_deleted_target_is_file_missing(self):
        self.file.unlink()
        code, result = self._run()
        self.assertEqual(code, 1)
        self.assertIsNone(result['files'][0]['target_sha256'])
        self.assertEqual(result['files'][0]['hunks'][0]['status'], 'file_missing')

    def test_git_apply_receives_lf_patch_as_bytes(self):
        inputs = []

        def run(command, *, cwd, input, capture_output):
            self.assertIsInstance(input, bytes)
            self.assertNotIn(b'\r\n', input)
            self.assertIn(b'\n', input)
            inputs.append(input)
            return subprocess.CompletedProcess(command, 0, b'\xff', b'\xfe')

        with mock.patch.object(overlay_check.subprocess, 'run', side_effect=run):
            code, result = self._run()

        self.assertEqual(code, 0)
        self.assertEqual(result['files'][0]['hunks'][0]['status'], 'applies')
        self.assertEqual(len(inputs), 3)


if __name__ == '__main__':
    unittest.main()