import asyncio
import contextlib
import json
import re
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from ds011 import client_lab

ROOT = Path(__file__).resolve().parents[2]
APPLIED = ('def blocked(self, scope=None)' in (ROOT / 'provider061/core070_state.py').read_text()
           and 'def detach(self)' in (ROOT / 'provider061/server.py').read_text())
CLIENT = 'hermes-' + 'd' * 24
OTHER = 'opencode-' + 'e' * 24


def user(text):
    return dict(role='user', content=text)


@unittest.skipUnless(APPLIED, 'Provider R2 wiring not applied')
class ProviderR2(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lab = client_lab.Lab()
        await self.lab.__aenter__()
        self.server = self.lab.server

    async def asyncTearDown(self):
        await self.lab.__aexit__(None, None, None)

    def headers(self, client, key, conversation):
        return self.lab.headers(client, **{'Idempotency-Key': key, 'X-Dot-Conversation': conversation})

    async def post(self, client, key, conversation, text, **extra):
        body = dict(model=self.lab.profiles.MODEL, messages=[user(text)], **extra)
        async with self.lab.session.post(self.lab.base + '/v1/chat/completions',
                                         headers=self.headers(client, key, conversation), json=body) as response:
            return response.status, await response.json(), dict(response.headers)

    async def replay(self, client, key, conversation, text, *, stream):
        headers = self.headers(client, key, conversation)
        body = dict(model=self.lab.profiles.MODEL, messages=[user(text)], stream=stream)
        if not stream:
            return await self.lab.chat(client, [user(text)], headers=headers, stream=False)
        async with self.lab.session.post(self.lab.base + '/v1/chat/completions',
                                         headers=headers, json=body) as response:
            status, payload = response.status, await response.text()
            response_headers = dict(response.headers)
        chunks = [json.loads(line[6:]) for line in payload.splitlines() if line.startswith('data: {')]
        content = ''.join(((chunk.get('choices') or [{}])[0].get('delta') or {}).get('content', '')
                          for chunk in chunks)
        dot = next((chunk['dot'] for chunk in chunks if 'dot' in chunk), {})
        return status, {'choices': [{'message': {'content': content}}], 'dot': dot}, response_headers

    async def wait_for_send(self, marker, timeout=2):
        end = asyncio.get_running_loop().time() + timeout
        while not self.lab.double.send_count(marker) and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(.01)
        self.assertTrue(self.lab.double.send_count(marker), 'transport did not receive the prompt')

    async def wait_for_stage(self, client, key, conversation, expected, timeout=3):
        headers = self.headers(client, key, conversation)
        end = asyncio.get_running_loop().time() + timeout
        state = {}
        while asyncio.get_running_loop().time() < end:
            async with self.lab.session.get(self.lab.base + '/v1/requests/' + key, headers=headers) as response:
                state = await response.json()
            if state.get('stage') == expected:
                return state
            await asyncio.sleep(.02)
        self.fail(f'request did not reach {expected}: {state}')

    async def disconnect(self, client, key, conversation, marker, *, stream):
        headers = self.headers(client, key, conversation)
        body = dict(model=self.lab.profiles.MODEL, messages=[user(marker)], stream=stream)
        task = asyncio.create_task(self.lab.session.post(self.lab.base + '/v1/chat/completions',
                                                         headers=headers, json=body))
        if stream:
            self.lab.double.release.set()
            response = await asyncio.wait_for(task, 2)
            await self.wait_for_send(marker)
            await asyncio.wait_for(response.content.readline(), 2)
            response.close()
        else:
            await self.wait_for_send(marker)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return headers

    async def test_unsupported_parameters_are_400_before_enqueue_for_both_modes(self):
        unsupported = (
            ('logprobs', {'logprobs': True}, 'logprobs'),
            ('top_logprobs', {'top_logprobs': 1}, 'top_logprobs'),
            ('modalities', {'modalities': ['audio']}, 'modalities'),
            ('audio', {'audio': {}}, 'audio'),
            ('numeric-false', {'logprobs': 0}, 'logprobs'),
            ('bool-zero', {'top_logprobs': False}, 'top_logprobs'),
            ('empty', {'modalities': []}, 'modalities'),
        )
        for streaming in (False, True):
            for index, (name, fields, parameter) in enumerate(unsupported):
                key = f'r2-reject-{streaming}-{index}'
                status, doc, headers = await self.post(CLIENT, key, 'r2-reject', 'R2-REJECT', stream=streaming,
                                                       **fields)
                self.assertEqual(status, 400, name)
                self.assertEqual(doc['error']['code'], 'unsupported_parameter')
                self.assertEqual(doc['error']['param'], parameter)
                self.assertIn('remove', doc['error']['message'])
                self.assertEqual(headers['x-should-retry'], 'false')
        self.assertEqual(self.lab.double.sent, [])
        with closing(sqlite3.connect(Path(self.lab.tmp.name) / 'turns.db')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM dispatch070').fetchone()[0], 0)

    async def test_false_logprobs_text_modality_and_zero_top_logprobs_are_supported(self):
        status, doc, _ = await self.post(CLIENT, 'r2-accepted', 'r2-accepted', 'R2-ACCEPTED',
                                         logprobs=False, top_logprobs=0, modalities=['text'])
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.lab.double.send_count('R2-ACCEPTED'), 1)

    async def test_store_false_never_repeats_a_completed_send(self):
        args=(CLIENT,'no-store','no-store','V3-NO-STORE')
        self.assertEqual((await self.post(*args,store=False))[0],200)
        status,doc,_=await self.post(*args,store=False)
        self.assertEqual((status,doc['error']['code']),(409,'replay_unavailable'))
        self.assertEqual(self.lab.double.send_count('V3-NO-STORE'),1)

    async def test_disconnect_drains_and_replays_while_queued_line_gets_its_own_answer(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                marker = 'R2-DRAIN-' + str(streaming)
                key = 'r2-drain-' + str(streaming)
                self.lab.double.delay = .12
                self.lab.double.release.clear()
                await self.disconnect(CLIENT, key, 'r2-drain', marker, stream=streaming)
                other = 'R2-QUEUED-' + str(streaming)
                second = asyncio.create_task(self.lab.chat(OTHER, [user(other)],
                    headers=self.headers(OTHER, 'r2-queued-' + str(streaming), 'r2-queued')))
                await asyncio.sleep(.05)
                queued = self.lab.double.send_count(other) == 0
                self.lab.double.release.set()
                other_status, other_doc, _ = await second
                state = await self.wait_for_stage(CLIENT, key, 'r2-drain', 'complete')
                count_before = self.lab.double.send_count(marker)
                retry_status, retry, _ = await self.replay(CLIENT, key, 'r2-drain', marker, stream=streaming)
                cached = ((retry.get('choices') or [{}])[0].get('message') or {}).get('content')
                original = next(prompt for prompt in self.lab.double.sent if marker in prompt)
                self.assertTrue(queued)
                self.assertEqual(state['stage'], 'complete')
                self.assertEqual(other_status, 200, other_doc)
                other_answer = ((other_doc.get('choices') or [{}])[0].get('message') or {}).get('content', '')
                self.assertIn(other, other_answer)
                other_prompt = next(prompt for prompt in self.lab.double.sent if other in prompt)
                self.assertNotIn(marker, other_prompt)
                self.assertEqual(retry_status, 200, retry)
                self.assertEqual(cached, self.lab.double.answer(original))
                self.assertEqual(retry['dot']['delivery'], 'detached')
                self.assertEqual(count_before, 1)
                self.assertEqual(self.lab.double.send_count(marker), 1)

    async def test_disconnect_at_terminal_frame_still_completes_and_caches(self):
        self.lab.double.release.clear()
        self.lab.double.terminal_release.clear()
        marker, key, conversation = 'R2-TERMINAL', 'r2-terminal', 'r2-terminal'
        headers = self.headers(CLIENT, key, conversation)
        task = asyncio.create_task(self.lab.session.post(self.lab.base + '/v1/chat/completions', headers=headers,
            json=dict(model=self.lab.profiles.MODEL, messages=[user(marker)])))
        await self.wait_for_send(marker)
        self.lab.double.release.set()
        await asyncio.wait_for(self.lab.double.terminal_event.wait(), 2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.lab.double.terminal_release.set()
        await self.wait_for_stage(CLIENT, key, conversation, 'complete')
        status, doc, _ = await self.lab.chat(CLIENT, [user(marker)], headers=headers)
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc['dot']['delivery'], 'detached')
        self.assertEqual(self.lab.double.send_count(marker), 1)

    async def test_disconnect_while_queued_is_cancelled_without_send(self):
        self.lab.double.release.clear()
        first = asyncio.create_task(self.lab.chat(CLIENT, [user('R2-ACTIVE')],
            headers=self.headers(CLIENT, 'r2-active', 'r2-active')))
        await self.wait_for_send('R2-ACTIVE')
        second_headers = self.headers(OTHER, 'r2-queued-cancel', 'r2-queued-cancel')
        queued = asyncio.create_task(self.lab.session.post(self.lab.base + '/v1/chat/completions',
            headers=second_headers, json=dict(model=self.lab.profiles.MODEL, messages=[user('R2-QUEUED-CANCEL')])))
        await asyncio.sleep(.05)
        self.assertEqual(self.lab.double.send_count('R2-QUEUED-CANCEL'), 0)
        queued.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await queued
        self.lab.double.release.set()
        self.assertEqual((await first)[0], 200)
        state = await self.wait_for_stage(OTHER, 'r2-queued-cancel', 'r2-queued-cancel', 'cancelled')
        self.assertEqual(state['stage'], 'cancelled')
        self.assertEqual(state['attempts'], 0)
        self.assertEqual(self.lab.double.send_count('R2-QUEUED-CANCEL'), 0)
        status, doc, _ = await self.post(OTHER, 'r2-queued-cancel', 'r2-queued-cancel',
                                         'R2-QUEUED-CANCEL')
        # v3: even a queued cancellation retires the key.
        self.assertEqual(status, 409, doc)
        self.assertEqual(doc['error']['code'], 'replay_unavailable')
        self.assertEqual(self.lab.double.send_count('R2-QUEUED-CANCEL'), 0)

    async def test_disconnect_after_sending_claim_refuses_same_key_retry(self):
        marker, key, conversation = 'R2-SENDING-CANCEL', 'r2-sending-cancel', 'r2-sending-cancel'
        self.lab.double.mode = 'hold_before_submit'
        self.lab.double.before_submit.clear()
        headers = self.headers(CLIENT, key, conversation)
        task = asyncio.create_task(self.lab.session.post(self.lab.base + '/v1/chat/completions', headers=headers,
            json=dict(model=self.lab.profiles.MODEL, messages=[user(marker)], stream=False)))
        await self.wait_for_stage(CLIENT, key, conversation, 'sending')
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        state = await self.wait_for_stage(CLIENT, key, conversation, 'cancelled')
        self.assertEqual(state['stage'], 'cancelled')
        self.assertEqual(state['attempts'], 1)
        self.assertEqual(self.lab.double.send_count(marker), 0)
        self.lab.double.mode = 'normal'
        self.lab.double.before_submit.set()
        status, doc, _ = await self.post(CLIENT, key, conversation, marker, stream=False)
        self.assertEqual(status, 409, doc)
        self.assertEqual(doc['error']['code'], 'replay_unavailable')
        self.assertEqual(self.lab.double.send_count(marker), 0)
        state = await self.wait_for_stage(CLIENT, key, conversation, 'cancelled')
        self.assertEqual(state['attempts'], 1)

    async def test_owner_cancel_after_detach_is_scoped_and_reconcile_unblocks(self):
        marker, key, conversation = 'R2-OWNER-CANCEL', 'r2-owner-cancel', 'r2-owner-cancel'
        self.lab.double.release.clear()
        headers = await self.disconnect(CLIENT, key, conversation, marker, stream=False)
        async with self.lab.session.delete(self.lab.base + '/v1/requests/' + key, headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())['local_cancelled'])
        await self.wait_for_stage(CLIENT, key, conversation, 'unknown')
        status, error, _ = await self.post(CLIENT, key, conversation, marker, stream=False)
        self.assertEqual(status, 409)
        self.assertEqual(error['error']['code'], 'delivery_unknown')
        ident = re.search(r'chatcmpl-[a-f0-9]{64}', error['error']['message']).group(0)
        self.assertIn('DELETE /v1/requests/<id>', error['error']['message'])
        self.assertIn(ident, error['error']['message'])
        self.assertIn('X-Dot-Reconcile: inspected', error['error']['message'])
        self.lab.double.release.set()
        other_status, _, _ = await self.post(OTHER, 'r2-other-scope', 'r2-other-scope', 'R2-OTHER-SCOPE')
        self.assertEqual(other_status, 200)
        async with self.lab.session.delete(self.lab.base + '/v1/requests/' + ident,
                                           headers={**headers, 'X-Dot-Reconcile': 'inspected'}) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())['reconciled'])
        same_scope, _, _ = await self.post(CLIENT, 'r2-after-reconcile', conversation, 'R2-AFTER-RECONCILE')
        self.assertEqual(same_scope, 200)

    async def test_timeout_without_terminal_blocks_only_its_scope(self):
        self.lab.double.release.clear()
        with patch.object(self.server, 'TURN_TIMEOUT', .05):
            status, error, _ = await self.post(CLIENT, 'r2-timeout', 'r2-timeout', 'R2-TIMEOUT')
        self.assertEqual(status, 409)
        self.assertEqual(error['error']['code'], 'delivery_unknown')
        self.assertIn('chatcmpl-', error['error']['message'])
        self.lab.double.release.set()
        other_status, _, _ = await self.post(OTHER, 'r2-after-timeout', 'r2-after-timeout', 'R2-AFTER-TIMEOUT')
        self.assertEqual(other_status, 200)
        same_scope, error, _ = await self.post(CLIENT, 'r2-timeout-next', 'r2-timeout', 'R2-TIMEOUT-NEXT')
        self.assertEqual(same_scope, 409)
        self.assertEqual(error['error']['code'], 'delivery_unknown')

    async def test_restart_sending_row_blocks_only_its_scope(self):
        await self.lab.http.close()
        headers = self.headers(CLIENT, 'r2-stale', 'r2-restart')
        scope = self.server.api071.owner(self.lab.key, headers, None)
        ident = 'r2-stale'
        k = self.server.scoped(self.lab.key, scope, ident)
        ledger = self.server.Ledger(self.lab.tmp.name)
        ledger.enqueue(k, scope, 'old-claim', 'old-tag')
        ledger.stage(k, 'sending')
        ledger.db.close()
        self.lab.double = client_lab.TransportDouble()
        from aiohttp.test_utils import TestServer
        self.lab.http = TestServer(self.server.app(self.lab.tmp.name, self.lab.key, self.lab.double),
                                   host='127.0.0.1')
        await self.lab.http.start_server()
        self.lab.base = f'http://127.0.0.1:{self.lab.http.port}'
        status, error, _ = await self.post(CLIENT, 'r2-restart-new', 'r2-restart', 'R2-RESTART')
        self.assertEqual(status, 409)
        self.assertEqual(error['error']['code'], 'delivery_unknown')
        self.assertIn('chatcmpl-' + k, error['error']['message'])
        self.lab.double.release.set()
        other_status, _, _ = await self.post(OTHER, 'r2-restart-other', 'r2-restart-other', 'R2-RESTART-OTHER')
        self.assertEqual(other_status, 200)


if __name__ == '__main__':
    unittest.main()