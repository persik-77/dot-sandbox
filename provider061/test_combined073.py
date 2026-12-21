"""Synthetic authenticated requests, real ledger, no listener, browser or threads."""
import asyncio
import contextlib
import base64
import io
import json
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import make_mocked_request
import manage
import performance070 as perf
import server
import transport
from test_context073 import CHAT, inline, photo, text, user
from test_docs070_pdf import pdf
from test_media073 import SyntheticRoute, clip, images, uri


class Combined(unittest.IsolatedAsyncioTestCase):
    d: Any

    async def asyncSetUp(self):
        self.enterContext(patch.object(asyncio, 'to_thread', inline))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        d: Any = transport.Browser()
        self.d = d
        d.url = 'https://chatgpt.com/dots/fixture'
        d.bound_page = d.page = Mock(url=d.url)
        d.page.is_closed.return_value = False
        d.context = Mock(pages=[d.page])
        d.guard = AsyncMock()
        d.has_attachments = AsyncMock(return_value=False)
        self.editor = editor = AsyncMock()
        editor.count.return_value = 1
        self.node = editor.element_handle.return_value
        self.node.evaluate.return_value = True
        d.page.locator.return_value = editor
        d.page.evaluate = AsyncMock(return_value=False)
        d.probe = AsyncMock()
        self.headers = {'Host':'localhost','Authorization':'Bearer '+'a'*48,'X-Dot-Binding':'main'}
        self.route = SyntheticRoute()
        self.turns = []
        self.frames = []
        self.open()

    def open(self, **kw):
        perf.bind_state(self.d,self.root)
        self.api = server.app(self.root,'a'*48,self.d,**kw)
        manage.instrument(self.api,self.d)
        self.api.freeze()
        self.addAsyncCleanup(self.api.cleanup)

    async def request(self, content=None, claim=None, path=CHAT, headers=None, **kw):
        h = {**self.headers, **(headers or {})}
        if claim:h['Idempotency-Key'] = claim
        req: Any = make_mocked_request('GET' if content is None else 'POST',path,headers=h,app=self.api)
        req.transport.is_closing.return_value = False
        if content is not None:
            body = dict(model='gpt-6.2-astra', reasoning_effort='ultra', messages=[user(content)])
            req._read_bytes = json.dumps(dict(body,**kw)).encode()
        self.frames = []
        req._payload_writer.write = AsyncMock(side_effect=self.frames.append)
        res = await self.api._handle(req)
        self.status = res.status
        if isinstance(res,server.web.Response):
            if res.status >= 400:self.assertEqual(res.headers['x-should-retry'],'false')
            assert isinstance(res.body,bytes)
            return json.loads(res.body)
        self.assertEqual(self.frames[-1],b'data: [DONE]\n\n')
        return json.loads(self.frames[-2][6:])

    async def state(self, claim):
        return await self.request(path='/v1/requests/'+claim)

    async def test_png_draft_trace_ambiguous_never_replayed_even_after_restart(self):
        png = photo(45)
        self.assertTrue(5900 < len(base64.b64decode(png['image_url']['url'].split(',')[1])) < 6500)
        clock = 100.
        original = server.inputs.render
        async def render(*args, **kw):
            nonlocal clock
            result = await original(*args,**kw)
            clock = 102.219
            return result
        def at_driver(*args, **kwargs):
            nonlocal clock
            clock = 102.366
            return build(*args, **kwargs)
        build = server.prompt
        # No positive proof of refusal: renderer lost while checking/filling.
        self.d.page.evaluate.side_effect = [False,ConnectionError('draft')]
        with patch.object(perf,'time',monotonic=lambda:clock), patch.object(server,'prompt',at_driver), \
             patch.object(server.inputs,'render',render), self.assertLogs(level='WARNING'):
            await self.request([png],'lost')
        self.assertEqual(self.status,409)
        # A later read-only probe seeing a draft cannot prove whose it was.
        login,edit,stop,profile = [AsyncMock() for _ in range(4)]
        login.count.return_value = stop.count.return_value = 0
        edit.count.return_value = profile.count.return_value = 1
        edit.is_editable.return_value = True
        edit.evaluate.return_value = False
        self.d.probe = transport.Browser.probe.__get__(self.d)
        self.d.page.locator.side_effect = [login,edit,stop,profile]
        self.d.page.evaluate.side_effect = [True]
        health = await self.request(path='/health')
        self.assertTrue(health['pending_verification'])
        self.assertEqual(health['last_error'],'draft')
        self.assertFalse(health['ready'])
        t = health['last_ms']
        self.assertEqual((t['attachments'],t['before_driver'],t['upload'],t['transfer']),(2219,2366,None,None))
        await self.api.cleanup()
        self.open()
        state = await self.state('lost')
        self.assertEqual((state['stage'],state['attempts']),('unknown',1))
        for claim in ('lost','new'):
            await self.request([png],claim)
            self.assertEqual(self.status,409)
        self.assertEqual(self.d.page.evaluate.await_count,3)
        self.assertEqual((await self.state('lost'))['attempts'],1)

    async def test_foreign_draft_is_a_refusal_not_a_lost_click(self):
        self.node.evaluate.return_value = False
        for dirty in (False,True):
            self.d.has_attachments.return_value = dirty
            claim = 'draft'+str(dirty)
            reply = await self.request([text('question'),photo(45)],claim,stream=True)
            self.assertEqual(self.status,409)
            self.assertFalse(self.frames)
            self.assertEqual(reply['error']['code'],'composer_occupied')
            state = await self.state(claim)
            self.assertEqual((state['stage'],state['attempts']),('unsent',1))
            health = await self.request(path='/health')
            self.assertFalse(health['pending_verification'])
            self.assertFalse(health['ready'])
            self.assertEqual(health['last_error'],'draft')
            self.assertIsNone(health['last_ms']['upload'])
        self.assertEqual(self.d.page.evaluate.await_count,2)
        self.assertTrue(all('includes(mark)' in c.args[0] and 'insertText' not in c.args[0]
                            for c in self.d.page.evaluate.call_args_list))

    def picker(self, verdict):
        self.d.page.evaluate.side_effect = [False,True,'clean',verdict]
        picker,root,edit = AsyncMock(),AsyncMock(),AsyncMock()
        edit.count.return_value = 1
        root.query_selector_all.return_value = [picker]
        edit.element_handle.return_value.evaluate_handle.return_value.as_element = Mock(return_value=root)
        self.d.page.locator.side_effect = [self.editor,edit]
        return picker

    async def test_withdraw_only_intact_own_text_before_handoff(self):
        picker = self.picker('wrong')
        lease = self.node.evaluate_handle.return_value
        lease.evaluate.return_value = True
        reply = await self.request([photo(45)],'own')
        self.assertEqual(self.status,409)
        self.assertEqual(reply['error']['code'],'attachment_picker_refused')
        self.assertEqual((await self.state('own'))['stage'],'unsent')
        picker.set_input_files.assert_not_called()
        self.assertIs(self.d.page.evaluate.call_args.args[1]['lease'],lease)
        self.assertEqual(lease.evaluate.call_args_list[0].args,('l=>l.withdraw?.()',))
        lease.dispose.assert_awaited_once()
        scripts = [self.node.evaluate_handle.call_args.args[0],self.d.page.evaluate.call_args_list[1].args[0]]
        subprocess.run(['node','--single-threaded',str(Path(__file__).with_name('test_draft073.cjs'))],
                       input=json.dumps(scripts),text=True,check=True,timeout=5)

    async def test_lost_picker_ack_never_withdraws_or_retries(self):
        picker = self.picker('clean')
        picker.set_input_files.side_effect = TimeoutError('PRIVATE')
        lease = self.node.evaluate_handle.return_value
        reply = await self.request([photo(45)],'timeout')
        self.assertEqual(self.status,409)
        self.assertEqual(reply['error']['code'],'attachment_unconfirmed')
        self.assertEqual((await self.state('timeout'))['stage'],'unknown')
        await self.request([photo(45)],'another')
        self.assertEqual(self.status,409)
        picker.set_input_files.assert_awaited_once()
        lease.evaluate.assert_awaited_once_with('l=>l.close?.()')
        self.assertFalse((self.root/'verify-delivery').exists())

    def source(self, values):
        async def submit(prompt,batch,cancel,tag):
            self.turns.append(prompt)
            if batch:await self.route.attach(batch)
            perf.sending(self.d)
        async def change(tag, previous, remaining):
            return 'B'+tag+'|'+values.pop(0)+('' if values else '|E'+tag)
        self.d._submit = submit
        self.d.wait_change = change

    async def test_visible_write_and_collision_before_output(self):
        self.source(['child|A','child|AB'])
        reply = await self.request('hello',stream=True)
        self.assertEqual(reply['dot']['text_deltas'],2)
        times = perf.health(self.d)['last_ms']
        for field in ('first_visible','first_write','ledger_complete','request_end'):
            self.assertIsNotNone(times[field],field)
        self.assertLessEqual(times['first_visible'],times['first_write'])
        with contextlib.closing(sqlite3.connect(self.root/'turns.db')) as db:
            self.assertEqual(db.execute('SELECT result FROM jobs').fetchall(),[(None,)])
        self.source(['child|PRIVATE','child|PRIVATE answer'])
        await self.request('again','new',headers={'X-Dot-Binding':'elsewhere'},stream=True)
        self.assertEqual(self.status,409)
        self.assertFalse(self.frames)
        state = await self.request(path='/v1/requests/new',headers={'X-Dot-Binding':'elsewhere'})
        self.assertEqual(state['stage'],'unknown')

    async def test_second_fragment_waits_for_real_first_write(self):
        self.source(['live|α','live|αβ'])
        read = self.d.wait_change
        async def change(tag, previous, remaining):
            if previous:
                self.assertEqual(json.loads(self.frames[-1][6:])['choices'][0]['delta'],{'content':'α'})
                self.assertNotIn(b'[DONE]',b''.join(self.frames))
            return await read(tag,previous,remaining)
        self.d.wait_change = change
        obj = await self.request('go',stream=True)
        self.assertEqual(obj['dot']['streaming'],'observed-prefixes')
        self.assertIsNone(obj['dot']['confirmed_model'])
        self.assertIn('actual growing helper answer',self.turns[0])

    async def test_stateless_collision_cannot_release_content(self):
        self.source(['same|hello'])
        await self.request('a',store=False)
        self.assertEqual(self.status,200)
        self.source(['same|other'])
        with self.assertLogs(level='WARNING'):
            await self.request('b',store=False,stream=True)
        self.assertEqual(self.status,409)
        self.assertFalse(self.frames)

    @contextmanager
    def grant(self, *, owner, remote, job, turn, cancelled):
        self.assertTrue(owner and remote and job and turn and not cancelled())
        self.assertNotEqual(owner,remote)
        yield self.route.approve,self.route.observe

    async def enable(self):
        await self.api.cleanup()
        self.open(media_route=self.grant)

    async def test_unavailable_or_spoofed_never_dispatch(self):
        for part in (images(),dict(images(),proof=True)):
            await self.request([part],stream=True,approved=True)
            self.assertEqual(self.status,422)
            self.assertFalse(self.frames)
        self.d.guard.assert_not_called()

    async def test_mobile_scan_in_order_then_no_history_reupload(self):
        self.source(['vision|answer'])
        doc = dict(type='file',file=dict(filename='page.pdf',file_data=uri(pdf([''],'OMEGA 742'),'application/pdf')))
        content = [photo(45),text('compare'),doc,photo(24)]
        obj = await self.request(content)
        self.assertEqual(self.status,200)
        info = obj['dot']['attachments']
        self.assertEqual([info[0]['image'],*info[1]['images'],info[2]['image']],[1,2,3])
        self.assertEqual(obj['dot']['visual_input'],'dot_description')
        self.assertIsNone(obj['dot']['confirmed_model'])
        self.assertIn('Vision #2',self.turns[0])
        self.assertIn('OMEGA 742',self.turns[0])
        self.assertNotIn('base64,',self.turns[0])
        self.assertEqual(len(self.route.files),3)
        self.route.files.clear()
        self.source(['vision|follow-up'])
        more = await self.request('again',messages=[user(content),obj['choices'][0]['message'],user('again')])
        self.assertTrue(more['dot']['resumed'])
        self.assertFalse(self.route.files)
        self.assertNotIn('page.pdf',self.turns[1])

    async def test_ordered_batch_is_buffered_and_not_replayed(self):
        await self.enable()
        self.source(['new|A','new|ABC'])
        content = [text('before'),images(),text('after')]
        obj = await self.request(content,'batch',stream=True)
        self.assertEqual(self.status,200)
        self.assertEqual(obj['dot']['text_deltas'],1)
        self.assertEqual(obj['dot']['attachments'][0]['coverage'],'child_attested')
        self.assertEqual(obj['dot']['confirmed_effort'],'ultra')
        self.assertEqual(len(self.route.files),4)
        self.assertIn('image_sequence',self.turns[0])
        self.assertNotIn('base64',str(self.turns)+str(obj)+self.out.getvalue())
        await self.request(content,'batch',stream=True)
        self.assertEqual(self.status,409)
        self.assertEqual(len(self.turns),1)

    async def test_no_proof_no_prefix_or_success(self):
        await self.enable()
        self.route.actual = dict(input='file')
        self.source(['new|PRIVATE','new|PRIVATE answer'])
        reply = await self.request([images()],'bad',stream=True)
        self.assertEqual(self.status,409)
        self.assertFalse(self.frames)
        self.assertNotIn('PRIVATE',str(reply)+self.out.getvalue())
        self.assertIsNone(perf.health(self.d)['last_ms']['first_visible'])
        self.assertEqual((await self.state('bad'))['stage'],'unknown')

    async def test_silent_channel_requires_exact_child_video(self):
        await self.enable()
        part = dict(type='media073',mode='native_video',sound=False,data=uri(clip(False)))
        self.route = SyntheticRoute('video',False)
        self.route.grants = {'video'}
        self.source(['new|motion'])
        reply = await self.request([part])
        self.assertEqual(self.status,200)
        proof = reply['dot']['attachments'][0]
        self.assertTrue(proof['native_video'])
        self.assertFalse(proof['native_audio'] or proof['contains_audio'])
        self.assertEqual({grant for _,grant in self.route.approved},{'video'})

    async def test_silent_reject_wrong_child(self):
        await self.enable()
        self.route = SyntheticRoute('video',False)
        self.route.actual = dict(input='file')
        self.source(['new|unconfirmed'])
        await self.request([dict(type='media073',mode='native_video',sound=False,data=uri(clip(False)))],stream=True)
        self.assertEqual(self.status,409)
        self.assertFalse(self.frames)

    async def test_no_audio_no_tools(self):
        await self.enable()
        self.route = SyntheticRoute('video',True)
        self.route.actual = dict(audio=False)
        self.source(['new|{"calls":[','new|{"calls":[{"name":"read","arguments":{}}]}'])
        part = dict(type='media073',mode='native_av',sound=True,data=uri(clip()))
        tools = [dict(type='function',function=dict(name='read',parameters={'type':'object'}))]
        reply = await self.request([part],'missing',stream=True,tools=tools)
        self.assertEqual(self.status,409)
        self.assertEqual(reply['error']['code'],'media_unconfirmed')
        self.assertFalse(self.frames)
        self.assertEqual((await self.state('missing'))['stage'],'unknown')
        self.assertEqual(len(self.turns),1)

    async def test_frames_then_resumed_attested_av(self):
        await self.enable()
        raw = uri(clip())
        self.source(['new|frames'])
        part = dict(type='media073',mode='extracted_frames',sound=True,data=raw)
        first = await self.request([part])
        self.assertEqual(self.status,200)
        proof = first['dot']['attachments'][0]
        self.assertEqual(proof['frame_ms'],[0,250,500,750])
        self.assertFalse(proof['native_video'] or proof['native_audio'])
        self.assertEqual([p['mimeType'] for p in self.route.files],['image/png']*4)
        self.route = SyntheticRoute('video',True,'new')
        self.source(['new|answer'])
        obj = await self.request([dict(part,mode='native_av')],headers={'X-Dot-Resume':first['id']})
        self.assertEqual(self.status,200)
        proof = obj['dot']['attachments'][0]
        self.assertTrue(obj['dot']['resumed'])
        self.assertTrue(proof['native_video'] and proof['native_audio'])
        self.assertEqual(proof['child_input'],'video')
        self.assertEqual({grant for _,grant in self.route.approved},{'video','sound'})
        with contextlib.closing(sqlite3.connect(self.root/'turns.db')) as db:
            stored = ' '.join(db.iterdump())
            self.assertEqual(db.execute('SELECT count(result) FROM jobs').fetchone(),(0,))
        for secret in ('base64,',self.route.hashes()[0],raw[100:200]):
            self.assertNotIn(secret,stored+str(self.turns)+self.out.getvalue()+str(obj))

    async def test_reject_mixed_unbound_silent_and_missing_grants(self):
        await self.enable()
        self.source(['new|no'])
        for content,headers in (([photo(12),images()],{}),([images()],{'X-Dot-Binding':'dot-auto'}),
                                ([dict(type='media073',mode='native_video',sound=False,data=uri(clip(False)))],{})):
            await self.request(content,headers=headers)
            self.assertEqual(self.status,422)
        self.route.grants.clear()
        await self.request([images()])
        self.assertEqual(self.status,422)
        self.assertFalse(self.turns)
