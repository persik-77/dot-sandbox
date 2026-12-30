"""Verify the boundary between Core updates and the complete distribution."""
from pathlib import Path
import re
import subprocess as sp
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Distribution(unittest.TestCase):
    def test_core_provider_does_not_bootstrap_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'dot-sandbox').write_bytes((ROOT/'dot-sandbox').read_bytes())
            (root/'uv').write_text('#!/bin/sh\ntouch "$HOME/called"\nexit 91\n')
            (root/'uv').chmod(0o700)
            env = dict(PATH=tmp+':/usr/bin:/bin', HOME=tmp, UV_OFFLINE='1')
            p = sp.run(['sh', root/'dot-sandbox', 'provider', 'setup'], cwd=root,
                       env=env, capture_output=True, text=True, timeout=5)
            self.assertFalse((root/'called').exists())
            self.assertEqual(p.returncode, 5)
            self.assertIn('full source archive', p.stderr)

    def test_documented_source_matches_release_restore(self):
        version = (ROOT/'VERSION').read_text().strip()
        workflow = (ROOT/'.github/workflows/release-restore.yml').read_text().replace('$VERSION', version)
        (prefix, archive), = re.findall(r'archive --prefix="([^"]+)/" .*? > "bundle/([^"]+)"', workflow)
        self.assertIn(f'\n## {version} (', (ROOT/'CHANGELOG.md').read_text())
        text = (ROOT/'GUIDE.md').read_text()
        self.assertIn(f'tar -xzf {archive}\ncd {prefix}\n', text)
        self.assertIn(archive.replace('.tar.gz', '').replace('.', r'\.') + r'\.tar\.gz$', text)
        self.assertNotRegex(text, r'[\u0400-\u04ff]')
        self.assertIn('Dot Sandbox is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by OpenAI.', (ROOT/'README.md').read_text())

    def test_local_links(self):
        for doc in ('README.md','GUIDE.md','CHANGELOG.md','SECURITY.md','docs/autopilot/projects.md','provider061/README.md'):
            source = ROOT/doc
            for ref in re.findall(r'\]\(([^)]+)\)', source.read_text()):
                if ref.startswith('https://'):
                    continue
                path, _, anchor = ref.partition('#')
                target = (source.parent/path).resolve() if path else source
                with self.subTest(doc=doc, ref=ref):
                    self.assertTrue(target.is_relative_to(ROOT))
                    self.assertTrue(target.is_dir() if path.endswith('/') else target.is_file())
                    if anchor:
                        headings = re.findall(r'^#+ (.+)$', target.read_text(), re.M)
                        self.assertIn(anchor, re.findall(r'<a (?:name|id)="([^"]+)"', target.read_text()) + [re.sub(r'[^\w -]', '', h.lower()).replace(' ', '-') for h in headings])
