"""Standalone CLI must load transport without depending on provider PYTHONPATH."""
from pathlib import Path
import subprocess, sys, unittest

ROOT = Path(__file__).resolve().parents[1]

class Integration(unittest.TestCase):
    def test_isolated_direct_loader(self):
        subprocess.run([sys.executable,'-IB','-c',
            'import sys; sys.path.insert(0,sys.argv[1]); from autopilot.project_runner import _driver; '
            'driver=_driver("e"*64); assert driver.url_hash=="e"*64 and driver.proc is None; '
            'assert not {"playwright", "PIL", "aiohttp"}.intersection(sys.modules)', str(ROOT)],check=True)

    def test_provider_dependency_set(self):
        requirements = (ROOT/'provider061/requirements.txt').read_text().splitlines()
        self.assertEqual({line.split('==')[0] for line in requirements},
                         {'aiohttp','jsonschema','playwright','Pillow','pypdfium2'})
        for path in ('dot-sandbox','.github/workflows/ci.yml'):
            self.assertIn('provider061/requirements.txt',(ROOT/path).read_text())
