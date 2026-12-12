import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import test_040
from core import atomic_json, private


class CLI(unittest.TestCase):
    setUp = test_040.Offline.setUp
    cli = test_040.Offline.cli

    def test_routes(self):
        import cli040
        for command in [*cli040.HELP,'prepare','demo','doctor','connect','export','workspace']:
            with self.subTest(command=command):
                self.assertIn('usage:', self.cli(command,'--help'))
        for script in ('install.sh','dot','dot-sandbox','run.sh'):
            sp.run(['sh','-n',str(ROOT/script)],check=True)
        self.assertIn('frontend',self.cli('env','list'))

    def test_dashboard_and_clean(self):
        cache = private(private(self.home)/"diagnostics")
        stale = cache/"practice.json"
        atomic_json(stale,dict(commit="original",rows={},protected={},image="local"))
        os.utime(stale,(1,1))
        active = private(self.home/"tasks")/"ongoing"
        active.write_text("pending")
        self.assertIn("DOT SANDBOX",self.cli("dashboard","--once"))
        self.assertIn("eligible",self.cli("clean","--dry-run"))
        self.assertTrue(stale.exists())
        self.cli('clean','--apply','--resource','tasks/nonexistent',expected=1)
        self.assertTrue(stale.exists())
        self.cli("clean","--apply")
        self.assertFalse(stale.exists())
        self.assertEqual(active.read_text(),"pending")

    def test_review(self):
        repo=self.root/"repo"
        repo.mkdir()
        def git(*args):
            sp.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=Test",
                    "-c","user.email=test@example.invalid",*args],cwd=repo,check=True)
        git("init","-q","--template=")
        (repo/"tool.py").write_text("print(1)")
        (repo/"requirements.txt").write_text("pytest")
        git("add",".")
        git("commit","-qm","fixture")
        (repo/".env").write_text("not shared")
        self.assertIn("untracked", self.cli("init","demo","--repo",repo,"--yes"))
        self.assertIn("Execution disabled", self.cli("doctor","demo"))
        self.assertIn("review.py",self.cli("start","demo","--local"))
        path=self.root/"client.json"
        self.cli("integrate","cursor","demo","--output",path)
        previous=path.read_bytes()
        self.cli("integrate","cursor","demo","--output",path,expected=1)
        self.assertEqual(previous,path.read_bytes())
        self.assertNotIn("run.sh",str(json.loads(previous)))

    def test_clean_examples(self):
        import shutil
        for example,profile in [('react','frontend'),('fullstack','fullstack'),('python-bot','python')]:
            repo=self.root/example
            shutil.copytree(ROOT/'examples'/example,repo)
            def git(*args):
                sp.run(['git','-c','core.hooksPath=/dev/null','-c','user.name=Test',
                        '-c','user.email=test@example.invalid',*args],cwd=repo,check=True)
            git('init','-q','--template=')
            git('add','.')
            git('commit','-qm','example')
            self.cli('init',example,'--repo',repo,'--yes')
            self.assertTrue(self.cli('env','auto',example).startswith(profile+' '))
            saved=json.loads((self.home/'projects'/(example+'.json')).read_bytes())
            self.assertFalse(set(saved['editable']) & set(saved['protected']))
            if example=='react':
                self.assertEqual(saved['mode'],'review')
            else:
                self.assertIn('/checks',saved['check'])
