import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import verify
import storage


class Regression(unittest.TestCase):
    def test_doctor_plan_tools(self):
        import os, subprocess as sp
        import dot, projects
        tests=['test_sums.py']
        project=dict(profile='python',image='image',mode='fix',repo='.',revision='HEAD',
                     include=['sums.py'],protected=tests,check=verify.protected_commands(tests)['unit_python'])
        calls=[]
        def runner(source,cmd,**kwargs):
            calls.append(cmd)
            if 'command -v node' in cmd:
                return sp.CompletedProcess([],127,b'',b'node: not found')
            return sp.CompletedProcess([],0,b'1 passed\n' if cmd==project['check'] else b'',b'')
        def source(repo,revision,names):
            return 'commit',[(Path(n),b'pass',False) for n in names]
        with tempfile.TemporaryDirectory(dir=ROOT) as folder,patch.dict(os.environ,DOT_HOME=folder), \
             patch.object(projects,'profile',return_value=project),patch.object(dot,'source_files',side_effect=source), \
             patch.object(dot,'image_id',return_value='image'),patch.object(dot,'docker',side_effect=runner),patch('builtins.print'):
            with self.subTest(stack='python'):
                self.assertEqual(verify.doctor('practice'),0)
                self.assertNotIn('command -v node',calls[0])
                self.assertIn('command -v mypy',calls[0])
                self.assertIn('command -v ruff',calls[0])
                self.assertIn('python -I -m pytest --version',calls[0])
                self.assertIn(project['check'],calls[1:])
            calls.clear()
            project['include']+=['app.tsx','package.json','index.html','eslint.config.js']
            tests.extend(['app.test.ts','sum_test.go','tests/sum.rs'])
            with self.assertRaisesRegex(ValueError,'Environment unavailable'):
                verify.doctor('practice')
            self.assertEqual(len(calls),1)
            for name in ('node','npm','tsc','eslint','vitest','vite','go','cargo','ruff','mypy'):
                self.assertIn('command -v '+name+' &&',calls[0])

    def test_count_loss(self):
        before=verify.summary(b'Ran 3 tests in 0.1s\nOK\n')
        after=verify.summary(b'Ran 1 test in 0.1s\nOK\n')
        self.assertTrue(verify.transitions(before,after)['count_loss'])
        self.assertFalse(verify.transitions(after,before)['count_loss'])
        self.assertFalse(verify.summary(b'1 passed\nERROR collecting tests/test_bad.py')['conclusive'])

    def test_doctor_blocks_missing(self):
        import subprocess as sp, os
        import projects, dot
        p=dict(profile='python',image='image',mode='fix',repo='.',revision='HEAD',
               include=['app.py'], protected=['test_app.py'], check='python -m pytest /checks')
        def source(repo,revision,names):
            return 'commit',[(Path(names[0]),b'pass',False)]
        def run(*args,**kwargs):
            return sp.CompletedProcess([],1,b'',b'')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder,patch.dict(os.environ,DOT_HOME=folder), \
             patch.object(projects,'profile',return_value=p),patch.object(dot,'source_files',side_effect=source), \
             patch.object(dot,'image_id',return_value='image'),patch.object(dot,'docker',side_effect=run) as docker:
            with patch('builtins.print'),self.assertRaisesRegex(ValueError,'Environment unavailable'):
                verify.doctor('practice')
            docker.assert_called_once()
            rows=json.loads((Path(folder)/'diagnostics/practice.json').read_text())['rows']
            self.assertTrue(rows['environment']['unavailable'])

    def test_uncertain(self):
        for log in (b'# pass 1\n# skipped 1',b'1 passed, 1 xpassed',b'Ran 2 tests\nOK (expected failures=1)',b'test result: ok. 1 passed; 0 failed; 1 ignored'):
            self.assertFalse(verify.summary(log)['conclusive'],log)
        self.assertIn('vite',verify.plan(['package.json','index.html','src/main.jsx'],[],'custom')['web_build'])
        self.assertNotIn('js_types',verify.plan(['a.js'],[],'node --test'))
        self.assertIn('js_types',verify.plan(['a.ts'],[],'custom'))

    def test_parameters(self):
        row=verify.summary(b"FAILED tests/test_a.py::test_sum[1] - bad\nFAILED tests/test_a.py::test_sum[2] - bad\n2 failed\n")
        self.assertEqual(row["failures"],["tests/test_a.py::test_sum[1]","tests/test_a.py::test_sum[2]"])
        self.assertEqual(len(verify.summary(b"FAIL: test_add (a.First.test_add)\nFAIL: test_add (a.Second.test_add)")["failures"]),2)

    def test_transition(self):
        old=verify.summary(b"FAILED a.py::x\nFAILED a.py::y\nFAILED a.py::z\n")
        new=verify.summary(b"a.py::x PASSED\na.py::y SKIPPED\nFAILED a.py::w\n")
        row=verify.transitions(old,new)
        self.assertEqual(row["fixed"],["a.py::x"])
        self.assertEqual(row["new"],["a.py::w"])
        self.assertEqual(row["missing"],["a.py::z"])
        self.assertEqual(row["skipped"],["a.py::y"])
        for log in (b"",b"ERROR collecting test_a.py\n",b"1 skipped",b"no tests ran"):
            self.assertFalse(verify.summary(log)["conclusive"])

    def test_mixed(self):
        steps=verify.plan(["a.py","a.ts"],["x_test.go","tests/t.rs","test_x.py","a.test.ts"],"custom")
        self.assertEqual(steps["unit"],"custom")
        for tool in ("tsc","mypy","cargo test","go test","vitest"):
            self.assertIn(tool,"\n".join(steps.values()))

    def test_owner(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder)
            self.assertEqual(storage.candidates(root,30),[])
