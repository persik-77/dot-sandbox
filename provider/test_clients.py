"""Temporary profile fixtures only. No sockets, binaries or installed accounts."""
import asyncio
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import runpy
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import make_mocked_request
import provider_api
import clients as cli
import server
from test_api import Driver, user


SAMPLES = {
    'hermes':('.hermes/config.yaml',{'providers':{'mine':{}},'model':{'default':'existing'}}),
    'opencode':('.config/opencode/opencode.json',{'enabled_providers':['mine'],'provider':{'mine':{}},'model':'mine/model'}),
    'openclaw':('.openclaw/openclaw.json',{'agents':{'defaults':{'model':'mine'}},'models':{'mode':'merge'}}),
    'continue':('.continue/config.yaml',{'schema':'v1','name':'test','version':'1.0.0','models':[{'name':'mine','model':'first'}]}),
}


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        import ntboot
        self.home = ntboot.private_dir(Path(tmp.name)/'profile')
        self.root = self.home/'dot'
        ntboot.private_dir(self.root)
        self.key = 'k'*64
        (self.root/'key').write_text(self.key)
        (self.root/'key').chmod(0o600)
        (self.root/'owner').write_text('dot061')
        self.state = self.root/'clients'
        self.log = io.StringIO()
        self.driver = Driver()
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.app = server.app(self.root,self.key,self.driver)
        self.app.freeze()
        self.loop.run_until_complete(self.app.startup())
        self.addCleanup(lambda: self.loop.run_until_complete(self.app.cleanup()))
        self.offline = set()
        self.selection = 'all'
        env={k:os.environ[k] for k in ('SYSTEMROOT','WINDIR','TEMP','TMP') if os.name=='nt' and k in os.environ}
        for cm in [patch.dict(os.environ,{**env,'HOME':str(self.home),'DOT_PORT':'19901','DOT_HOME':str(self.root)},clear=True),
                   patch.object(cli,'status',self.request),patch('builtins.input',self.operator),redirect_stdout(self.log)]:
            cm.__enter__()
            self.addCleanup(cm.__exit__,None,None,None)

    def request(self,port,key,method='GET',path='/v1/models',headers=None,body=None):
        self.assertEqual(port,19901)
        async def route():
            req = make_mocked_request(method,path,headers={'Host':'127.0.0.1:19901',
                'Authorization':'Bearer '+key,**(headers or {})},app=self.app)
            if body:
                assert req.transport is not None
                setattr(req.transport.is_closing,'return_value',False)
                req._read_bytes = json.dumps(body).encode()
            return (await self.app._handle(req)).status
        return self.loop.run_until_complete(route())

    def operator(self,prompt):
        if 'Verify a separate Cline profile' in prompt:
            return 'no'
        if 'Apply changes' in prompt:
            return 'yes' if self.selection=='all' else self.selection
        if 'Numbers' in prompt:
            return self.selection
        code = re.findall(provider_api.CHALLENGE,self.log.getvalue())[-1]
        # Simulate the client reading its actual new headers, not the registry.
        for name,(namepath,_) in SAMPLES.items():
            if self.filters and '--'+name not in self.filters:
                continue
            path = self.home/namepath
            if path.exists():
                match = provider_api.CLIENT.search(path.read_text())
                if match and match[0] not in self.sent:
                    self.sent.add(match[0])
                    if name not in self.offline:
                        self.driver.answers = [f'check{len(self.driver.sent)}|'+code]
                        result = self.request(19901,provider_api.private_key(self.root/'key'),'POST','/v1/chat/completions',
                            {'X-Dot-Client':match[0],'X-Dot-Binding':'dot-auto'},
                            dict(model=cli.MODEL,messages=[user('Reply exactly '+code)]))
                        self.assertEqual(result,200)
                    return ''
        return 'no'

    def launch(self,*argv):
        self.sent = set()
        self.filters = argv[1:]
        return cli.main(list(argv))

    def file(self,name,raw):
        p = self.home/name
        # On Windows explicit 0700 creates an OWNER RIGHTS ACL instead of
        # inheriting the fixture's private user SID. Never alter real ACLs.
        p.parent.mkdir(parents=True,mode=0o777 if os.name=='nt' else 0o700,exist_ok=True)
        p.write_bytes(raw)
        return p

    def profile(self,name):
        path,doc = SAMPLES[name]
        if name=='continue':
            self.file('.vscode-server/extensions/continue.continue-1.0/package.json',b'{}')
        return self.file(path,json.dumps(doc).encode())

    def test_legacy_reconnect_replaces_only_managed_catalog(self):
        path=self.profile('opencode')
        original=path.read_bytes()
        record=dict(client='opencode-'+'a'*24,port=19901)
        models=[*server.MODELS,'sol-6.2-high','sol-6.2-max','sol-6.2-ultra']
        cli.replace(path,original,cli.edit(original,path,record,models))
        import ntboot
        ntboot.private_dir(self.state)
        cli.replace(self.state/'profiles.json',None,cli.encode({str(path):record}))
        self.assertIn('sol-6.2-high',path.read_text())
        self.assertEqual(self.launch('connect','--opencode'),0)
        self.assertIn('Auto (6.2 Sol)',path.read_text())
        self.assertNotIn('sol-6.2-',path.read_text())
        self.assertEqual(self.launch('disconnect','--opencode'),0)
        self.assertEqual(json.loads(path.read_bytes()),json.loads(original))

    def test_roundtrip_multi_reconnect_preserves_later_edits(self):
        paths = {n:self.profile(n) for n in SAMPLES}
        self.assertEqual(self.launch('connect'),0)
        before = {n:p.read_bytes() for n,p in paths.items()}
        self.assertEqual(self.launch('connect'),0)
        self.assertEqual(len(self.driver.sent),8)
        for n,p in paths.items():
            self.assertEqual(before[n],p.read_bytes())
            raw = p.read_text()
            self.assertNotIn(self.key,raw)
            self.assertIn('DOT_LOCAL_API_KEY',raw)
            self.assertIn('127.0.0.1:19901/v1',raw)
            self.assertIn('dot-auto',raw)
            self.assertIn('Auto (6.2 Sol)',raw)
            self.assertNotIn('sol-6.2-',raw)
            self.assertNotIn('gpt-6.2-sol',raw)
            self.assertTrue(all(m in raw for m in server.MODELS))
            doc = json.loads(raw)
            if n=='continue':
                self.assertEqual(doc['models'][0]['model'],'first')
            elif 'model' in SAMPLES[n][1]:
                self.assertEqual(doc['model'],SAMPLES[n][1]['model'])
            doc['user_change']='keep'
            p.write_text(json.dumps(doc))
        self.assertEqual(self.launch('disconnect'),0)
        for n,p in paths.items():
            self.assertEqual(json.loads(p.read_bytes()),dict(SAMPLES[n][1],user_change='keep'))
        backups = list(self.state.glob('*.bak'))
        self.assertEqual(len(backups),8)
        if os.name=='nt':
            self.assertTrue(all(cli._nt_private(p) for p in backups))
        else:
            self.assertTrue(all(not p.stat().st_mode & 0o077 for p in backups))
        self.assertEqual(json.loads((self.state/'profiles.json').read_text()),{})
        self.assertNotIn(self.key,self.log.getvalue())

    def test_selection_and_unverified_rollback(self):
        h = self.profile('hermes')
        o = self.profile('opencode')
        original = h.read_bytes(),o.read_bytes()
        self.selection='skip'
        self.assertEqual(self.launch('connect'),0)
        self.assertEqual((h.read_bytes(),o.read_bytes()),original)
        self.selection='1,2'
        self.offline.add('hermes')
        self.assertEqual(self.launch('connect'),1)
        self.assertIn('rollback verified',self.log.getvalue())
        self.assertEqual(h.read_bytes(),original[0])
        self.assertNotEqual(o.read_bytes(),original[1])
        self.assertEqual(set(json.loads((self.state/'profiles.json').read_text())),{str(o)})

    def test_disconnect_all_is_not_a_partial_remove(self):
        profiles = [self.profile(n) for n in ('hermes','opencode')]
        self.assertEqual(self.launch('connect'),0)
        before = [p.read_bytes() for p in profiles]
        self.selection = '1'
        self.assertEqual(self.launch('disconnect','--all'),1)
        self.assertEqual(before,[p.read_bytes() for p in profiles])
        self.selection = 'all'
        self.assertEqual(self.launch('disconnect','--all'),0)
        self.assertEqual(json.loads((self.state/'profiles.json').read_text()),{})

    def test_four_profiles_from_lifecycle_entry(self):
        from provider import clients, setup
        for name in SAMPLES:
            self.profile(name)
        self.sent, self.filters = set(), []
        with patch.object(clients,'status',self.request):
            self.assertEqual(setup.clients(['connect']),0)
            self.assertEqual(len(self.driver.sent),4)
            self.assertEqual(len(json.loads((self.state/'profiles.json').read_text())),4)
            self.assertEqual(setup.clients(['disconnect','--all']),0)
            self.assertEqual(json.loads((self.state/'profiles.json').read_text()),{})

    def test_rotation_partial_no_rollback_or_duplicate_configuration(self):
        h = self.profile('hermes')
        o = self.profile('opencode')
        self.assertEqual(self.launch('connect'),0)
        original = h.read_bytes(),o.read_bytes()
        self.offline.add('opencode')
        self.assertEqual(self.launch('rotate-key'),1)
        new = provider_api.private_key(self.root/'key')
        self.assertNotEqual(new,self.key)
        self.assertEqual(self.request(19901,new),200)
        self.assertEqual(self.request(19901,self.key),401)
        self.assertIn('hermes new connection verified',self.log.getvalue())
        self.assertIn('connect --opencode',self.log.getvalue())
        self.assertEqual((h.read_bytes(),o.read_bytes()),original)
        self.assertNotIn(new,self.log.getvalue())
        self.assertFalse((self.root/provider_api.PENDING).exists())
        self.offline.clear()
        self.assertEqual(self.launch('connect','--opencode'),0)
        self.assertEqual(self.launch('rotate-key'),0)

    def test_no_client_and_cline_ide_no_secret_storage_writes(self):
        self.assertEqual(self.launch('connect'),0)
        self.assertIn('http://127.0.0.1:19901/v1',self.log.getvalue())
        for d in ('.vscode','.vscode-server'):
            self.file(d+'/extensions/saoudrizwan.claude-dev-3.0/package.json',b'{}')
        self.assertNotEqual(self.launch('connect','--cline'),0)
        self.assertIn('.vscode-server',self.log.getvalue())
        self.assertIn('SecretStorage',self.log.getvalue())
        self.assertFalse(self.driver.sent)
        def verify(prompt):
            if 'Cline' in prompt:
                return 'yes'
            code = provider_api.CHALLENGE.findall(self.log.getvalue())[-1]
            name = provider_api.CLIENT.search(self.log.getvalue())
            assert name is not None
            self.driver.answers = [f'check{len(self.driver.sent)}|'+code]
            self.request(19901,self.key,'POST','/v1/chat/completions',
                {'X-Dot-Client':name[0],'X-Dot-Binding':'dot-auto'},
                dict(model=cli.MODEL,messages=[user(code)]))
            return ''
        with patch('builtins.input',verify):
            self.assertEqual(self.launch('connect','--cline'),0)
        self.assertFalse((self.state/'profiles.json').exists())

    def test_wrapper_refreshes_key_only_in_environment(self):
        wrapper = Path(__file__).resolve().parents[1]/'examples/clients/with_key.py'
        main = runpy.run_path(str(wrapper))['main']
        with patch('os.execvpe') as run,patch('sys.path',list(cli.sys.path)):
            for value in (self.key,'r'*64):
                (self.root/'key').write_text(value)
                main(['hermes','chat'])
                args = run.call_args.args
                self.assertEqual(args[1],['hermes','chat'])
                self.assertEqual(args[2][cli.ENV],value)
                self.assertNotIn(cli.ENV,os.environ)

    def test_corrupt_or_conflicting_never_written(self):
        for n in SAMPLES:
            p = self.profile(n)
            for broken in (b'{"PRIVATE":',b'{"x":1,"x":2}',b'[]',b'{"version":999}',
                           b'{"providers":false,"provider":0,"models":null}'):
                p.write_bytes(broken)
                self.assertEqual(self.launch('connect','--'+n),1)
                self.assertEqual(p.read_bytes(),broken)
        h = self.file(SAMPLES['hermes'][0],b'{"providers":{"dot-local":{"token":"PRIVATE"}}}')
        self.assertEqual(self.launch('connect','--hermes'),1)
        self.assertIn('PRIVATE',h.read_text())
        self.assertNotIn('PRIVATE',self.log.getvalue())
        self.assertFalse(list(self.state.glob('*.bak')))
        self.assertFalse(self.driver.sent)

    def test_concurrent_edit_never_clobbered(self):
        path = self.profile('hermes')
        def concurrent(*args):
            path.write_bytes(b'{"mine":"edit"}')
            raise RuntimeError('PRIVATE')
        with patch.object(cli,'confirm',concurrent):
            self.assertEqual(self.launch('connect','--hermes'),1)
        self.assertEqual(json.loads(path.read_bytes()),{'mine':'edit'})
        self.assertNotIn('PRIVATE',self.log.getvalue())
        self.assertIn('rollback not confirmed',self.log.getvalue())

    def test_symlink_hardlink_foreign_env_not_offered(self):
        h = self.profile('hermes')
        link = self.home/'original'
        h.rename(link)
        h.symlink_to(link)
        self.assertEqual(cli.discover(self.home)[0],[])
        h.unlink()
        os.link(link,h)
        self.assertEqual(cli.discover(self.home)[0],[])
        h.unlink()
        os.environ['HERMES_HOME']=str(self.home.parent/'foreign')
        self.assertEqual(cli.discover(self.home)[0],[])
        self.assertEqual(self.launch('connect','--hermes'),1)
        self.assertEqual(self.launch('connect','--secret=PRIVATE'),2)
        self.assertNotIn('PRIVATE',self.log.getvalue())

    def test_modified_managed_record_not_deleted(self):
        h = self.profile('hermes')
        self.assertEqual(self.launch('connect','--hermes'),0)
        data = json.loads(h.read_text())
        data['providers']['dot-local']['name']='changed'
        h.write_text(json.dumps(data))
        self.assertEqual(self.launch('disconnect','--hermes'),1)
        self.assertEqual(json.loads(h.read_text()),data)
