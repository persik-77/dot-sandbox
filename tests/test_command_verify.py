import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import verify
import dot


class Acceptance(unittest.TestCase):
    def test_scoped_export(self):
        import tempfile, subprocess as sp, checkpoints
        for log, drift, expected in [(b'1 passed\n',None,0),(b'1 passed\n','bytes',0),
                (b'1 passed\n','mode',0),(b'',None,1),(b'Ran 0 tests\nOK\n',None,1),
                (b'1 skipped',None,1),(b'no tests ran',None,1)]:
            with self.subTest(log=log,drift=drift),tempfile.TemporaryDirectory(dir=ROOT) as folder:
                task=Path(folder)
                work=task/'workspace'
                for d in (work,task/'baseline'):
                    d.mkdir()
                    (d/'sums.py').write_bytes(b'pass\n')
                (work/'output').mkdir()
                (work/'output'/'PROGRESS.md').write_text('notes')
                manifest=dict(snapshot=True,baseline='a'*40,baseline_files=dot.blob_hashes([(Path('sums.py'),b'pass\n',False)]),
                              source_commit='b'*40,protected_checks={'test_sums.py':{}},check='python -m pytest /checks',
                              scopes=dict(editable=['sums.py'],new=[]))
                def runner(path,cmd,**kw):
                    if path==work:
                        return sp.CompletedProcess([],0,b'',b'')
                    if drift=='bytes':
                        (work/'sums.py').write_bytes(b'changed\n')
                    if drift=='mode':
                        (work/'sums.py').chmod(0o755)
                    return sp.CompletedProcess([],0,log,b'')
                with patch('dot.task_data',return_value=(work,manifest)),patch('dot.verify_inputs'),patch('dot.image_id',return_value='image'), \
                     patch('dot.docker',side_effect=runner),patch('os.chown'),patch('builtins.print'):
                    self.assertEqual(dot.export(task),expected)
                    result=next(task.glob('result-*/result.json'))
                    receipt=json.loads(result.read_bytes())
                    self.assertEqual(receipt['evidence'],'suite' if not expected else 'inconclusive')
                    snapshots=list(task.glob('checkpoints/*tests-passed'))
                    if expected:
                        self.assertFalse(snapshots)
                        self.assertEqual(dot.export(task,resume=True),1)
                        self.assertEqual(len(list(task.glob('result-*'))),2)
                    else:
                        self.assertEqual(len(snapshots),1)
                        self.assertEqual(checkpoints.collect(snapshots[0]/'files'),{'sums.py':(b'pass\n',False)})
                        self.assertEqual((snapshots[0]/'notes/PROGRESS.md').read_text(),'notes')

    def test_exit_only(self):
        import compare
        command='test ! -w /checks/verify.py && python -B /checks/verify.py'
        self.assertEqual(compare.evidence_kind(command,b'',0),'exit-only')
        for log in (b'',b'0 passed',b'Ran 0 tests\nOK',b'1 skipped',b'no tests ran'):
            self.assertEqual(compare.evidence_kind('python -m pytest /checks',log,0),'inconclusive')
        self.assertNotEqual(compare.evidence_kind(command,b'1 passed',0),'suite')
        self.assertNotEqual(compare.evidence_kind('pytest',b'1 passed',1),'suite')
        self.assertNotEqual(compare.evidence_kind('echo 1 passed',b'1 passed',0),'suite')
        self.assertNotEqual(compare.evidence_kind('python /checks/test_a.py',b'Ran 0 tests\nOK',0),'suite')
        self.assertNotEqual(compare.evidence_kind('python -m unittest',b'Ran 1 test\nOK\nRan 0 tests\nOK',0),'suite')

    def test_receipt_reuse(self):
        import tempfile
        from core import bounded_read
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            task=Path(folder)
            out=task/'result-a'
            out.mkdir(mode=0o700)
            dot.private_write(out/'changes.patch',b'')
            for check,log,kind,reusable in [('pytest',b'1 passed','suite',True),('pytest',b'','suite',False),
                    ('pytest',b'Ran 0 tests\nOK','inconclusive',False),('pytest',b'1 skipped','suite',False),
                    ('python -B /checks/verify.py',b'','exit-only',False),
                    ('python /checks/check.py',b'Ran 0 tests\nOK','exit-only',False)]:
                identity=dict(check=check,patch_sha256=dot.sha(b''))
                record=dict(identity,test_exit=0,evidence=kind,test_log_sha256=dot.sha(log))
                (out/'result.json').write_text(json.dumps(record))
                (out/'tests.log').write_bytes(log)
                with patch('dot.bounded_read',side_effect=lambda p,n,**kw: bounded_read(p,n)):
                    self.assertEqual(dot.matching_receipt(task,identity)==out,reusable)
                    self.assertIsNone(dot.matching_receipt(task,dict(identity,check='changed')))
                    (out/'tests.log').write_bytes(b'tampered')
                    self.assertIsNone(dot.matching_receipt(task,identity))

    def test_resume_execution(self):
        import tempfile, subprocess as sp
        from core import bounded_read
        standalone='python /checks/check.py'
        cases=[('pytest',b'1 passed','suite'),(standalone,b'','exit-only'),
               ('test ! -w /checks/check.py && python -B /checks/check.py',b'checked','exit-only')]
        cases.extend((standalone,log,'inconclusive') for log in (
            b'Ran 0 tests\nOK',b'Ran 2 tests\nOK (skipped=2)',b'1 skipped',b'0 passed',
            b'no tests ran',b'Ran 1 test',b'collected 0 items',b'1 passed, 1 skipped'))
        for command,log,kind in cases:
            with self.subTest(command=command,log=log),tempfile.TemporaryDirectory(dir=ROOT) as folder:
                task=Path(folder)
                manifest=dict(snapshot=True,baseline='a'*40,baseline_files={},
                              protected_checks={'check.py':{}},check=command)
                with patch('dot.task_data',return_value=(task/'workspace',manifest)),patch('dot.verify_inputs'), \
                     patch('dot.image_id',return_value='image'),patch('dot.docker',return_value=sp.CompletedProcess([],0,b'',b'')), \
                     patch('dot.bounded_read',side_effect=lambda p,n,**kw: bounded_read(p,n)), \
                     patch('dot.check_patch',return_value=sp.CompletedProcess([],0,log,b'')) as run,patch('builtins.print') as output:
                    expected=int(kind=='inconclusive')
                    self.assertEqual(dot.export(task),expected)
                    first=next(task.glob('result-*'))
                    self.assertEqual(json.loads((first/'result.json').read_bytes())['evidence'],kind)
                    self.assertEqual(dot.export(task,resume=True),expected)
                    self.assertEqual(run.call_count,1 if kind=='suite' else 2)
                    self.assertEqual('Reusing verified' in str(output.call_args),kind=='suite')
                    self.assertEqual(len(list(task.glob('result-*'))),1+expected)
                    if kind!='exit-only':
                        continue
                    (first/'tests.log').write_bytes(b'corrupt')
                    for calls,body,code in [(3,log,0),(4,b'changed',0),(5,b'changed',1),(6,b'changed',0)]:
                        run.return_value=sp.CompletedProcess([],code,body,b'')
                        before=set(task.glob('result-*'))
                        self.assertEqual(dot.export(task,resume=True),code)
                        self.assertEqual(run.call_count,calls)
                        new,=set(task.glob('result-*'))-before
                        self.assertEqual((new/'tests.log').read_bytes(),body)
                        self.assertEqual(json.loads((new/'result.json').read_bytes())['test_exit'],code)

    def test_compare_discovery(self):
        import results, subprocess as sp, io
        from contextlib import redirect_stdout
        pair=b'x.py::a PASSED\nx.py::b PASSED\n2 passed\n'
        one=b'x.py::a PASSED\n1 passed\n'
        other=b'x.py::a PASSED\nx.py::c PASSED\n2 passed\n'
        for logs,replay,expected in [([pair,pair],None,0),([pair,one],None,1),([pair,other],None,1),
                ([b'2 passed',b'1 passed'],None,1),([pair,one],[pair,pair],1),([one,pair],[one,one],1),
                ([one,one],[pair,one],1),([pair,pair],[pair,pair],0),
                ([b'FAILED x.py::a - bad',one],[one,one],0),([b'',one],[one,one],1)]:
            record=dict(image_id='img',test_exit=0,check='pytest')
            records=[(dict(record,test_exit=int(log.startswith(b'FAILED'))),b'',log) for log in logs]
            with self.subTest(logs=logs,replay=replay),patch('results.receipt',side_effect=records), \
                 patch('dot.task_data',return_value=(ROOT,dict(baseline='base',protected_checks={}))),patch('verify.evidence',return_value=None), \
                 patch('results.inventory_changed',return_value=False),patch('dot.image_id',return_value='img'), \
                 patch('dot.check_patch',side_effect=[sp.CompletedProcess([],0,x,b'') for x in replay or []]),redirect_stdout(io.StringIO()):
                self.assertEqual(results.main('compare',['first','second']+(['--verify'] if replay else [])),expected)

    def test_selected_pytest_ids(self):
        import handoff
        steps=verify.plan(['app.py'],['test_integration.py','test_benchmark.py'],'pytest')
        for stage in ('integration','performance'):
            self.assertIn('-v',steps[stage].split())
            before=verify.summary(b'FAILED test.py::test[1] - bad\n1 failed')
            for name,lost in [('test[1]',False),('other',True)]:
                after=verify.summary(('test.py::'+name+' PASSED [100%]\n1 passed').encode())
                change=verify.transitions(before,after)
                self.assertEqual(bool(change['fixed']),not lost)
                row=dict(before=before,after=dict(after,exit=0),regression=change)
                self.assertEqual(bool(handoff.unresolved({stage:row})),lost)

    def test_binding(self):
        record = dict(baseline="a",image="b",patch=dot.sha(b"patch"),verifier=dot.verifier_digest(),
                      rows={"unit":{"after":{"exit":0}}})
        with patch("core.bounded_read",return_value=json.dumps(record)):
            self.assertTrue(verify.evidence(ROOT,"a","b",b"patch"))
            for k,v,w in [("X","b",b"patch"),("a","X",b"patch"),("a","b",b"X")]:
                self.assertIsNone(verify.evidence(ROOT,k,v,w))
            with patch("dot.verifier_digest",return_value="changed"):
                self.assertIsNone(verify.evidence(ROOT,"a","b",b"patch"))

    def test_failure_identity(self):
        before=verify.summary(b"FAILED a.py::test_old\nFAILED a.py::test_kept\n2 passed\n")
        after=verify.summary(b"FAILED a.py::test_kept\nFAILED a.py::test_new\n2 passed\n")
        self.assertEqual(verify.delta(before["failures"],after["failures"]),
                         {"new":["a.py::test_new"],"fixed":["a.py::test_old"]})
