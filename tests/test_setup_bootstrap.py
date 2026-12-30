"""Exercise the exact embedded bootstrap, without running apt, network or a release payload."""
import hashlib
import io
import os
from pathlib import Path
import pty
import subprocess as sp
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1]/'bootstrap.sh'
boot = types.ModuleType('standalone')
exec(compile(SCRIPT.read_text().split("<<'BOOTSTRAP_PY'\n", 1)[1].split('\nBOOTSTRAP_PY\n', 1)[0], str(SCRIPT), 'exec'), vars(boot))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def bundle(*, version=b'0.14.1', extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as archive:
        for name in sorted(boot.REQUIRED):
            info = tarfile.TarInfo(boot.PREFIX + '/' + name)
            data = version if name == 'VERSION' else b'never executed'
            info.size = len(data)
            info.mode = 0o775 if name == 'dot-sandbox' else 0o664  # default git archive
            archive.addfile(info, io.BytesIO(data))
        if extra:
            archive.addfile(extra)
    return buf.getvalue()


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_release_matches_checkout(self):
        root = SCRIPT.parent
        version = (root/'VERSION').read_text().strip()
        self.assertEqual(boot.VERSION, version)
        self.assertEqual(boot.ARCHIVE, f'dot-sandbox-v{version}-source.tar.gz')
        self.assertTrue(boot.BASE.endswith(f'/releases/download/v{version}/'))
        self.assertEqual(sorted(n for n in boot.REQUIRED if not (root/n).is_file()), [])

    def test_check_menu_is_read_only(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.write(master, b'5\n')
        output = sp.check_output(['sh', str(SCRIPT)], stdin=slave, timeout=5,
                                 env={'PATH':'/usr/bin:/bin', 'HOME':str(self.root)})
        self.assertIn(('Dot Sandbox ' + boot.VERSION).encode(), output)
        self.assertIn(b'Check system requirements', output)
        self.assertIn(b'Python 3.11+', output)
        self.assertFalse(list(self.root.iterdir()))

    def test_pinned_public_key_real_openssl(self):
        # Ephemeral synthetic material, memory only. No account keys or user config.
        def ssl(*args, data=b''):
            return sp.check_output(['openssl', *args], input=data, stderr=sp.DEVNULL, timeout=10)
        sums = ('a'*64 + '  ./' + boot.ARCHIVE + '\n').encode()
        public = []
        ephemeral = b''
        with tempfile.TemporaryFile() as temp:
            temp.write(sums)
            temp.flush()
            for _ in range(2):
                ephemeral = ssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:prime256v1')
                public.append(ssl('pkey', '-pubout', data=ephemeral))
            signature = ssl('dgst', '-sha256', '-sign', '/dev/stdin', f'/proc/{os.getpid()}/fd/{temp.fileno()}', data=ephemeral)
        pin = sha(public[1])
        self.assertEqual(boot.verify(self.root, public[1], pin, sums, signature), 'a'*64)
        for pem, fingerprint, manifest, sig in [(public[0], pin, sums, signature),
                                                (public[0], sha(public[0]), sums, signature),
                                                (public[1], pin, sums+b'\n', signature),
                                                (public[1], pin, sums, signature[:-1])]:
            with self.assertRaises(boot.Stop):
                boot.verify(self.root, pem, fingerprint, manifest, sig)

    def test_traversal_links_duplicates_wrong_version_and_hash(self):
        link = tarfile.TarInfo(boot.PREFIX + '/unsafe')
        link.type = tarfile.SYMTYPE
        link.linkname = '/'
        for raw in [bundle(extra=link), bundle(extra=tarfile.TarInfo(boot.PREFIX+'/../escaped')),
                    bundle(extra=tarfile.TarInfo(boot.PREFIX+'/VERSION')), bundle(version=b'0.7.0'), bundle(version=b'0.7.1'),
                    bundle(version=b'0.9.0')]:
            with tempfile.TemporaryDirectory(dir=self.root) as d, self.assertRaises(boot.Stop):
                boot.unpack(Path(d), raw, sha(raw))
        with self.assertRaises(boot.Stop):
            boot.unpack(self.root, bundle(), '0'*64)
        self.assertFalse(list(self.root.iterdir()))

    def test_resume_and_preserve_previous(self):
        raw = bundle()
        previous = 'dot-sandbox-v0.7.0-' + '1'*64
        link = self.root/'current'
        link.symlink_to(previous)
        with patch.object(boot, 'anchor', return_value=(b'', '')), patch.object(boot, 'fetch', return_value=raw), \
             patch.object(boot, 'verify', return_value=sha(raw)), patch.object(boot, 'yes', return_value=True), \
             patch.object(boot.sp, 'run', side_effect=[sp.CompletedProcess([], n) for n in (0, 1, 0, 0)]) as run, \
             patch('sys.stdout', io.StringIO()):
            with self.assertRaises(boot.Stop):
                boot.install(self.root, '4')
            self.assertEqual(os.readlink(link), previous)
            boot.install(self.root, '4')
            self.assertEqual(run.call_count, 4)
            for call in run.call_args_list:
                script = Path(call.args[0][2]).relative_to(call.kwargs['cwd']).as_posix()
                self.assertIn(script, boot.REQUIRED)
            self.assertEqual(run.call_args.args[0][-2:], ['autopilot', 'setup'])
            self.assertEqual((link/'VERSION').read_bytes(), b'0.14.1')
            self.assertEqual((link/'dot-sandbox').stat().st_mode & 0o777, 0o700)
            self.assertEqual((link/'VERSION').stat().st_mode & 0o777, 0o600)
            (link/'dot.py').write_bytes(b'tampered')
            with self.assertRaises(boot.Stop):
                boot.install(self.root, '1')
            self.assertEqual(run.call_count, 4)
            for call in run.call_args_list:
                script = Path(call.args[0][2]).relative_to(call.kwargs['cwd']).as_posix()
                self.assertIn(script, boot.REQUIRED)

    def test_invalid_archive_never_dispatched(self):
        with patch.object(boot, 'anchor', return_value=(b'', '')), patch.object(boot, 'fetch', return_value=b'wrong'), \
             patch.object(boot, 'verify', return_value='a'*64), patch.object(boot.sp, 'run') as run, \
             patch('sys.stdout', io.StringIO()), self.assertRaises(boot.Stop):
            boot.install(self.root, '1')
        run.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))
