"""Generate a throwaway signing identity strictly inside the offline fixture."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess as sp
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core import ARCHES


@unittest.skipUnless(shutil.which("openssl"),"openssl required")
class Update(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root = Path(folder)
            env = dict(os.environ,DOT_HOME=str(root/"home"),HOME=folder)
            def run(*cmd, expected=0):
                p=sp.run(cmd,cwd=root,env=env,capture_output=True,timeout=20)
                self.assertEqual(p.returncode,expected,p.stderr[-300:])
            run("openssl","genrsa","-out","ephemeral", "2048")
            run("openssl","pkey","-in","ephemeral","-pubout","-out","public.pem")
            arch = ARCHES[platform.machine()]
            archive = root/f"dot-sandbox-linux-{arch}.zip"
            with zipfile.ZipFile(archive,"w") as z:
                import environments
                for n in sorted(set(environments.FILES) | {f.name for f in ROOT.glob('*.py')} |
                                {'dot','dot-sandbox','run.sh','remote/connect.py','examples/demo/sums.py',
                                 'examples/demo/test_sums.py','examples/demo/README.md'}):
                    z.write(ROOT/n,n)
            manifest = dict(version="0.4.0",settings_schema=1,sha256={arch:hashlib.sha256(archive.read_bytes()).hexdigest()})
            (root/"manifest.json").write_text(json.dumps(manifest))
            run("openssl","dgst","-sha256","-sign","ephemeral","-out","manifest.sig","manifest.json")
            cli = [sys.executable,"-IB",str(ROOT/"dot.py")]
            update = [*cli,"update","--from-dir",folder,"--key","public.pem"]
            pointer = root/"home/versions/active.json"
            run(*update)
            self.assertFalse(pointer.exists())
            run(*update,"--apply")
            run(sys.executable,"-IB",str(ROOT/"updater.py"),"--version")
            run(sys.executable,'-IB',str(ROOT/'updater.py'),'env','list')
            before = pointer.read_bytes()
            archive.write_bytes(b"damaged")
            run(*update,"--apply",expected=1)
            self.assertEqual(before,pointer.read_bytes())
            (root/"manifest.sig").write_bytes(b"invalid")
            run(*update,"--apply",expected=1)
            self.assertEqual(before,pointer.read_bytes())
            run(*cli,"rollback","--apply")
            self.assertEqual(json.loads(pointer.read_bytes())["current"],str(ROOT))
            previous=Path(json.loads(pointer.read_bytes())['previous'])
            (previous/'verify.py').write_text('pass')
            run(*cli,'rollback','--apply',expected=1)
            self.assertEqual(json.loads(pointer.read_bytes())['current'],str(ROOT))

    def test_incomplete(self):
        import updater
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            dest=Path(folder)
            (dest/'dot.py').write_text('pass')
            with self.assertRaises(ValueError):
                updater.validate_tree(dest)
