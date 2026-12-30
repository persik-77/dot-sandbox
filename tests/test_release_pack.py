"""Offline Core contract. Only disposable fixtures; no Git mutations."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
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

    def test_version_in_runtime_and_release_metadata(self):
        version = (ROOT / 'VERSION').read_text().strip()
        self.assertEqual(version, '0.14.2')
        self.assertIn('ARG DOT_VERSION=' + version, self.files['Dockerfile'].decode().splitlines())
        self.assertIn('DOT SANDBOX ' + version + ' ', self.files['dashboard.py'].decode())
        workflow = (ROOT / '.github/workflows/release-restore.yml').read_text()
        self.assertIn("branches: ['release/v" + version + "']", workflow)
        self.assertIn("VERSION: '" + version + "'", workflow)

    def test_exact_reproducible_updater_tree(self):
        first, second = self.root / 'one', self.root / 'two'
        pack.build(self.rev, first)
        self.files = dict(reversed(list(self.files.items())))
        pack.build(self.rev, second)
        self.assertEqual({p.name: p.read_bytes() for p in first.iterdir()},
                         {p.name: p.read_bytes() for p in second.iterdir()})
        self.assertEqual(sorted(p.name for p in first.iterdir()),
                         ['dot-sandbox-linux-amd64.zip', 'dot-sandbox-linux-arm64.zip', 'manifest.json'])
        # Both security implementations must be inside the legacy digest, not
        # two extra paths that the installed updater cannot accept or verify.
        self.assertEqual(len(updater.core_files()), 49)
        self.assertEqual(pack.FILES, updater.core_files() | {'install.sh'})
        self.assertTrue({'connect_guide.py','integrations.py'} <= updater.core_files())
        self.assertIn(b'def review_blobs(', self.files['connect_guide.py'])
        self.assertIn(b'def open_task(', self.files['integrations.py'])
        hashes = {}
        for arch in ('amd64', 'arm64'):
            path = first / f'dot-sandbox-linux-{arch}.zip'
            data = path.read_bytes()
            hashes[arch] = hashlib.sha256(data).hexdigest()
            with zipfile.ZipFile(path) as z:
                self.assertEqual(z.namelist(), sorted((pack.FILES - {'cli.py'}) | {'cli040.py'}))
                self.assertEqual(z.read('cli040.py'), self.files['cli.py'])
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
                         dict(version='0.14.2', revision=self.rev, settings_schema=1, sha256=hashes))
        self.assertEqual((ROOT/'VERSION').read_text().strip(), pack.VERSION)
        self.assertIn(b'Dot Sandbox 0.14.2\'', self.files['dot.py'])

    def test_previous_launcher_update_and_recovery(self):
        # HEAD^ of the 0.7.1 candidate, pinned so a later commit cannot silently
        # test the new updater against itself. Do not copy any ambient files.
        rev = 'a0693ec337d342c3f06677635c66c9d0296bb7a3'
        old, release = self.root/'old', self.root/'release'
        old.mkdir()
        env = dict(PATH=os.environ['PATH'], HOME=str(self.root), DOT_HOME=str(self.root/'home'),
                   GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
        for name in sorted(updater.core_files() - {'host_setup/file_review.py','host_setup/mcp_task.py'}):
            if name == 'cli.py':
                name = 'cli040.py'
            path = old/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(['git','--no-replace-objects','show',rev+':'+name],
                                                     cwd=ROOT, env=env))
        pack.build(self.rev, release)
        # Only the public half and signature land on disk. Exercise the actual
        # signature check and manifest/archive digest, not a patched verifier.
        def openssl(*args, data=None):
            return subprocess.check_output(['openssl',*args], input=data, cwd=release, env=env, timeout=15)
        fixture = openssl('genrsa','2048')
        (release/'fixture.pub').write_bytes(openssl('pkey','-pubout',data=fixture))
        (release/'manifest.sig').write_bytes(openssl('dgst','-sha256','-sign','/dev/stdin','manifest.json',data=fixture))
        del fixture
        def run(*args, ok=True):
            p = subprocess.run([sys.executable,'-IB',*args],env=env,cwd=self.root,
                               capture_output=True,text=True,timeout=15)
            self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
            return p.stdout.strip()
        launcher = old/'updater.py'
        args = ('update','--from-dir',release,'--key',release/'fixture.pub')
        selector = self.root/'home/versions/active.json'
        self.assertEqual(run(launcher,'--version'),'Dot Sandbox 0.7.0')
        run(launcher,*args)
        self.assertFalse(selector.exists())
        run(launcher,*args,'--apply')
        activated = selector.read_bytes()
        choice = json.loads(activated)
        self.assertEqual(updater.checked(choice,'previous'),old)
        new = updater.checked(choice,'current')
        self.assertEqual(run(launcher,'--version'),'Dot Sandbox 0.14.2')
        self.assertTrue(json.loads(run(launcher,'env','list')))
        self.assertEqual({p.relative_to(new).as_posix() for p in new.rglob('*') if p.is_file()},
                         (pack.FILES - {'cli.py'}) | {'cli040.py'})
        # Both CLI layouts must never coexist, even behind an old launcher.
        extra = new/'cli.py'
        extra.write_text('raise AssertionError("unexpected module loaded")')
        try:
            with self.assertRaisesRegex(ValueError, 'Ambiguous CLI layout'):
                updater.validate_tree(new)
            result = subprocess.run([sys.executable, '-IB', str(launcher), '--version'],
                                    env=env, cwd=self.root, capture_output=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b'unexpected module loaded', result.stderr)
        finally:
            extra.unlink()
        # No missing imports and no reliance on source-only shims, even if a
        # foreign module with the same name is present on the search path.
        for name in ('file_review','mcp_task'):
            (self.root/(name+'.py')).write_text('raise AssertionError("outside Core")')
        run('-c', '''
import sys, pathlib
from unittest.mock import patch
sys.path[:0] = [sys.argv[1],str(pathlib.Path.cwd())]
import dot, connect_guide
root = pathlib.Path('project').resolve()
root.mkdir()
(root/'ok.py').write_bytes(b'x=1')
def serve(recipient,task,session,bearer,request,revoke):
    result = request('Bearer '+bearer,task,session,'tools/call',dict(name='read_file',arguments={'path':'ok.py'}))
    assert result['content'][0]['text']=='x=1'
with patch('builtins.input',side_effect=['1','y','1','y']), patch.object(sys.stdin,'isatty',return_value=True), patch.object(sys.stdout,'isatty',return_value=True):
    assert connect_guide.review_blobs(root,[('ok.py',b'x=1',False)]).paths==('ok.py',)
    assert dot.project071(root,['ok.py'],task='t',session='s',recipient='demo',serve=serve)==b''
''', new)
        run(new/'updater.py','rollback')
        self.assertEqual(selector.read_bytes(),activated)
        run(new/'updater.py','rollback','--apply')
        self.assertEqual(run(launcher,'--version'),'Dot Sandbox 0.7.0')
        run(launcher,'rollback','--apply')
        self.assertEqual(selector.read_bytes(),activated)
        # A local recovery invocation must not execute a broken CLI or import
        # the environment helper from the tree it is trying to leave.
        for name in ('dot.py','environments.py'):
            path = new/name
            before = path.read_bytes()
            path.write_text('raise RuntimeError("damaged current installation")')
            run(new/'updater.py','rollback','--apply')
            self.assertEqual(run(launcher,'--version'),'Dot Sandbox 0.7.0')
            run(launcher,'rollback','--apply',ok=False)
            path.write_bytes(before)
            run(launcher,'rollback','--apply')
            self.assertEqual(selector.read_bytes(),activated)
        for name in ('integrations.py','connect_guide.py'):
            path = new/name
            before = path.read_bytes()
            path.write_bytes(before+b'\n# altered\n')
            run(launcher,'--version',ok=False)
            with self.assertRaises(ValueError):
                updater.checked(choice,'current')
            run(launcher,'rollback','--apply')  # recovery must not re-pin damage
            restored = selector.read_bytes()
            self.assertEqual(json.loads(restored)['hashes']['previous'],choice['hashes']['current'])
            run(launcher,'rollback','--apply',ok=False)
            self.assertEqual(selector.read_bytes(),restored)
            path.write_bytes(before)
            run(launcher,'rollback','--apply')
            self.assertEqual(selector.read_bytes(),activated)

    def test_unbound_modules_rejected_before_extraction(self):
        for name in ('host_setup/file_review.py','host_setup/mcp_task.py','connect_guide/__init__.py','other.py'):
            data = io.BytesIO()
            with zipfile.ZipFile(data,'w') as archive:
                archive.writestr('dot.py',b'pass')
                archive.writestr(name,b'pass')
            with self.assertRaisesRegex(ValueError,'Unexpected release entry'):
                updater.extract(data.getvalue(),self.root)
            self.assertFalse(list(self.root.iterdir()))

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
