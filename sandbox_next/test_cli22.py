import subprocess,sys,tempfile,json,unittest,os
from pathlib import Path
class Commands(unittest.TestCase):
 def cli(self,*args,rc=0,raw=None):
  p=subprocess.run([sys.executable,'-IB',str(Path(__file__).resolve().parents[1]/'dot.py'),*args],input=raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
  self.assertEqual(p.returncode,rc,p.stderr[:350]);return p.stdout
 def test_guide_preview(self):
  doc=self.cli('playground','preview-json');self.assertTrue(json.loads(doc));self.assertTrue(self.cli('permissions','inspect',raw=doc))
 def test_scoped_permissions(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)/'app';state=Path(d)/'owner';root.mkdir();state.mkdir(mode=0o700);(root/'main.py').write_text('v=1')
   args=['projects',str(state)];self.cli(*args,'init');pin=json.loads(self.cli(*args,'add','demo',str(root),'main.py'))['revision']
   grant=args+['grant','demo',pin,'bot','task1']
   self.cli(*grant,'3601','read','main.py',rc=2);self.cli(*grant,'60','read','absent',rc=2)
   self.assertEqual(json.loads(self.cli(*grant,'60','read','main.py'))['operations'],['read'])
   self.assertTrue(json.loads(self.cli(*args,'revoke','task1'))['revoked']);self.cli(*grant,'60','read','main.py',rc=2)
 def test_projects(self):
  with tempfile.TemporaryDirectory() as d:
   state=Path(d)/'state';root=Path(d)/'repo';root.mkdir();state.mkdir(mode=0o700);code=root/'app.py';code.write_text('v=1\n');bad=root/'.env';bad.write_text('x=1\n');args=['projects',str(state)]
   self.cli(*args,'init');self.cli(*args,'add','demo',str(root),'app.py');self.assertEqual(json.loads(self.cli(*args,'list')),['demo']);self.assertIn('app.py',json.loads(self.cli(*args,'manifest','demo')));code.write_text('v=2\n');self.cli(*args,'manifest','demo',rc=2);self.cli(*args,'add','bad',str(root),'.env',rc=2);self.assertEqual(code.read_text(),'v=2\n')
 def test_git_and_reference(self):
  with tempfile.TemporaryDirectory() as d:
   state=Path(d)/'state';state.mkdir(mode=0o700);args=['projects',str(state)];self.cli(*args,'init')
   for name in ('app','lib'):
    root=Path(d)/name;root.mkdir();(root/'.git').mkdir();(root/'main.py').write_text('v=1\n')
    rev=json.loads(self.cli(*args,'add-git',name,str(root),'main.py'))['revision']
    self.cli(*args,'grant' if name=='app' else 'reference',name,rev,'bot','job','120' if name=='app' else '60','read','main.py')
   check=args+['reference-scope','lib','bot','job','read','main.py']
   self.assertFalse(json.loads(self.cli(*check))['execution_authorized'])
   self.cli(*check[:-2],'write','main.py',rc=2);self.cli(*args,'revoke-reference','job');self.cli(*check,rc=2)
   self.cli(*args,'scope','app','bot','job','read','main.py')
 def test_diff_receipt(self):
  with tempfile.TemporaryDirectory() as d:
   state=Path(d)/'state';state.mkdir(mode=0o700);args=['projects',str(state)];self.cli(*args,'init')
   root=Path(d)/'app';root.mkdir();file=root/'main.py';file.write_text('v=1\n')
   rev=json.loads(self.cli(*args,'add','demo',str(root),'main.py'))['revision']
   self.cli(*args,'grant','demo',rev,'bot','job','60','edit-copy','main.py')
   check=args+['check-copy','demo','bot','job','main.py'];data=b'raise RuntimeError()\n'
   out=json.loads(self.cli(*check,raw=data));self.assertIn('+raise RuntimeError()',out['patch']);self.assertFalse(out['execution_authorized'])
   self.assertEqual(file.read_text(),'v=1\n');self.cli(*check,raw=b'if (',rc=2);self.cli(*check,raw=b'v=1\n',rc=2)
   self.cli(*check[:-1],'other.py',raw=data,rc=2);file.write_text('v=2\n');self.cli(*check,raw=data,rc=2)
   file.write_text('v=1\n');self.cli(*args,'revoke','job');self.cli(*check,raw=data,rc=2)
 def test_security_doctor(self):
  with tempfile.TemporaryDirectory() as d:
   state=Path(d)/'state';state.mkdir(mode=0o700);args=['projects',str(state)];self.cli(*args,'init')
   doc=json.loads(self.cli(*args,'doctor',rc=3));self.assertFalse(doc['execution_authorized'])
   checks=doc['checks'];self.assertTrue(checks['registry']['ok']);self.assertTrue(checks['journal_probe']['ok'])
   self.assertFalse(checks['runtime']['ok']);self.assertNotIn(str(state),json.dumps(doc))
   self.assertTrue(all(v['reason'] and v['action'] for v in checks.values()))
   state.chmod(0o755);self.assertFalse(json.loads(self.cli(*args,'doctor',rc=3))['checks']['registry']['ok'])
 def test_owner_scope(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)/'app';state=Path(d)/'owner';root.mkdir();state.mkdir(mode=0o700)
   file=root/'main.py';file.write_text('v=1');args=['projects',str(state)];self.cli(*args,'init')
   rev=json.loads(self.cli(*args,'add','demo',str(root),'main.py'))['revision']
   self.cli(*args,'grant','demo',rev,'bot','job','60','edit-copy','main.py')
   check=args+['scope','demo','bot','job','write','main.py']
   self.assertIs(json.loads(self.cli(*check))['execution_authorized'],False)
   self.cli(*check[:-1],'other.py',rc=2);self.cli(*check[:4],'other',*check[5:],rc=2)
   file.write_text('v=2');self.cli(*check,rc=2);file.write_text('v=1')
   plan=check.copy();plan[2]='plan'
   evidence=dict.fromkeys(('after_sha','patch_sha','tests_sha','test_receipt_sha'),'a'*64)
   doc=json.loads(self.cli(*plan,raw=json.dumps(evidence).encode()))
   self.assertEqual(doc['plan']['evidence']['source_sha'],rev);self.assertFalse(doc['execution_authorized'])
   self.cli(*plan,raw=b'{}',rc=2);self.cli(*plan,raw=b'{"target":"live"}',rc=2)
   self.cli(*args,'revoke','job');self.cli(*check,rc=2)
