"""Boot registration and opt-in real isolated Xvfb/Chrome supervisor tests."""
import os
from pathlib import Path
import select
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parents[1]),str(HERE.parent)]
from provider061 import boot071 as boot, setup071_runtime as runtime, setup071 as setup, binding071

URL = 'https://chatgpt.com/dots/synthetic'


class Service(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(tmp)/'dot'
        import ntboot
        ntboot.private_dir(self.home)
        self.enterContext(patch.dict(os.environ, HOME=tmp, DOT_HOME=str(self.home), SSH_TTY='fixture',clear=True))
        self.path,self.link = boot.paths(self.home)
        self.calls = []
        self.linger = 'no'
        self.enterContext(patch.object(boot,'run',self.command))
        self.enterContext(patch('builtins.input',return_value='yes'))
        binding071.remember(self.home,URL)

    def command(self,*args):
        self.calls.append(args)
        if 'show-user' in args:return self.linger
        if 'enable-linger' in args:self.linger='yes'
        if 'FragmentPath' in args:return str(self.path)
        if 'is-enabled' in args:return 'enabled' if self.link.resolve()==self.path else 'disabled'
        return ''

    def mode(self,enable=None):
        return setup.autostart(self.home,19021,'/usr/bin/python3',enable)

    def test_roundtrip(self):
        self.assertEqual(self.mode(),'manual start')
        self.assertFalse(self.calls)
        self.assertIn('VPS',self.mode(True))
        self.assertIn('VPS',self.mode(True))
        self.assertEqual(self.link.resolve(),self.path)
        self.assertEqual(self.linger,'yes')
        unit = self.path.read_text()
        self.assertIn('DOT_PORT=19021',unit)
        self.assertIn('DOT071_PRIVATE_VIEW=boot',unit)
        self.assertIn(' -IB '+runtime.ENTRY+' --watch',unit)
        self.assertNotIn(URL,unit)
        self.assertNotIn('login',unit)
        boot.stop(self.home,19021,'/usr/bin/python3')
        self.assertIn(('/usr/bin/systemctl','--user','stop',self.path.name),self.calls)
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(self.mode(False),'manual start')
        self.assertFalse(self.path.exists() or self.link.is_symlink())
        self.assertIn(('/usr/bin/systemctl','--user','stop',self.path.name),self.calls)
        self.assertEqual(self.mode(False),'manual start')
        self.assertEqual(self.linger,'yes')

    def test_conflict_rejected(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b'other service')
        self.path.chmod(0o600)
        for value in (True,False):
            with self.assertRaises(setup.Problem):self.mode(value)
        self.assertEqual(self.path.read_bytes(),b'other service')
        self.assertFalse(self.calls)

    def test_no_consent_or_failed_activation(self):
        with patch('builtins.input',side_effect=['yes','no']),self.assertRaises(setup.Problem):
            self.mode(True)
        self.assertFalse(self.path.exists())
        with patch.object(boot,'verify',side_effect=setup.Problem),self.assertRaises(setup.Problem):
            self.mode(True)
        self.assertFalse(self.path.exists() or self.link.is_symlink())
        self.assertEqual(self.linger,'no')
        with self.assertRaises(setup.Problem):boot.unit(self.home,18861,'/bad%u')


def fixture(verb):
    """Use actual worker code. Replace only the external page, not the driver."""
    import manage
    from playwright.async_api import BrowserType
    runtime.ENTRY = runtime.SERVE = str(HERE)
    if verb == '--watch':
        return runtime.watch(manage.ROOT,manage.port,setup.request)
    assert verb == 'serve'
    old = BrowserType.launch_persistent_context
    async def launch(browser,*args,**kw):
        kw['args'].append('--host-resolver-rules=MAP * ~NOTFOUND')
        kw['service_workers'] = 'block'
        ctx = await old(browser,*args,**kw)
        async def route(req):
            body = ('<button data-testid=profile-button>Fixture</button>'
                    '<form><textarea></textarea><button type=button data-testid=send-button>Send</button></form>')
            if os.environ.get('FIXTURE') == 'expired':
                body = '<button data-testid=login-button>Login</button>'
            if os.environ.get('FIXTURE') == 'pair':
                body += '<script>setTimeout(()=>history.replaceState({},"","/dots/synthetic"),1500)</script>'
            await req.fulfill(content_type='text/html',body=body)
        await ctx.route('**/*',route)
        return ctx
    with patch.object(BrowserType,'launch_persistent_context',launch):
        manage.main('serve')


@unittest.skipUnless(os.getenv('DOT_TEST_PRIVATE_XVFB')=='1', 'explicit private synthetic Chrome')
class Supervisor(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(tmp)/'dot'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            self.port = sock.getsockname()[1]
        self.env = dict(HOME=tmp, DOT_HOME=str(self.home), DOT_PORT=str(self.port),
                        TMPDIR=tmp, PATH='/usr/bin:/bin', SSH_CONNECTION='fixture')
        sp.run([sys.executable,'-IB',runtime.SERVE,'setup'],env=self.env,check=True,capture_output=True)
        self.enterContext(patch.multiple(runtime,ENTRY=str(HERE),SERVE=str(HERE)))

    def launch(self,mode,fixture):
        p = sp.Popen([sys.executable,'-IB',HERE,'--watch'],stdin=sp.PIPE,stdout=sp.PIPE,
                     env=dict(self.env,DOT071_PRIVATE_VIEW=mode,FIXTURE=fixture),start_new_session=True)
        def close():
            if p.poll() is None:p.terminate()
            p.wait(20)
            p.stdin.close()
            p.stdout.close()
        self.addCleanup(close)
        if mode!='boot':
            p.stdin.write(b'private-display\n')
            p.stdin.flush()
        return p

    def line(self,p):
        self.assertTrue(select.select([p.stdout],[],[],20)[0])
        line = p.stdout.readline()
        self.assertTrue(line)
        return line

    def wait(self,p):
        until = time.monotonic()+25
        while time.monotonic()<until and p.poll() is None:
            if runtime.owner(self.home,self.port):return
            time.sleep(.15)
        self.fail('supervisor failed: '+str(runtime.history(self.home)))

    def test_manual_pair_boot_stop_no_resend(self):
        p = self.launch('auto','pair')
        self.assertEqual(self.line(p),b'LOGIN\n')
        p.stdin.write(b'S');p.stdin.flush()
        link = self.line(p)
        self.assertTrue(link.startswith(b'http://127.0.0.1:'))
        port = int(link.split(b':')[2].split(b'/')[0])
        self.assertFalse(runtime.owner(self.home,self.port))
        self.wait(p)
        with socket.socket() as s:self.assertNotEqual(s.connect_ex(('127.0.0.1',port)),0)
        p.stdin.close()
        self.assertTrue(setup.health(self.home,self.port)['authorized'])
        self.assertEqual(binding071.saved(self.home)[0],URL)
        runtime.stop(self.home,self.port)
        self.assertEqual(p.wait(10),0)
        self.assertFalse(runtime.owner(self.home,self.port))
        # A normal reboot can restore the page with no terminal and no model
        # turn. Simulate an interrupted delivery only on the following boot.
        p = self.launch('boot','restore')
        p.stdin.close()
        self.wait(p)
        self.assertEqual(setup.health(self.home,self.port)['samples'],0)
        self.assertFalse(select.select([p.stdout],[],[],0)[0])
        runtime.stop(self.home,self.port)
        self.assertEqual(p.wait(10),0)
        marker = self.home/'verify-delivery'
        marker.write_bytes(b'fixture')
        p = self.launch('boot','restore')
        self.wait(p)
        data = setup.request(self.home,self.port)
        self.assertTrue(data['pending_verification'])
        self.assertFalse(data['ready'])
        self.assertEqual(data['samples'],0)
        self.assertTrue(data['authorized'])
        self.assertFalse(select.select([p.stdout],[],[],0)[0])
        runtime.stop(self.home,self.port)
        self.assertEqual(p.wait(10),0)
        self.assertEqual(marker.read_bytes(),b'fixture')
        self.assertFalse(runtime.record(self.home))

    def test_signin_cancel_terminates_private_listener(self):
        for sig in (signal.SIGTERM,signal.SIGKILL,None):
            p = self.launch('auto','idle')
            self.assertEqual(self.line(p),b'LOGIN\n')
            p.stdin.write(b'S');p.stdin.flush()
            port = int(self.line(p).split(b':')[2].split(b'/')[0])
            with socket.create_connection(('127.0.0.1',port),timeout=2):pass
            if sig:p.send_signal(sig)
            else:p.stdin.close()
            self.assertNotEqual(p.wait(18),0)
            with socket.socket() as s:self.assertNotEqual(s.connect_ex(('127.0.0.1',port)),0)
            self.assertFalse(runtime.owner(self.home,self.port))
            self.assertFalse(runtime.record(self.home))
            time.sleep(1)

    def test_boot_without_pairing_never_launches_viewer(self):
        p = self.launch('boot','idle')
        self.assertNotEqual(p.wait(20),0)
        self.assertFalse(p.stdout.read())
        self.assertIn('login_required',[v for _,v in runtime.history(self.home)])
        self.assertFalse(runtime.owner(self.home,self.port))

    def test_existing_pair_suppresses_interactive_link(self):
        binding071.remember(self.home,URL)
        p = self.launch('auto','restore')
        self.wait(p)
        self.assertFalse(select.select([p.stdout],[],[],0)[0])
        self.assertTrue(setup.health(self.home,self.port)['authorized'])
        p.kill()
        p.wait(5)
        until = time.monotonic()+8
        while time.monotonic()<until and runtime.owner(self.home,self.port):time.sleep(.1)
        runtime.available(self.port)
        time.sleep(1)


if __name__ == '__main__' and os.environ.get('FIXTURE') and sys.argv[1:] in (['--watch'],['serve']):
    raise SystemExit(fixture(sys.argv[1]))
