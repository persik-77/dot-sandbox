"""Offline package contract tests. No signing, Git mutations or installations."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import release_pack as pack
import updater


class ReleasePack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # The pre-commit test workspace has no accessible Git metadata. Model the
        # object interface with the actual candidate files; CI also packs a real SHA.
        self.rev = 'a' * 40
        self.files = {name: (ROOT / name).read_bytes() for name in pack.FILES}
        self.files['NOTICE'] += b'\ncommit-only marker\n'
        self.files['.env'] = self.files['build/local.py'] = b'not packaged'
        self.modes = {name: '100755' for name in ('dot', 'dot-sandbox', 'run.sh')}
        self.kind = b'commit\n'
        mock = patch.object(pack, 'git', self.git)
        mock.start()
        self.addCleanup(mock.stop)

    def git(self, *args):
        if args == ('cat-file', '-t', self.rev):
            return self.kind
        if args[:2] == ('cat-file', 'blob'):
            return self.files[args[2]]
        self.assertEqual(args[:4], ('ls-tree', '-rz', self.rev, '--'))
        return b''.join(f'{self.modes.get(n, "100644")} blob {n}\t{n}\0'.encode()
                        for n in self.files if n in args[4:])

    def test_exact_reproducible_updater_tree(self):
        first, second = self.root / 'one', self.root / 'two'
        pack.build(self.rev, first)
        self.files = dict(reversed(list(self.files.items())))
        pack.build(self.rev, second)
        self.assertEqual({p.name: p.read_bytes() for p in first.iterdir()},
                         {p.name: p.read_bytes() for p in second.iterdir()})
        self.assertEqual(sorted(p.name for p in first.iterdir()),
                         ['dot-sandbox-linux-amd64.zip', 'dot-sandbox-linux-arm64.zip', 'manifest.json'])
        self.assertTrue({'security071.py','security071_mcp.py'} <= pack.FILES)
        hashes = {}
        for arch in ('amd64', 'arm64'):
            path = first / f'dot-sandbox-linux-{arch}.zip'
            data = path.read_bytes()
            hashes[arch] = hashlib.sha256(data).hexdigest()
            with zipfile.ZipFile(path) as z:
                self.assertEqual(z.namelist(), sorted(pack.FILES))
                self.assertEqual(z.read('NOTICE'), self.files['NOTICE'])
                self.assertNotIn('.env', z.namelist())
                self.assertNotIn('build/local.py', z.namelist())
                for info in z.infolist():
                    self.assertEqual(info.external_attr >> 16, int(self.modes.get(info.filename, '100644'), 8))
            dest = self.root / arch
            dest.mkdir()
            updater.extract(data, dest)
            updater.validate_tree(dest)
            self.assertTrue((dest / 'dot-sandbox').stat().st_mode & 0o100)
        self.assertEqual(hashes['amd64'], hashes['arm64'])
        self.assertEqual(json.loads((first / 'manifest.json').read_bytes()),
                         dict(version='0.7.1', revision=self.rev, settings_schema=1, sha256=hashes))
        self.assertEqual((ROOT/'VERSION').read_text().strip(), pack.VERSION)
        self.assertIn(b'Dot Sandbox 0.7.1\'', self.files['dot.py'])

    def test_reject_missing_or_linked_input(self):
        for mode in ('120000', '160000'):
            self.modes['dot'] = mode
            with self.assertRaises(ValueError):
                pack.archive(self.rev)
        del self.files['dot']
        with self.assertRaisesRegex(ValueError, 'Missing'):
            pack.archive(self.rev)

    def test_reject_ref_tree_version_and_stale_directory(self):
        with self.assertRaises(ValueError):
            pack.archive('HEAD')
        self.kind = b'tree\n'
        with self.assertRaises(ValueError):
            pack.archive(self.rev)
        self.kind = b'commit\n'
        with self.assertRaises(FileExistsError):
            pack.build(self.rev, self.root)
        self.files['dot.py'] = b''
        with self.assertRaisesRegex(ValueError, 'version'):
            pack.archive(self.rev)
