import json
import sys
from pathlib import Path
import unittest
from xml.etree import ElementTree

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


class Recipes(unittest.TestCase):
    def test_browser_smoke_limits(self):
        import dot, environments
        original=list(dot.FLAGS)
        self.assertIn('--pids-limit=64',original)
        for profile in ('browser','fullstack','frontend','javascript','python','go','rust','database'):
            flags=environments.smoke_flags(profile)
            if profile in ('browser','fullstack'):
                self.assertCountEqual(flags,[x for x in original if x!='--pids-limit=64']+['--init','--pids-limit=192'])
            else:
                self.assertEqual(flags,original)
        self.assertEqual(dot.FLAGS,original)
        smoke=(ROOT/'examples/profile-smoke.py').read_text()
        for text in ('chromium.launch','page.waitForFunction',"textContent === '42'",'await browser.close()'):
            self.assertIn(text,smoke)
        for option in ('--single-process','--no-sandbox','--disable-setuid-sandbox'):
            self.assertNotIn(option,smoke)
        for path in ('.github/workflows/ci.yml','examples/fullstack/README.md'):
            text=(ROOT/path).read_text()
            self.assertIn('--init --pids-limit=192',text)
            self.assertIn('--network=none',text)
            self.assertIn('--memory=256m',text)
            self.assertIn('noexec,nosuid,nodev,size=128m',text)

    def test_examples_are_build_inputs(self):
        import environments
        allowed=(ROOT/'.dockerignore').read_text().splitlines()
        self.assertIn('**',allowed)
        for file in environments.FILES:
            if file not in ('examples/profile-smoke.py','profiles/manifest.json'):
                self.assertIn('!'+file,allowed)
        self.assertNotIn('!examples/',allowed)
        for example in ('react','fullstack'):
            self.assertIn('--network=none',(ROOT/'examples'/example/'README.md').read_text())

    def test_web_recipe(self):
        import environments
        from unittest.mock import patch
        import tempfile
        deps=json.loads((ROOT/'profiles/package.json').read_bytes())['dependencies']
        for name in ('react','fullstack'):
            self.assertEqual(json.loads((ROOT/'examples'/name/'package.json').read_bytes())['dependencies'],deps)
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path=Path(folder)
            environments.context(path)
            self.assertFalse((path/'.git').exists())
            self.assertFalse((path/'tests').exists())
            with patch.object(environments,'ROOT',path):
                original=environments.key('frontend',{})
                self.assertNotEqual(original,environments.key('frontend',{'package.json':'changed'}))
                (path/'profiles/package.json').write_text('{}')
                self.assertNotEqual(original,environments.key('frontend',{}))
        smoke=(ROOT/'examples/profile-smoke.py').read_text()
        self.assertIn('chromium.launch',smoke)
        self.assertIn('node_modules',smoke)
        self.assertIn('npm ci', (ROOT/'Dockerfile').read_text())

    def test_inventory(self):
        import environments
        self.assertEqual(set(environments.SMOKE),
            {"python","telegram","javascript","typescript","frontend","browser","fullstack","go","rust","database"})
        docker=(ROOT/"Dockerfile").read_text()
        for profile in environments.SMOKE:
            self.assertIn(" AS "+profile+"\n",docker)
        self.assertTrue(docker.rstrip().endswith("FROM common AS base"))

    def test_compile(self):
        for path in ROOT.rglob("*.py"):
            if ".git" not in path.parts:
                compile(path.read_bytes(),str(path),"exec")

    def test_assets(self):
        for example in ("react","fullstack"):
            data=json.loads((ROOT/"examples"/example/"package.json").read_bytes())
            self.assertIn("react",data["dependencies"])
        for asset in ("architecture","social-preview","cover"):
            ElementTree.parse(ROOT/"docs"/(asset+".svg"))
