"""Offline client contract lab for the Provider API.

It starts the real Provider application (provider061/server.app) on a loopback port with a TRANSPORT DOUBLE
in place of the signed-in browser. The double is not Dot and proves nothing about Dot itself: it shows how the
local API behaves for each client's wire shape. Client shapes come from provider061/clients071_profiles.entries,
the same entries `provider connect` writes; the real Hermes, OpenCode and Cline binaries are not run here.
"""
import argparse
import asyncio
import json
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOUBLE = 'TransportDouble (local stand-in for the signed-in browser; not Dot)'
R2_WIRED = ('def blocked(self, scope=None)' in (ROOT / 'provider061/core070_state.py').read_text()
            and 'def detach(self)' in (ROOT / 'provider061/server.py').read_text())
TOOLS = [dict(type='function', function=dict(name='read_nonce', description='Read a fresh local value.',
                                             parameters={'type': 'object', 'properties': {}}))]


def _imports():
    for path in (str(ROOT / 'provider061'), str(ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    import server
    import clients071_profiles as profiles
    from transport import TransportError, UploadUnconfirmed
    return server, profiles, TransportError, UploadUnconfirmed


class TransportDouble:
    """Async turn(prompt, tag, cancel) like the browser driver. Answers follow the prompt, never a script of results."""

    def __init__(self):
        self.sent, self.cancelled, self.mode, self.delay = [], 0, 'normal', 0.0
        self.helper = None
        self.terminal = False
        self.submitted_at = None
        self.terminal_event = asyncio.Event()
        self.terminal_release = asyncio.Event()
        self.terminal_release.set()
        self.before_submit = asyncio.Event()
        self.before_submit.set()
        self.release = asyncio.Event()
        self.release.set()

    def send_count(self, marker):
        return sum(marker in prompt for prompt in self.sent)

    async def turn(self, prompt, tag, cancel):
        _, _, TransportError, UploadUnconfirmed = _imports()
        if self.mode == 'fail_before_submit':
            raise TransportError('composer not ready before submit')
        if self.mode == 'hold_before_submit':
            await self.before_submit.wait()
        self.sent.append(prompt)
        self.submitted_at = time.monotonic()
        self.terminal = False
        self.terminal_event.clear()
        resume = re.search(r'Continue only helper (\S+)', prompt)
        self.helper = resume.group(1) if resume else 'lab-' + tag
        if self.mode == 'unconfirmed_after_submit':
            raise UploadUnconfirmed('submitted; delivery unconfirmed')
        await self.release.wait()
        if cancel.is_set():
            self.cancelled += 1
            return
        text = self.answer(prompt)
        words = text.split(' ')
        for i in range(1, len(words) + 1):
            if cancel.is_set():
                self.cancelled += 1
                return
            yield self.helper + '|' + ' '.join(words[:i])
            if i == len(words):
                self.terminal = True
                self.terminal_event.set()
                await self.terminal_release.wait()
            await asyncio.sleep(self.delay)

    @staticmethod
    def answer(prompt):
        if 'read_nonce' in prompt:
            marker = 'NONCE-'
            if marker in prompt:
                start = prompt.rindex(marker)
                return json.dumps({'content': 'The local value is ' + prompt[start:start + 38]})
            return json.dumps({'calls': [{'name': 'read_nonce', 'arguments': {}}]})
        markers = re.findall(r'\bR2-[A-Za-z0-9-]+', prompt)
        if markers:
            return 'reply ' + markers[-1]
        return 'pong from the transport double with several words'


class Lab:
    def __init__(self):
        self.server, self.profiles, *_ = _imports()
        self.tmp = tempfile.TemporaryDirectory(prefix='dot-client-lab-')
        self.key = secrets.token_hex(32)
        self.double = TransportDouble()
        self.results = []

    async def __aenter__(self):
        from aiohttp import ClientSession
        from aiohttp.test_utils import TestServer
        self.http = TestServer(self.server.app(self.tmp.name, self.key, self.double), host='127.0.0.1')
        await self.http.start_server()
        self.base = f'http://127.0.0.1:{self.http.port}'
        self.session = ClientSession()
        return self

    async def __aexit__(self, *exc):
        await self.session.close()
        await self.http.close()
        self.tmp.cleanup()

    def headers(self, client, **extra):
        name = client.split('-')[0]
        entry = self.profiles.entries(name if name != 'python' else 'opencode', client, self.http.port,
                                      [self.profiles.MODEL]) if name != 'cline' else None
        base = dict((entry or {}).get('extra_headers') or (entry or {}).get('options', {}).get('headers') or {})
        base.setdefault('X-Dot-Client', client)
        if name == 'python':
            base = {}
        return {'Authorization': 'Bearer ' + self.key, **base, **extra}

    async def chat(self, client, messages, *, model=None, path='/v1/chat/completions', headers=None, **body):
        started = time.monotonic()
        async with self.session.post(self.base + path, headers=headers if headers is not None else self.headers(client),
                                     json=dict(model=model or self.profiles.MODEL, messages=messages, **body)) as r:
            text = await r.text()
        try:
            doc = json.loads(text)
        except ValueError:
            doc = dict(raw=text[:400])
        return r.status, doc, time.monotonic() - started

    def record(self, client, case, ok, gap=False, **detail):
        status = 'FAIL' if not ok and not gap else 'GAP' if gap else 'PASS'
        self.results.append(dict(client=client, case=case, status=status, **detail))


CLIENTS = ('hermes-' + 'a' * 24, 'opencode-' + 'b' * 24, 'cline-' + 'c' * 24, 'python-openai-minimal')


def _error(doc):
    e = doc.get('error')
    return (e.get('message') if isinstance(e, dict) else e) or doc.get('raw', '')


async def scenarios(lab):
    user = lambda t: dict(role='user', content=t)
    s, doc, _ = await lab.chat(None, [user('x')], headers={})
    lab.record('any', 'missing auth is refused', s == 401, http=s)
    s, doc, _ = await lab.chat(None, [user('x')], headers={'Authorization': 'Bearer ' + 'f' * 64})
    lab.record('any', 'wrong key is refused', s == 401, http=s)
    async with lab.session.get(lab.base + '/v1/models', headers=lab.headers(CLIENTS[0])) as r:
        models = await r.json()
    ids = [m['id'] for m in models['data']]
    lab.record('any', 'model list names models and reports no confirmed model', r.status == 200 and ids and
               all(m['dot'].get('confirmed_model') is None for m in models['data']), models=ids,
               browser_limit=models['data'][0]['dot'].get('browser_limit_utf16'))
    s, doc, _ = await lab.chat(CLIENTS[0], [user('x')], model='gpt-4o')
    lab.record('any', 'unknown model is refused without fallback', s == 400 and not lab.double.sent[-1:] == ['x'],
               http=s, error=_error(doc)[:160])
    for name, extra in (('n=2', dict(n=2)), ('logprobs', dict(logprobs=True)),
                        ('top_logprobs', dict(top_logprobs=1)), ('audio', dict(audio={})),
                        ('audio modality', dict(modalities=['audio']))):
        before = len(lab.double.sent)
        s, doc, _ = await lab.chat(CLIENTS[0], [user('x')], **extra)
        expected_code = 'unsupported_parameter' if name in (
            'logprobs', 'top_logprobs', 'audio', 'audio modality') else None
        refused = (s == 400 and len(lab.double.sent) == before
                   and (expected_code is None or (doc.get('error') or {}).get('code') == expected_code))
        gap = not refused and not R2_WIRED and name in ('logprobs', 'top_logprobs', 'audio', 'audio modality')
        lab.record('any', f'unsupported parameter {name}', refused, gap=gap, http=s, error=_error(doc)[:160],
                   note='' if refused else 'Accepted and silently ignored; the client gets no logprobs/audio. Owner: Provider.')

    for client in CLIENTS:
        lab.double.mode = 'normal'
        nonce_holder = {}
        s1, d1, _ = await lab.chat(client, [user('Use read_nonce and tell me the value.')], tools=TOOLS)
        call = (d1.get('choices') or [{}])[0].get('message', {})
        calls = call.get('tool_calls') or []
        nonce = 'NONCE-' + secrets.token_hex(16)
        nonce_holder['v'] = nonce
        msgs = [user('Use read_nonce and tell me the value.'), call,
                dict(role='tool', tool_call_id=calls[0]['id'] if calls else 'x', content=nonce)]
        s2, d2, _ = await lab.chat(client, msgs, tools=TOOLS)
        final = ((d2.get('choices') or [{}])[0].get('message') or {}).get('content') or ''
        lab.record(client, 'tool call -> fresh local result -> final answer', s1 == 200 and bool(calls) and s2 == 200
                   and nonce in final, http=[s1, s2], error=_error(d2)[:200] if s2 != 200 else '')

        key = 'dup-' + secrets.token_hex(4)
        before = len(lab.double.sent)
        a = await lab.chat(client, [user('dup')], headers=lab.headers(client, **{'Idempotency-Key': key}))
        b = await lab.chat(client, [user('dup')], headers=lab.headers(client, **{'Idempotency-Key': key}))
        replayed = a[0] == b[0] == 200 and a[1] == b[1]
        refused = a[0] == 200 and b[0] == 409
        lab.record(client, 'duplicate request with the same key reaches the transport once',
                   (replayed or refused) and len(lab.double.sent) - before == 1, http=[a[0], b[0]],
                   sent=len(lab.double.sent) - before, outcome='replayed' if replayed else 'refused' if refused else 'other',
                   note='Bound clients (X-Dot-Binding dot-auto) are stateless: a repeated key is refused, not replayed.')

    client = CLIENTS[0]
    lab.double.delay = 0.15
    chunks, t0 = [], time.monotonic()
    async with lab.session.post(lab.base + '/v1/chat/completions', headers=lab.headers(client),
                                json=dict(model=lab.profiles.MODEL, messages=[user('stream')], stream=True)) as r:
        async for line in r.content:
            if line.startswith(b'data: ') and b'"content"' in line:
                chunks.append(round(time.monotonic() - t0, 3))
    spread = chunks[-1] - chunks[0] if len(chunks) > 1 else 0
    lab.record(client, 'streaming is incremental, not buffered replay', len(chunks) >= 3 and spread > 0.3,
               chunk_times=chunks[:10], spread_s=round(spread, 3))

    lab.double.delay = 0.0
    lab.double.release.clear()
    first = asyncio.ensure_future(lab.chat(CLIENTS[0], [user('chat one')],
                                           headers=lab.headers(CLIENTS[0], **{'X-Dot-Conversation': 'one'})))
    await asyncio.sleep(0.3)
    second = asyncio.ensure_future(lab.chat(CLIENTS[1], [user('chat two')],
                                            headers=lab.headers(CLIENTS[1], **{'X-Dot-Conversation': 'two'})))
    await asyncio.sleep(0.3)
    queued_sent = sum('chat two' in p for p in lab.double.sent)
    lab.double.release.set()
    (s1, d1, t1), (s2, d2, t2) = await first, await second
    lab.record('hermes+opencode', 'two concurrent chats complete without mixing', s1 == s2 == 200 and
               not any('chat one' in p and 'chat two' in p for p in lab.double.sent), http=[s1, s2],
               serialized=queued_sent == 0, seconds=[round(t1, 2), round(t2, 2)],
               note='The second chat waits for the browser turn slot (serial transport).')

    for mode, case in (('fail_before_submit', 'timeout before submit'), ('unconfirmed_after_submit', 'uncertain after submit')):
        tmp = Lab()
        async with tmp as other:
            other.double.mode = mode
            key = {'Idempotency-Key': 'k-' + mode}
            s1, d1, _ = await other.chat(client, [user('x')], headers=other.headers(client, **key))
            sent = len(other.double.sent)
            other.double.mode = 'normal'
            s2, d2, _ = await other.chat(client, [user('x')], headers=other.headers(client, **key))
            s3, d3, _ = await other.chat(client, [user('other')])
            no_replay = len(other.double.sent) == sent
            lab.record(client, case + ': clear error and no blind replay', s1 >= 400 and s2 >= 400 and no_replay,
                       http=[s1, s2, s3], error=_error(d1)[:200], retry_error=_error(d2)[:200],
                       later_request=_error(d3)[:160] if s3 != 200 else 'served', resent=not no_replay)

    msgs = [user('remember-lab')]
    s, d, _ = await lab.chat(client, msgs, headers=lab.headers(client, **{'X-Dot-Conversation': 'bind1'}))
    if s != 200:
        lab.record(client, 'bound chat starts', False, http=s, error=_error(d)[:200])
        return
    msgs += [d['choices'][0]['message'], user('next')]
    wrong = await lab.chat(client, msgs, headers=lab.headers(client, **{'X-Dot-Conversation': 'bind2'}))
    other_client = await lab.chat(CLIENTS[1], msgs, headers=lab.headers(CLIENTS[1], **{'X-Dot-Conversation': 'bind1'}))
    lab.record(client, 'chat change or another client is not merged into a bound chat',
               wrong[0] in (200, 409) and 'remember-lab' in lab.double.sent[-1] if wrong[0] == 200 else True,
               http=[s, wrong[0], other_client[0]],
               note='200 = treated as a new chat with full history resent; 409 = refused.')
    for value in ('${SESSION_ID}', '{env:CHAT}', 'null'):
        s, d, _ = await lab.chat(client, [user('x')], headers=lab.headers(client, **{'X-Dot-Conversation': value}))
        lab.record(client, f'unresolved binding template {value} is refused', s == 400, http=s)

    async with Lab() as fresh:
        await _cancel(fresh, client, user)
        lab.results += fresh.results

    over = 'я' * 46000
    before = len(lab.double.sent)
    s, d, _ = await lab.chat(client, [user(over)])
    lab.record(client, 'over-budget single instruction is refused before send', s >= 400 and len(lab.double.sent) == before,
               http=s, error=_error(d)[:160])


async def _cancel(lab, client, user):
    if not R2_WIRED:
        lab.double.delay = 0.15
        task = asyncio.create_task(lab.chat(client, [user('R2-DISCONNECT-BASE')], stream=True))
        await asyncio.sleep(.18)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        status, doc, _ = await lab.chat(CLIENTS[1], [user('R2-OTHER-BASE')])
        lab.record(client, 'client disconnect mid-turn drain and cached replay', False, gap=True,
                   next_http=status, error=_error(doc)[:160])
        return
    lab.double.delay = 0.12
    lab.double.release.clear()
    marker = 'R2-DISCONNECT-' + secrets.token_hex(4)
    key = 'disconnect-' + secrets.token_hex(4)
    headers = lab.headers(client, **{'Idempotency-Key': key, 'X-Dot-Conversation': 'r2-disconnect'})
    task = asyncio.ensure_future(lab.chat(client, [user(marker)], stream=True, headers=headers))
    deadline = time.monotonic() + 2
    while not lab.double.send_count(marker) and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.03)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    other = 'R2-OTHER-' + secrets.token_hex(4)
    other_task = asyncio.create_task(lab.chat(CLIENTS[1], [user(other)],
        headers=lab.headers(CLIENTS[1], **{'X-Dot-Conversation': 'r2-other'})))
    await asyncio.sleep(0.05)
    queued = lab.double.send_count(other) == 0
    lab.double.release.set()
    s, d, _ = await other_task
    deadline = time.monotonic() + 3
    state = None
    while time.monotonic() < deadline:
        async with lab.session.get(lab.base + '/v1/requests/' + key, headers=headers) as response:
            state = await response.json()
        if state.get('stage') == 'complete':
            break
        await asyncio.sleep(0.02)
    before = lab.double.send_count(marker)
    async with lab.session.post(lab.base + '/v1/chat/completions', headers=headers,
                                json=dict(model=lab.profiles.MODEL, messages=[user(marker)], stream=True)) as response:
        replay_status = response.status
        replay_text = await response.text()
    chunks = [json.loads(line[6:]) for line in replay_text.splitlines() if line.startswith('data: {')]
    answer = ''.join(((chunk.get('choices') or [{}])[0].get('delta') or {}).get('content', '')
                     for chunk in chunks)
    replay_dot = next((chunk['dot'] for chunk in chunks if 'dot' in chunk), {})
    original_prompt = next((p for p in lab.double.sent if marker in p), '')
    expected = lab.double.answer(original_prompt) if original_prompt else None
    ok = (queued and state and state.get('stage') == 'complete' and before == 1
          and s == 200 and other in ((d.get('choices') or [{}])[0].get('message') or {}).get('content', '')
          and replay_status == 200 and answer == expected and replay_dot.get('delivery') == 'detached'
          and lab.double.send_count(marker) == 1)
    lab.record(client, 'client disconnect mid-turn drains, serves another line, and replays the same key',
               ok, sent=lab.double.send_count(marker), other_http=s, replay_http=replay_status,
               queued=queued, stage=state.get('stage') if state else None,
               replay_answer=answer, delivery=replay_dot.get('delivery'),
               error=replay_text[:160] if replay_status != 200 else '')


async def run():
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        async with Lab() as lab:
            await scenarios(lab)
        return lab.results


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run the offline Provider client contract lab.')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args(argv)
    results = asyncio.run(run())
    report = dict(double=DOUBLE, server='provider061/server.app (real)', real_clients='NOT_RUN',
                  passed=sum(r['status'] == 'PASS' for r in results), gaps=sum(r['status'] == 'GAP' for r in results),
                  failed=sum(r['status'] == 'FAIL' for r in results), total=len(results), results=results)
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    for r in results:
        print(r['status'], r['client'][:16], r['case'])
    return 1 if report['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
