import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'provider061'))
import binding071
import transport


class PortMerge(unittest.TestCase):
    def test_no_test_launch_options(self):
        for path in ('provider061/transport.py', 'windows/chrome_launch.py'):
            source = (ROOT / path).read_text()
            for flag in ('--use-mock-keychain', '--ignore-certificate-errors', '--host-resolver-rules', '--no-sandbox'):
                self.assertNotIn(flag, source, path + ': ' + flag)

    def test_origin_not_from_environment(self):
        url = 'http://127.0.0.1:1234/thread'
        with patch.dict(os.environ, DOT_PROVIDER_TEST='1', DOT_PROVIDER_TEST_PAGE=url):
            self.assertFalse(binding071.allowed(url))
            self.assertTrue(binding071.allowed('https://chatgpt.com/dots/abc'))

    def test_native_dispatch(self):
        async def exercise(platform):
            browser = transport.Browser()
            driver = AsyncMock()
            start = AsyncMock(return_value=driver)
            launch = AsyncMock()
            darwin = AsyncMock()
            with patch('playwright.async_api.async_playwright') as factory, \
                    patch.object(binding071, 'connect', new_callable=AsyncMock) as connect, \
                    patch.object(browser, '_start_darwin', darwin), \
                    patch.dict(sys.modules, {'windows.chrome_launch': type('Stub', (), {'launch_persistent': launch})}), \
                    patch.object(sys, 'platform', platform):
                factory.return_value.start = start
                await browser.start(Path('test'))
                self.assertEqual(darwin.await_count, int(platform == 'darwin'))
                self.assertEqual(launch.await_count, int(platform == 'win32'))
                self.assertEqual(driver.chromium.launch_persistent_context.await_count, int(platform == 'linux'))
                connect.assert_awaited_once()
        for platform in ('linux', 'darwin', 'win32'):
            asyncio.run(exercise(platform))

    def test_temporary_binding_closed_before_replace(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            if sys.platform == 'win32':
                from windows.win_os import ensure_private_dir
                root = ensure_private_dir(root / 'binding')
            original = os.replace
            def replace(source, target):
                if Path('/proc/self/fd').is_dir():
                    for entry in Path('/proc/self/fd').iterdir():
                        self.assertNotEqual(entry.resolve(), Path(source))
                original(source, target)
            with patch.object(os, 'replace', replace):
                binding071.remember(root, 'https://chatgpt.com/dots/abc')
            self.assertEqual(binding071.saved(root)[0], 'https://chatgpt.com/dots/abc')

    def test_windows_stop_never_selects_by_substring(self):
        source = (ROOT / 'windows/provider.py').read_text()
        for forbidden in ('Stop-Process', 'terminate_pid(', 'CommandLine.Contains'):
            self.assertNotIn(forbidden, source, forbidden)
        self.assertIn('stop_request', source)

    def test_private_status_never_redirects(self):
        source = (ROOT / 'windows/cli.py').read_text()
        self.assertNotIn('urlopen(req', source, 'redirects must not receive the bearer')
        self.assertLess(source.index('require_peer('), source.index('conn.request('))

    def test_atomic_json_cleans_on_failure(self):
        import core
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / 'data.json'
            with self.assertRaises(ValueError):
                core.atomic_json(target, {'bad': float('nan')})
            self.assertEqual(list(target.parent.iterdir()), [])

    def test_installer_cannot_delete_a_prefix(self):
        source = (ROOT / 'install074.sh').read_text()
        self.assertNotIn('rm -rf', source)
        self.assertNotIn('DOT_INSTALL_PREFIX', source)
        self.assertIn('.dot074-owned', source)

    def test_installed_venv_is_used(self):
        source = (ROOT / 'dot-sandbox').read_text()
        self.assertIn('.venv074/bin/python', source)
        self.assertIn('.dot074-owned', source)

    def test_win_exclusive_owner(self):
        code = (ROOT / 'windows/provider.py').read_text()
        for required in ('ExclusiveLock(', 'private_key(', 'invalid owner marker'):
            self.assertIn(required, code, required)

    def test_win_instance_identity(self):
        cli = (ROOT / 'windows/cli.py').read_text()
        self.assertIn('provider.validate_instance(home', cli)
        self.assertNotIn('key_path.read_text', cli)

    def test_installer_consent_first(self):
        code = (ROOT / 'windows/Install-DotSandbox.ps1').read_text()
        self.assertNotIn('New-Item', code.partition('Consent to')[0])
        self.assertLess(code.index('init-root'), code.index('$venv ='))

    def test_darwin_open_fd_not_lock(self):
        from darwin074 import runtime
        with tempfile.TemporaryDirectory() as name, patch.object(runtime.proc, 'uid_pids', return_value=[123]), patch.object(runtime.proc, 'holds_path', return_value=True):
            self.assertIsNone(runtime.holder(Path(name)))

    def test_boundary_before_terminal_yield(self):
        code = (ROOT / 'provider061/transport.py').read_text().split('async def _submit',1)[1]
        self.assertIn('.reply(', code)
        self.assertLess(code.index('await self._remember_boundary'), code.index('yield text'))

    def test_driver_stop_error_closes_lease(self):
        from unittest.mock import Mock
        obj = transport.Browser()
        obj.lease = Mock()
        obj.driver = AsyncMock()
        obj.driver.stop.side_effect = RuntimeError('simulated stop failure')
        with self.assertRaises(RuntimeError):
            asyncio.run(obj.close())
        obj.lease.close.assert_called_once()

    def test_status_not_writing_plist(self):
        from darwin074 import runtime
        with tempfile.TemporaryDirectory() as name, patch.object(runtime.launchd, 'validate') as check, patch.object(runtime.launchd, 'agents_dir', return_value=Path(name)):
            self.assertFalse(runtime.desktop(Path(name), 18861))
            check.assert_not_called()

    def test_hermes_external_model(self):
        import manage
        for args in (['chat','--model=other-provider'], ['chat','--provider','other'], ['chat','--model','other']):
            self.assertEqual(manage.hermes_args(args), args)

    def test_export_not_execution(self):
        code = (ROOT / 'windows/sandbox.py').read_text()
        self.assertNotIn('execute_task(',code.split('def export_patch',1)[1])
        self.assertIn('"--distribution"',code)

    def test_browser_history_and_tamper(self):
        from playwright.async_api import async_playwright
        import existing073
        async def exercise():
            with tempfile.TemporaryDirectory() as name:
                root = Path(name)
                async with async_playwright() as pw:
                    launch = {'headless': True, 'args': ['--host-resolver-rules=MAP * ~NOTFOUND']}
                    if sys.platform == 'win32':
                        exe = os.environ.get('DOT_WIN_CHROME')
                        if not exe or not Path(exe).is_file():
                            self.skipTest('dedicated Chrome for Testing is not available')
                        launch['executable_path'] = exe
                    else:
                        launch['channel'] = 'chrome'
                    context = await pw.chromium.launch_persistent_context(str(root/'browser'), **launch)
                    try:
                        page = context.pages[0]
                        await page.route('**/*', lambda route: route.fulfill(status=200,content_type='text/html',body='<html><body></body></html>'))
                        await page.goto('http://127.0.0.1:39101/thread')
                        obj = transport.Browser()
                        obj.page, obj.binding_root, obj.fresh = page, root, True
                        obj._prior, _ = await existing073.capture(page, fresh=True)
                        await page.evaluate("""() => {document.body.innerHTML='<article data-message-id="1" data-message-author-role="user">hello</article><article data-message-id="2" data-message-author-role="assistant">B01|answer|E01</article>'}""")
                        await obj._remember_boundary('hello','B01|answer|E01')
                        marker = root / 'existing-boundary'
                        saved = marker.read_bytes()
                        self.assertEqual(len(saved),64)
                        await page.evaluate("document.querySelector('article').textContent='unexpected'")
                        with self.assertRaises(transport.TransportError):
                            await obj._remember_boundary('hello','B01|answer|E01')
                        self.assertEqual(marker.read_bytes(),saved)
                        await obj._prior.dispose()
                        await page.evaluate("document.body.replaceChildren()")
                        obj._prior, _ = await existing073.capture(page, fresh=True)
                        await page.evaluate("""() => {document.body.innerHTML='<article data-message-id="a" data-dot-quote-author="You"><div data-dot-selectable-message>hello</div></article><article data-message-id="b" data-dot-message="true" data-dot-quote-author="dot"><div data-dot-selectable-message>B02|fresh|E02</div></article>'}""")
                        await obj._remember_boundary('hello','B02|fresh|E02')
                        self.assertNotEqual(marker.read_bytes(), saved)
                    finally:
                        await context.close()
        asyncio.run(exercise())

    def test_stage_manifest_and_nonexecuting_export(self):
        import importlib.util, types, json
        fake = types.ModuleType('windows.win_os')
        fake.reject_reparse = lambda p: p
        fake.ensure_private_dir = lambda p: p
        fake.atomic_write = lambda p, data: p.write_bytes(data) if isinstance(data,bytes) else p.write_text(data)
        mod = types.ModuleType('windows.preflight')
        mod.classify_wsl = lambda: self.fail('unexpected execution')
        with patch.dict(sys.modules, {'windows.win_os': fake,'windows.preflight':mod}):
            spec = importlib.util.spec_from_file_location('windows.staging074', ROOT/'windows/sandbox.py')
            assert spec is not None and spec.loader is not None
            sandbox = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sandbox)
            with tempfile.TemporaryDirectory() as name:
                root = Path(name).resolve()
                for n in ('a','b','out'):(root/n).mkdir()
                f = root/'b'/'example.txt'
                f.write_bytes(b'code')
                sandbox.stage_files(root/'b',['example.txt'],root/'a')
                first = sandbox.plan_wsl_copy(root/'a')
                self.assertNotEqual(first['linux_dest'],sandbox.plan_wsl_copy(root/'a')['linux_dest'])
                self.assertTrue(sandbox._archive(root/'a'))
                (root/'a'/'example.txt').write_bytes(b'changed')
                with self.assertRaises(ValueError):sandbox._archive(root/'a')
                sandbox.export_patch(root/'a',root/'b',root/'out')
                self.assertFalse(json.loads((root/'out'/'result.json').read_text())['verified'])

    def test_exact_windows_command(self):
        import importlib.util, types, subprocess
        from unittest.mock import Mock
        api = types.ModuleType('windows.win_os')
        api.require_unique_loopback = Mock()
        api.process_start_token = lambda pid: 123
        api.process_image = lambda pid: sys.executable
        api.atomic_write = api.ensure_private_dir = Mock()
        with patch.dict(sys.modules, {'windows.win_os': api}):
            spec = importlib.util.spec_from_file_location('windows.subject', ROOT/'windows/provider.py')
            assert spec is not None and spec.loader is not None
            subject = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(subject)
            home = ROOT/'private home'
            script = ROOT/'windows/cli.py'
            inst = dict(home=str(home),launcher=str(script),pid=12345,start=123,port=18861)
            args = ['-I','-B',str(script),'provider','serve','--home', str(home)]
            api.process_command_line = lambda pid: subprocess.list2cmdline([sys.executable,*args])
            self.assertEqual(subject.validate_instance(home,inst),12345)
            api.process_command_line = lambda pid: subprocess.list2cmdline([sys.executable,'-c','pass',*args])
            with self.assertRaises(RuntimeError):subject.validate_instance(home,inst)
            # Python 3.12 virtual environments always quote the interpreter.
            api.process_command_line = lambda pid: f'"{sys.executable}" ' + subprocess.list2cmdline(args)
            self.assertEqual(subject.validate_instance(home,inst),12345)
            api.process_command_line = lambda pid: f'"{sys.executable}" -c pass ' + subprocess.list2cmdline(args)
            with self.assertRaises(RuntimeError):subject.validate_instance(home,inst)

    def test_record_owner_with_extra_reader(self):
        if sys.platform != 'darwin':
            self.skipTest('fcntl lock ownership is Darwin-only')
        from darwin074 import runtime
        import subprocess
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/'supervisor.lock'
            path.touch(mode=0o600)
            worker = "from darwin074.runtime import ownership;from pathlib import Path;import sys\nwith ownership(Path(sys.argv[1])):print('ready',flush=True);input()"
            with subprocess.Popen([sys.executable,'-c',worker,str(path)], stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as proc:
                try:
                    self.assertEqual(proc.stdout.readline().strip(), 'ready')
                    with path.open('rb'):
                        self.assertEqual(runtime.holder(path),proc.pid)
                        self.assertNotEqual(runtime.holder(path),os.getpid())
                finally:
                    if proc.poll() is None:proc.communicate('stop\n',timeout=5)
            self.assertIsNone(runtime.holder(path))
