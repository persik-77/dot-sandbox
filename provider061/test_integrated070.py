"""Exercise the assembled plugins, not the individual protocol doubles."""
import asyncio, json, os, tempfile, threading, unittest
import ntboot
from unittest.mock import patch
from aiohttp.test_utils import AioHTTPTestCase
import documents070, manage, server, transport, vision070
import performance070 as perf
from test_core070 import Driver, file, image, txt, user
from test_docs070_pdf import pdf
from test_vision070_browser import marker, PAGE


class Runtime(unittest.TestCase):
    def test_db_crash_fence_and_sync(self):
        import subprocess, sys
        from pathlib import Path
        from core070_state import Ledger
        with tempfile.TemporaryDirectory() as root:
            subprocess.run([sys.executable,'-IB','-c',
                'import sys,os;sys.path.insert(0,sys.argv[1]);from core070_state import Ledger;'
                'db=Ledger(sys.argv[2]);db.enqueue("k","s","d","tag");db.stage("k","sending");os._exit(0)',
                str(Path(__file__).parent),root],check=True)
            db=Ledger(root)
            try:
                self.assertTrue(db.blocked())
                self.assertEqual(db.status('k','s')['stage'],'unknown')
                self.assertEqual(db.one('PRAGMA journal_mode')[0],'wal')
                self.assertGreaterEqual(db.one('PRAGMA synchronous')[0],2)
            finally:db.db.close()

    def test_prefix_fast_path_is_identical(self):
        for content in ['plain text '*300,'😀 \n escaped " and \\ backslash'*8,'{}: []', 'one | two']:
            for ascii_only in (True,False):
                raw=json.dumps(dict(content=content),ensure_ascii=ascii_only)
                stream=server.ContentPrefix()
                for i in range(1,len(raw)+1):
                    self.assertEqual(stream(raw[:i]),server.text_prefix(raw[:i]))
                self.assertEqual(stream(raw),content)
        self.assertEqual(server.ContentPrefix()('{"calls":[{"name":"x"}]}'),'')


class Combined(AioHTTPTestCase):
    async def get_application(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.k = 'k'*32
        self.h = {'Authorization':'Bearer '+self.k,'X-Dot-Binding':'a'}
        self.driver = Driver()
        api = server.app(tmp.name, self.k, self.driver)
        manage.instrument(api, self.driver)
        return api

    async def post(self, parts, headers=None, **options):
        body = dict(model='gpt-6.2-astra', reasoning_effort='high',messages=[user(parts)])
        body.update(options)
        return await self.client.post('/v1/chat/completions',headers={**self.h,**(headers or {})},json=body)

    async def test_real_mixed_order_resume_and_effort_cache(self):
        pic = image(marker(True,'PNG')[0])
        doc = file('a/report.pdf',pdf(['TEXT'], 'OMEGA 742'))
        parts = [txt('compare'),file('src/a.js',b'const x=1;'),pic,doc,file('a.csv',b'val\n11\n')]
        res = await self.post(parts)
        self.assertEqual(res.status,200,await res.text())
        obj = await res.json()
        q, batch = self.driver.sent[-1]
        self.assertIsNotNone(batch[0].scope)
        with batch[0].scope.active():
            vision070.validate_images(batch)
        self.assertEqual(len(batch),2)
        self.assertEqual(obj['dot']['attachments'][2]['images'],[2])
        for term in ('src/a.js','a/report.pdf | page 1','OMEGA 742','a.csv','Vision #2'):
            self.assertIn(term,q)
        self.assertNotIn('base64,',q)
        r = await self.post('where?',{'X-Dot-Resume':obj['id']})
        self.assertTrue((await r.json())['dot']['resumed'])
        self.assertIsNone(self.driver.sent[-1][1])
        r = await self.post([parts[1]],reasoning_effort='max')
        self.assertFalse((await r.json())['dot']['attachments'][0]['cached'])

    async def test_six_including_scans_before_prepare(self):
        pic = image(marker(True,'PNG')[0])
        with patch.object(vision070,'prepare_image',wraps=vision070.prepare_image) as prep:
            for extra in (pic,file('p.pdf',pdf([''],'OMEGA 742'))):
                self.assertEqual((await self.post([pic]*6+[extra])).status,413)
            prep.assert_not_called()
        self.assertFalse(self.driver.sent)

    async def test_failed_batch_not_cached(self):
        first = file('a.txt',b'first')
        self.assertEqual((await self.post([first,file('b.pdf',b'bad')])).status,422)
        res = await self.post([first])
        self.assertFalse((await res.json())['dot']['attachments'][0]['cached'])

    async def test_cancel_reaches_parser(self):
        entered, stopped = threading.Event(),threading.Event()
        def extract(name, data, *, cancel=None):
            entered.set()
            if cancel and cancel.wait(2):stopped.set()
            raise InterruptedError()
        with patch.object(documents070,'extract',extract):
            task = asyncio.create_task(self.post([file('a.txt')],{'Idempotency-Key':'work'}))
            self.assertTrue(await asyncio.to_thread(entered.wait,2))
            await self.client.delete('/v1/requests/work',headers=self.h)
            self.assertEqual((await asyncio.wait_for(task,1)).status,503)
            self.assertTrue(await asyncio.to_thread(stopped.wait,1))
        self.assertFalse(self.driver.sent)

    async def test_parallel_parse_order(self):
        barrier = threading.Barrier(2,timeout=2)
        impl = documents070.extract
        def extract(name,data,*,cancel=None):
            barrier.wait()
            return impl(name,data,cancel=cancel)
        with patch.object(documents070,'extract',extract):
            result = await self.post([file(n) for n in ('a.txt','b.txt','c.txt','d.txt')])
        self.assertEqual(result.status,200,await result.text())
        self.assertEqual([x['filename'] for x in (await result.json())['dot']['attachments']],['a.txt','b.txt','c.txt','d.txt'])

    async def test_image_acl_and_no_store(self):
        pic = image(marker(False,'PNG')[0])
        with patch.object(vision070,'_render',wraps=vision070._render) as decode:
            for binding in ('a','a','b','b'):
                self.assertEqual((await self.post([pic],{'X-Dot-Binding':binding})).status,200)
            self.assertEqual(decode.call_count,2)
            saved=self.driver.sent[-1][1][0].scope
            self.assertEqual((await self.client.delete('/v1/context',headers={**self.h,'X-Dot-Binding':'b'})).status,200)
            with self.assertRaises(vision070.VisionError):saved.check()
            self.assertEqual((await self.post([pic],{'X-Dot-Binding':'b'})).status,200)
            self.assertEqual((await self.post([pic],{'X-Dot-Binding':'b'},store=False)).status,200)
            self.assertEqual(decode.call_count,4)

    async def test_pdf_retrieval_exact_locator(self):
        pages=['padding page 199 '+('x '*74)+str(i) for i in range(1,201)]
        pages[198]='unique target'
        with patch.object(documents070,'_run',wraps=documents070._run) as parse:
            first=await self.post([txt('overview'),file('a.pdf',pdf(pages))])
            self.assertEqual(first.status,200,await first.text())
            reply=await self.post('what is on page 199?',{'X-Dot-Resume':(await first.json())['id']})
            self.assertEqual(reply.status,200,await reply.text())
            q=self.driver.sent[-1][0]
            self.assertTrue('[a.pdf | page 199]' in q and 'unique target' in q)
            self.assertNotIn('[a.pdf | page 1]',q)
            self.assertEqual(parse.call_count,1)

    async def test_shared_prepared_source_bytes(self):
        pic=image(marker(True,'PNG')[0]); real=vision070.prepare_image
        def loaded(url):
            value=real(url);setattr(value,'source_size',6<<20)
            return value
        with patch.object(vision070,'prepare_image',loaded):
            self.assertEqual((await self.post([pic]*3)).status,413)
        self.assertFalse(self.driver.sent)

    async def test_doctor_modes_and_authorization(self):
        with patch.object(manage,'port',self.client.server.port):
            health = await asyncio.to_thread(manage.doctor,self.k)
            self.assertTrue(health['server'])
            self.assertIn('low',health['requested_profiles']['gpt-6.2-astra'])
            self.assertEqual(health['confirmed_profiles'],'not_checked')
            self.assertNotIn(self.k,json.dumps(health))
            self.assertEqual((await asyncio.to_thread(manage.doctor,'z'*32))['last_error'],'unauthorized')
        self.assertFalse(self.driver.sent)


if os.getenv('DOT_TEST_LOCAL_CHROME')=='1':
    class DraftGuard(unittest.IsolatedAsyncioTestCase):
        async def test_card_removed_after_upload_before_submit(self):
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                b=await pw.chromium.launch(**ntboot.launch_browser(),args=['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
                try:
                    d=transport.Browser();d.url='https://chatgpt.com/dots/offline';d.page=await b.new_page(service_workers='block')
                    await d.page.route('**/*',lambda r:r.fulfill(content_type='text/html',body=PAGE))
                    await d.page.goto(d.url);await d.page.context.set_offline(True)
                    await d.page.fill('textarea','')
                    attach=vision070.attach
                    async def removed(page,images):
                        await attach(page,images)
                        await page.evaluate("tray.replaceChildren();files.value=''")
                    perf.begin(d,'tag')
                    with patch.object(vision070,'attach',removed):
                        with self.assertRaises(transport.TransportError):
                            await d._submit('hello',[vision070.prepare_image(marker(True,'PNG')[0])],asyncio.Event(),'tag')
                    self.assertEqual(await d.page.evaluate('sends.length'),0)
                finally:await b.close()

        async def test_residual_card_without_filelist(self):
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser=await pw.chromium.launch(**ntboot.launch_browser(),args=['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'])
                try:
                    d=transport.Browser();d.page=await browser.new_page(offline=True,service_workers='block')
                    await d.page.set_content(PAGE)
                    await d.page.evaluate('''() => {tray.innerHTML='<div data-testid="composer-attachment">old</div>'; }''')
                    self.assertTrue(await d.has_attachments())
                finally:await browser.close()
