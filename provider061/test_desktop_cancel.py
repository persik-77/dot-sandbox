import asyncio
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

from aiohttp.test_utils import AioHTTPTestCase
import performance070 as perf
from server import app, MODELS
from transport import Desktop, TransportError


class Cancel(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.d = d = Desktop('fixture')
        perf.bind_state(d, self.root)
        self.headers = {'Authorization': 'Bearer '+'e'*48, 'Idempotency-Key':'first'}
        self.body = dict(model=next(iter(MODELS)), messages=[{'role':'user','content':'hello'}])
        self.pastes = []
        self.keys = []
        d.guard = Mock()
        d.locate = lambda: d.url_hash
        d.click_area = Mock()
        d.put = lambda text: setattr(self, 'clip', text)
        d.get = lambda: self.clip.strip()
        d._clipboard_owner = lambda: 17
        self.draft = ''
        d.selected = lambda **kw: self.draft
        d.raw_clipboard = lambda: self.draft
        def key(*args):
            self.keys.append(args)
            if args == ('key','ctrl+v'):
                self.draft += self.clip
                self.pastes.append(self.clip)
                d.cancel.set()
            if args == ('key','BackSpace'):
                self.draft = ''
        d.x = key
        return app(self.root, 'e'*48, d)

    async def post(self):
        return await self.client.post('/v1/chat/completions',json=self.body,headers=self.headers)

    async def stage(self):
        r = await self.client.get('/v1/requests/first', headers=self.headers)
        return (await r.json())['stage']

    async def test_cancel_mid_paste(self):
        self.body['messages'][0]['content'] = 'x'*5000
        with patch('transport.sleep'):
            await self.post()
        self.assertEqual(len(self.pastes),1)
        self.assertNotIn(('key','Return'),self.keys)
        self.assertEqual(self.draft,'')
        self.assertEqual(await self.stage(),'unsent')

    async def test_edited_prefix_is_not_deleted(self):
        self.d.raw_clipboard = lambda: self.draft+' '
        self.body['messages'][0]['content'] = 'x'*5000
        with patch('transport.sleep'):
            await self.post()
        self.assertNotIn(('key','BackSpace'),self.keys)
        self.assertEqual(await self.stage(),'unknown')

    async def test_foreign_draft(self):
        self.draft='leave this alone'
        await self.post()
        self.assertEqual(self.draft,'leave this alone')
        self.assertFalse(self.keys)
        self.assertEqual(await self.stage(),'unsent')

    def interrupt(self, response):
        d = self.d
        def send(prompt):
            perf.sending(d)
            d.submitted_at=time.monotonic()
            self.pastes.append(prompt)
            d.cancel.set()
        d.send = send
        d.read = lambda: response(perf.stats(d).tags[-1])

    async def test_cancel_between_fence_and_return(self):
        d = self.d
        d.x = Mock(side_effect=lambda *a: setattr(self, 'draft', self.clip if a==('key','ctrl+v') else ''))
        original = perf.sending
        def fence(driver):
            original(driver)
            driver.cancel.set()
        with patch('transport.perf.sending', fence), patch('transport.sleep'):
            await self.post()
        self.assertNotIn((('key','Return'),{}),d.x.call_args_list)
        self.assertFalse((self.root/'verify-delivery').exists())
        self.assertEqual(await self.stage(),'unsent')
        self.assertEqual(self.draft,'')

    async def test_return_error_remains_ambiguous(self):
        d = self.d
        def press(*a):
            if a==('key','ctrl+v'):self.draft=self.clip
            if a==('key','Return'):
                d.cancel.set()
                raise TransportError('unknown result')
        d.x=press
        with patch('transport.sleep'):
            await self.post()
        self.assertTrue((self.root/'verify-delivery').exists())
        self.assertEqual(await self.stage(),'unknown')

    async def test_reader_cancel_during_settlement(self):
        def delayed(tag):
            time.sleep(.2)
            return 'B'+tag+'|worker|done|E'+tag
        self.interrupt(delayed)
        await self.post()
        self.assertEqual(await self.stage(),'failed')
        self.assertFalse((self.root/'verify-delivery').exists())
        self.assertEqual(len(self.pastes),1)

    async def test_exact_terminal_does_not_replay(self):
        self.interrupt(lambda tag: 'B'+tag+'|worker|done|E'+tag)
        await self.post()
        self.assertEqual(await self.stage(),'failed')
        self.assertFalse(perf.stats(self.d).pending)
        self.assertFalse((self.root/'verify-delivery').exists())
        self.assertEqual((await self.post()).status,409)
        self.assertEqual(len(self.pastes),1)
        self.headers['Idempotency-Key']='different'
        self.body['messages'][0]['content']='next'
        await self.post()
        self.assertEqual(len(self.pastes),2)

    async def test_unknown_stays_blocked(self):
        self.interrupt(lambda tag:'Bother|worker|done|Eother')
        with patch.object(Desktop,'recovery_reads',1,create=True):
            await self.post()
        self.assertTrue((self.root/'verify-delivery').exists())
        self.assertEqual(await self.stage(),'unknown')
        self.headers['Idempotency-Key']='different'
        self.assertEqual((await self.post()).status,409)
        self.assertEqual(len(self.pastes),1)

    async def test_mismatch_and_duplicate_marker_stay_blocked(self):
        self.interrupt(lambda tag: ('B'+tag+'|worker|done|E'+tag)*2)
        await self.post()
        self.assertEqual(await self.stage(),'unknown')
        self.assertTrue(perf.stats(self.d).pending)
