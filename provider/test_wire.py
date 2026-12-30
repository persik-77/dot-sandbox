"""Exercise the chat handler, SQLite ledger and SSE writer without sockets or SDKs."""
import asyncio
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import provider_api
from clients_profiles import entries, MODEL
from transport import TransportError


def load_server():
    # These tests supply a recording HTTP boundary. No schema validation is
    # substituted: any accidental use of the missing dependency fails the test.
    try:
        import server
    except ModuleNotFoundError as ex:
        if ex.name not in ('aiohttp', 'jsonschema'):
            raise
        with patch.dict(sys.modules, aiohttp=SimpleNamespace(web=None),
                        jsonschema=SimpleNamespace(Draft202012Validator=None, SchemaError=ValueError)):
            import server
    return server


server = load_server()


class Wire(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.enterContext(patch('sys.stdout', new=io.StringIO()))
        self.routes = {}
        self.web = web = Mock()
        web.middleware = lambda fn: fn
        web.post.side_effect = lambda path, fn: self.routes.setdefault(path, fn)
        web.head.side_effect = web.post.side_effect
        web.Response.side_effect = lambda **kw: SimpleNamespace(**kw)
        web.HTTPRequestEntityTooLarge = OverflowError
        web.json_response.side_effect = lambda data, **kw: SimpleNamespace(data=data, **kw)
        self.enterContext(patch.object(server, 'web', web))
        self.sent = []
        async def turn(prompt, tag, cancel):
            self.sent.append(prompt)
            for item in self.answers:
                if isinstance(item, Exception):
                    raise item
                yield item
        app = server.app(root,'f'*48,SimpleNamespace(turn=turn))
        self.addAsyncCleanup(web.Application.return_value.on_cleanup.append.call_args.args[0], app)

    async def request(self, name, text, **options):
        client = name+'-'+'e'*24
        config = entries(name,client,18861,provider_api.MODELS)
        headers = config['extra_headers'] if name=='hermes' else config['options']['headers']
        self.assertEqual(headers, {'X-Dot-Client':client,'X-Dot-Binding':'dot-auto'})
        if 'claim' in options:
            headers.update({'Idempotency-Key':options.pop('claim'),'X-Dot-Conversation':'one'})
        body = dict(model=MODEL,stream=True,messages=[{'role':'user','content':[{'type':'text','text':text}]}],**options)
        transport = Mock()
        transport.is_closing.return_value = False
        self.request_obj = SimpleNamespace(headers=headers,transport=transport,json=AsyncMock(return_value=body))
        self.events = []
        writer = Mock()
        writer.prepare = AsyncMock(side_effect=lambda _:self.events.append('prepare'))
        writer.force_close.side_effect = lambda:self.events.append('close-after-body')
        writer.write = AsyncMock(side_effect=self.events.append)
        writer.write_eof = AsyncMock(side_effect=lambda:self.events.append('eof'))
        self.web.StreamResponse.return_value = writer
        result = await asyncio.wait_for(self.routes['/v1/chat/completions'](self.request_obj),2)
        self.assertIs(result,writer)
        return headers

    def terminal(self, expected, reason='stop'):
        self.assertEqual(self.web.StreamResponse.call_args.kwargs['headers']['Content-Type'],'text/event-stream')
        self.assertEqual(self.events[:2],['close-after-body','prepare'])
        self.assertEqual(self.events[-2:],[b'data: [DONE]\n\n','eof'])
        frames = self.events[2:-2]
        self.assertTrue(all(f.startswith(b'data: ') and f.endswith(b'\n\n') for f in frames))
        chunks = [json.loads(f[6:]) for f in frames]
        self.assertEqual(len({(c['id'],c['created'],c['model']) for c in chunks}),1)
        self.assertTrue(all(c['object']=='chat.completion.chunk' and c['model']==MODEL for c in chunks))
        choices = [c['choices'][0] for c in chunks]
        self.assertEqual(choices[0]['delta'],{'role':'assistant'})
        self.assertTrue(all(c['finish_reason'] is None for c in choices[:-1]))
        self.assertEqual(choices[-1],dict(index=0,delta={},finish_reason=reason))
        self.assertEqual(''.join(c['delta'].get('content','') for c in choices),expected)
        return chunks

    async def receipt(self, headers, code):
        request = SimpleNamespace(headers={**headers,'X-Dot-Check':code})
        return (await self.routes['/v1/client-check'](request)).status

    async def test_opencode_final_only_and_cached(self):
        code = 'DOT071-'+'b'*24
        self.answers = ['worker|'+code]
        for mode in ('single-text-delta','cached-final'):
            headers = await self.request('opencode','Reply exactly '+code,claim='one')
            chunks = self.terminal(code)
            self.assertEqual(len(chunks),3)
            self.assertEqual(chunks[-1]['dot']['streaming'],mode)
            self.assertEqual(await self.receipt(headers,code),204 if mode=='single-text-delta' else 404)
        self.assertEqual(len(self.sent),1)
        self.assertNotIn(code,self.out.getvalue())

    async def test_hermes_long_escaped_prompt_and_incremental_answer(self):
        text = 'https://example.com/doc test.xyz '+('a  b '*2000)+'end'
        self.answers = ['worker|ok','worker|ok','worker|ok 🌊\n"done"']
        await self.request('hermes',text,stream_options={'include_usage':True})
        prompt, = self.sent
        self.assertNotIn('https://',prompt)
        self.assertNotIn('test.xyz',prompt)
        self.assertNotIn('  ',prompt)
        self.assertEqual(json.loads(prompt.split('literal |. ',1)[1])['messages'][0]['content'],text)
        self.assertEqual(len(self.terminal('ok 🌊\n"done"')),4)

    async def test_interruption_never_emits_a_success_tail(self):
        code = 'DOT071-'+'d'*24
        self.answers = ['worker|'+code,TransportError('interrupted')]
        with self.assertLogs(level='WARNING'):
            headers = await self.request('opencode','Reply exactly '+code)
        self.assertEqual(await self.receipt(headers,code),404)
        self.request_obj.transport.close.assert_called_once()
        self.assertNotIn('eof',self.events)
        self.assertNotIn(b'data: [DONE]\n\n',self.events)
        self.assertEqual(len(self.sent),1)

    async def test_closed_diagnostic_pipe_cannot_truncate_text(self):
        code = 'DOT071-'+'c'*24
        self.answers = ['worker|'+code]
        with patch('builtins.print',side_effect=BrokenPipeError):
            headers = await self.request('hermes','Reply exactly '+code)
        self.terminal(code)
        self.assertEqual(await self.receipt(headers,code),204)
        self.assertEqual(await self.receipt(headers,code),404)
        self.assertEqual(len(self.sent),1)

    async def test_tool_finish_is_indexed_and_not_plain_text(self):
        meta = dict(id='chatcmpl-fixture',created=1,model=MODEL,dot={})
        call = dict(type='function',id='call_fixture',function=dict(name='read',arguments='{}'))
        self.answers = ['worker|ready']
        await self.request('hermes','test')
        self.events.clear()
        stream = server.Stream(self.request_obj,meta)
        await stream.finish(dict(choices=[dict(message=dict(tool_calls=[call]),finish_reason='tool_calls')]))
        frames = self.terminal('', 'tool_calls')
        self.assertEqual(frames[1]['choices'][0]['delta']['tool_calls'],[dict(call,index=0)])
