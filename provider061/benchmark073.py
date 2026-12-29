"""Hermes-only, single-pass Dot latency gate. No transcript/fixture input mode.

From the assembled root: python -B -m provider061.benchmark073 --help
See CHECKPOINT.md for prerequisites, evidence semantics and recovery rules.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection
import json
from math import comb, factorial, isfinite
from pathlib import Path
import re
import secrets
from statistics import median
import time


LIMITS = {'greeting': 3000, 'ordinary': 7000, 'followup': 5000, 'difficult': 15000}
ASTRA = 'gpt-6.2-astra'
AUTO = 'dot-auto'
CHAT = '/hermes/v1/chat/completions'
LABEL = '[Dot direct] '
HEX = re.compile('[0-9a-f]{64}')


class Invalid(Exception):
    """Only constant, content-free reason codes may cross the CLI boundary."""


def require(ok, code):
    if not ok:
        raise Invalid(code)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'duplicate-field')
    return obj


def parse(raw):
    def reject(_):
        raise Invalid('invalid-number')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=reject)


@dataclass(frozen=True)
class Trial:
    scenario: str
    index: int
    question: str
    answers: tuple[str, ...]

    @property
    def model(self):
        return ASTRA if self.scenario == 'difficult' else AUTO

    @property
    def effort(self):
        return {'greeting': None, 'difficult': 'ultra'}.get(self.scenario, 'medium')

    def body(self, history) -> dict:
        require(bool(history) == (self.scenario == 'followup'), 'history')
        body = dict(model=self.model, stream=True, store=True,
                    messages=[*history, dict(role='user', content=self.question)])
        if self.model == ASTRA:
            body['reasoning_effort'] = 'ultra'
        return body


def schedule():
    greetings = ('Hi', 'Привет!', 'Hello!', 'Добрый день', 'Hey', 'Здравствуйте',
                 'Hi!', 'Доброе утро', 'Hello', 'Добрый вечер')
    for i, greeting in enumerate(greetings, 1):
        choices = ('Hello!', 'Hi!') if greeting.isascii() else ('Привет!', 'Здравствуйте!')
        yield Trial('greeting', i, greeting, tuple(LABEL + s for s in choices))
        boxes, size = 10 + i, 4 + i
        fmt = ' Reply only with the total number of pencils then the number of boxes, separated by a space.'
        yield Trial('ordinary', i, f'A shop has {boxes} boxes of {size} pencils each. What is its stock?' + fmt,
                    (f'{boxes*size} {boxes}',))
        yield Trial('followup', i, f'If it sells {i+1} full boxes, what stock remains?' + fmt,
                    (f'{(boxes-i-1)*size} {boxes-i-1}',))
        # Inclusion-exclusion over disjoint forbidden adjacencies on a circle.
        n, pairs = 8 + (i-1)//2, 2 + i%2
        count = sum(comb(pairs, k)*(-2)**k*factorial(n-k-1) for k in range(pairs+1))
        yield Trial('difficult', i,
                    f'In how many ways can {n} distinct people sit at a round table if none of {pairs} designated '
                    'disjoint pairs may sit together? Count up to rotation first, then up to both rotation and reflection. '
                    'Return only the two exact integers in that order separated by a space, no thousands separators.',
                    (f'{count} {count//2}',))


class Answer:
    """Consume only the Provider's SSE dialect. Timestamp complete events, not headers."""
    def __init__(self, trial):
        self.trial = trial
        self.identity = self.dot = self.first = self.last = None
        self.text = ''
        self.parts = self.visible_parts = 0
        self.done = False

    def event(self, block, at=None):
        require(not self.done and block.startswith(b'data: ') and b'\n' not in block, 'sse-framing')
        if block == b'data: [DONE]':
            require(self.dot is not None, 'premature-done')
            self.done = True
            return
        chunk = parse(block[6:])
        fields = {'id', 'created', 'model', 'object', 'choices'}
        require(set(chunk) in (fields, fields | {'dot'}) and self.dot is None and
                chunk['object'] == 'chat.completion.chunk' and chunk['model'] == self.trial.model and
                type(chunk['created']) is int and re.fullmatch('chatcmpl-[a-f0-9]{64}', chunk['id']), 'chunk')
        identity = chunk['id'], chunk['created']
        choice, = chunk['choices']
        require(set(choice) == {'index','delta','finish_reason'} and type(choice['index']) is int and
                choice['index'] == 0, 'choice')
        delta, reason = choice['delta'], choice['finish_reason']
        if not self.identity:
            require(delta == {'role':'assistant'} and reason is None and 'dot' not in chunk, 'role')
            self.identity = identity
            return
        require(identity == self.identity, 'mixed-completion')
        if reason is not None:
            require(reason == 'stop' and delta == {} and isinstance(chunk['dot'], dict) and
                    self.first is not None and self.text.strip() in self.trial.answers, 'wrong-answer')
            self.dot = chunk['dot']
            return
        require('dot' not in chunk and set(delta) == {'content'} and isinstance(delta['content'], str)
                and delta['content'], 'not-content')
        self.parts += 1
        self.text += delta['content']
        # The entire final answer must match the independent oracle. No
        # progress, reasoning, labels or arbitrary preamble can buy an early TTFT.
        visible = self.text.lstrip()
        if self.trial.scenario == 'greeting':
            if LABEL.startswith(visible):
                return
            require(visible.startswith(LABEL), 'direct-label')
            visible = visible[len(LABEL):]
        if visible.strip() and delta['content'].strip():
            if at is None:
                at = time.monotonic()  # after decoding a complete answer-bearing event
            if self.first is None:
                self.first = at
            self.last = at
            self.visible_parts += 1

    def read(self, response):
        pending = b''
        size = 0
        while data := response.read1(16384):
            size += len(data)
            require(size <= 262144, 'oversize')
            pending += data
            while b'\n\n' in pending:
                block, pending = pending.split(b'\n\n', 1)
                self.event(block)
        require(self.done and not pending, 'incomplete')


def number(v):
    return type(v) in (float, int) and isfinite(v) and 0 <= v < 10**12


def validate(answer, status, previous, start, end):
    trial, dot = answer.trial, answer.dot
    direct, warm = trial.scenario == 'greeting', trial.scenario == 'followup'
    require(set(status) == {'id','stage','attempts','benchmark'} and status['stage'] == 'complete'
            and type(status['attempts']) is int and status['attempts'] == 1
            and status['id'] == answer.identity[0] and answer.done, 'status')
    require(not {'error','errors','status'} & dot.keys() and
            dot['requested_model'] == (None if direct else ASTRA) and dot['requested_effort'] == trial.effort
            and dot['resumed'] is warm and dot['attachments'] == [] and dot['confirmed_model'] is None
            and dot['confirmed_effort'] is None and type(dot['text_deltas']) is int
            and dot['text_deltas'] == answer.parts, 'settings')
    if trial.model == AUTO:
        require(dot['auto'] is True and dot['route'] == ('dot-direct' if direct else 'dot-helper'), 'route')
    else:
        require('auto' not in dot and 'route' not in dot, 'manual-pin')
    proof = status['benchmark']
    helper = proof['helper']
    require(set(proof) == {'transport','warm','previous','helper','start','streaming','ms'} and
            proof['transport'] == 'Browser' and type(proof['warm']) is bool and
            proof['previous'] == (previous[0] if warm else None) and
            (helper is None if direct else HEX.fullmatch(helper)) and
            (not warm or helper == previous[1]), 'helper-proof')
    times = proof['ms']
    fields = ('queue history attachments before_driver preflight fill send_guard send_fence click_ack transfer '
              'first_frame first_text submit_to_text first_visible first_write terminal full ledger_complete request_end '
              'dom_first dom_last dom_terminal dom_hold').split()
    if direct:
        require(times['helper_seen'] is None and times['submit_to_helper'] is None, 'direct-helper')
    else:
        fields.extend(('helper_seen','submit_to_helper'))
    require(all(number(times[k]) for k in fields) and all(v is None or number(v) for v in times.values()), 'missing-timing')
    t = {k: times[k] for k in fields}
    origin = proof['start']
    submit = t['before_driver'] + t['transfer']
    require(number(origin) and start <= origin <= answer.first <= answer.last <= end and
            t['first_visible'] <= (answer.first-origin)*1000 + .002 and t['full'] <= (end-origin)*1000 + .002 and
            submit <= t['first_frame'] + .002 and t['first_frame'] <= t['first_text'] <= t['terminal'] <= t['full']
            <= t['request_end'] and t['first_text'] <= t['first_visible'] <= t['first_write'] <= t['request_end']
            and t['dom_first'] <= t['dom_last'] <= t['dom_terminal'] and t['click_ack'] <= t['transfer'] + .002
            and submit - t['click_ack'] + t['dom_terminal'] <= t['terminal'] + 1
            and submit - t['click_ack'] + t['dom_first'] + t['dom_hold'] <= t['first_text'] + 1
            and abs(submit + t['submit_to_text'] - t['first_text']) <= .002, 'timeline')
    if not direct:
        require(t['first_frame'] <= t['helper_seen'] <= t['first_text'] and
                abs(submit + t['submit_to_helper'] - t['helper_seen']) <= .002, 'helper-time')
    require(dot['source'] in ('multiple-prefixes','final-only') and
            proof['streaming'] in ('final_only','single_prefix','incremental'), 'source')
    if direct:
        require(answer.parts == 1 and dot['streaming'] == 'single-text-delta', 'direct-not-buffered')
    else:
        require(dot['streaming'] == ('observed-prefixes' if answer.parts > 1 else 'single-text-delta'), 'stream')
    # Same Linux monotonic clock. The observer arms INSIDE the click RPC.
    # Use its earliest possible arm time and a margin for timer precision.
    last_lower_bound = origin + (submit - t['click_ack'] + t['dom_last'] - 1)/1000
    incremental = (not direct and dot['source'] == 'multiple-prefixes' and proof['streaming'] == 'incremental'
                   and t['dom_first'] < t['dom_last'] and t['first_write'] < t['terminal']
                   and answer.visible_parts >= 2 and answer.first < min(answer.last, last_lower_bound))
    return dict(scenario=trial.scenario, index=trial.index, stage='complete', attempts=1, http_status=200,
                helper_mode='direct' if direct else 'same' if warm else 'fresh', transport_warm=proof['warm'],
                same_helper=True if warm else None, paired_with=f'ordinary-{trial.index}' if warm else None,
                requested_model=dot['requested_model'], requested_effort=trial.effort,
                source=dot['source'], observer=proof['streaming'], deltas=answer.parts, incremental=incremental,
                first_ms=(answer.first-start)*1000, last_ms=(answer.last-start)*1000,
                full_ms=(end-start)*1000, server_ms=t)


class LocalDot:
    def __init__(self, home, port):
        from provider061.api071 import private_key
        from provider061.setup071_runtime import connect_owned
        self.connect = connect_owned
        self.home, self.port = home, port
        self.auth = 'Bearer ' + private_key(home/'key')

    @contextmanager
    def request(self, path, headers, body=None):
        conn = HTTPConnection('127.0.0.1', self.port, timeout=660 if body else 18)
        try:
            self.connect(conn, self.home, self.port)
            conn.request('POST' if body else 'GET', path, body,
                         {**headers, 'Authorization':self.auth, 'Content-Type':'application/json', 'Connection':'close'})
            with conn.getresponse() as response:
                if response.status != 200:
                    emit(http_status=response.status, operation='post' if body else 'get')
                    raise Invalid('http')
                require(not response.getheader('Content-Encoding'), 'encoding')
                yield response
        finally:
            conn.close()

    def get(self, path, headers):
        with self.request(path, headers) as response:
            require(response.headers.get_content_type() == 'application/json', 'status-type')
            data = response.read(65537)
            require(len(data) <= 65536, 'oversize')
            return parse(data)


def emit(**fields):
    print(json.dumps(fields, allow_nan=False, separators=(',',':')), flush=True)


def run(dot):
    health = dot.get('/health', {})
    require(health['ready'] is True and health['authorized'] is True and health['browser'] is True and
            health['last_error'] is None and 'error' not in health and
            health['transport'] == 'Browser' and health['pending_verification'] is False and
            health['busy'] is False and health['queue_length'] == 0 and health['benchmark073'] is True, 'not-ready')
    run_id = secrets.token_hex(12)
    emit(run=run_id, mode='live-only')
    seen, helpers, rows = set(), set(), {}
    history, previous = [], None
    for trial in schedule():
        name, i = trial.scenario, trial.index
        require(name in LIMITS and 1 <= i <= 10 and (name,i) not in rows, 'duplicate-trial')
        binding = 'ordinary' if name == 'followup' else name
        claim = f'{run_id}-{name}-{i}'
        headers = {'X-Dot-Client':'hermes-'+run_id, 'X-Dot-Binding':f'{run_id}-{binding}-{i}',
                   'X-Dot-Benchmark':'073'}
        post = {**headers, 'Idempotency-Key':claim}
        if previous:
            post['X-Dot-Benchmark-Previous'] = previous[0]
        body = trial.body(history)
        payload = json.dumps(body).encode()
        answer = Answer(trial)
        emit(begin=name, index=i)
        start = time.monotonic()
        try:
            with dot.request(CHAT, post, payload) as response:
                require(response.headers.get_content_type() == 'text/event-stream' and response.chunked, 'sse-type')
                answer.read(response)
                end = time.monotonic()
        finally:
            # A single read-only lookup, including on ambiguous delivery. Never replay a POST.
            status = dot.get('/v1/requests/'+claim, headers)
            stage = status.get('stage')
            emit(status=stage if stage in ('complete','unknown','unsent','queued','sending','submitted','failed','cancelled')
                 else 'invalid', attempts=status.get('attempts') if type(status.get('attempts')) is int else None)
        row = validate(answer, status, previous, start, end)
        ident, helper = status['id'], status['benchmark']['helper']
        require(ident not in seen and (name == 'followup' or helper not in helpers), 'duplicate-evidence')
        seen.add(ident)
        if helper:
            helpers.add(helper)
        if name == 'ordinary':
            history = [*body['messages'], dict(role='assistant', content=answer.text)]
            previous = ident, helper
        else:
            history, previous = [], None
        rows[name,i] = row
        emit(**row)
        # Stay below the stock 30 POSTs / rolling minute even on a fast machine.
        if len(rows) < 40:
            time.sleep(max(0, 2.1 - (time.monotonic()-start)))
    require(set(rows) == {(name,i) for name in LIMITS for i in range(1,11)} and len(seen) == 40
            and len(helpers) == 20, 'incomplete-matrix')
    passed = True
    for name, limit in LIMITS.items():
        batch = [rows[name,i] for i in range(1,11)]
        first = median(r['first_ms'] for r in batch)
        incremental = sum(r['incremental'] for r in batch)
        ok = first <= limit and (name == 'greeting' or incremental == 10)
        emit(scenario=name, count=len(batch), median_first_ms=first, limit_ms=limit,
             incremental=incremental, buffered_by_contract=name == 'greeting', met=ok)
        passed &= ok
    return passed


def main():
    parser = argparse.ArgumentParser(description='Hermes only: 40 sequential real Dot queries. No retries or release action.')
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--home', required=True, type=Path, help='absolute private DOT_HOME of the verified running Provider')
    parser.add_argument('--port', required=True, type=int)
    args = parser.parse_args()
    try:
        require(args.home.is_absolute() and 1 <= args.port <= 65535, 'arguments')
        ok = run(LocalDot(args.home, args.port))
    except (Exception, KeyboardInterrupt) as ex:
        emit(gate=False, reason=str(ex) if isinstance(ex, Invalid) else 'incomplete-or-unverified')
        return 2
    emit(gate=ok)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
