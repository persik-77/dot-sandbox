import unittest,os,sqlite3,tempfile,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from return_channel import WorkspaceReturn
class Test(unittest.TestCase):
 def test_return(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);sent=[]
   def send(name):
    sent.append(name);path=root/name;d=json.loads((path/'input.json').read_bytes());reply=path/'out/reply.json';req=d['request']
    if req=='missing':return
    if req=='symlink':reply.symlink_to(path/'input.json');return
    reply.write_text(json.dumps(dict(request=req,challenge='wrong' if req=='wrong' else d['challenge'],content='ok')))
   api=WorkspaceReturn(root,':memory:',os.getuid(),send,0);body=dict(model='astra-6.2-ultra',messages=[dict(role='user',content='a')])
   self.assertEqual(json.loads(api.complete(body,'first','one'))['choices'][0]['message']['content'],'ok')
   with self.assertRaises(sqlite3.IntegrityError):api.complete(body,'first','two')
   with self.assertRaises(ValueError):api.complete(body,'next','one')
   for req in ['missing','symlink','wrong']:
    with self.assertRaises((TimeoutError,OSError,ValueError)):api.complete(body,req,req)
    with self.assertRaises(ValueError):api.complete(body,req+'new',req)
   self.assertEqual(len(sent),4)
if __name__=='__main__':unittest.main()
