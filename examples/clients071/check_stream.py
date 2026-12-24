"""Owner-only live check of one Dot SSE response. No SDK, redirects or retry."""
import http.client
import json
from pathlib import Path
import secrets
import sys


def require(ok):
    if not ok:
        raise ValueError('incomplete or unexpected stream')


def verify(raw, model, effort, expected):
    frames = raw.split(b'\n\n')
    require(len(frames) >= 5 and frames[-2:] == [b'data: [DONE]', b''])
    answer = []
    identity = None
    for i, frame in enumerate(frames[:-2]):
        require(frame.startswith(b'data: '))
        chunk = json.loads(frame[6:])
        identity = identity or chunk['id']
        require(identity and chunk['id'] == identity and chunk['object'] == 'chat.completion.chunk')
        choice, = chunk['choices']
        require(choice['index'] == 0)
        last = i == len(frames)-3
        require(choice['finish_reason'] == ('stop' if last else None))
        delta = choice['delta']
        if i == 0:
            require(delta == {'role':'assistant'})
        elif last:
            require(delta == {})
            meta = chunk['dot']
            require((meta['requested_model'],meta['requested_effort']) == (model,effort))
            require(meta['text_deltas'] == len(answer))
        else:
            require(set(delta) == {'content'} and isinstance(delta['content'],str) and delta['content'])
            answer.append(delta['content'])
    require(''.join(answer) == expected)
    return len(answer)


def main(args):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from host_setup.common import local_package
    local_package('provider061')
    from provider061 import setup071 as provider
    presets, _ = provider.registry()
    if len(args) == 1 and args[0] in presets:
        model, effort = presets[args[0]]
        path = '/v1/chat/completions'
        body = {'model':args[0]}
    elif len(args) == 2 and args[1] in provider.api071.HERMES_EFFORTS.get(args[0],()):
        model, effort = args
        path = '/hermes/v1/chat/completions'
        body = {'model':model, 'reasoning_effort':effort}
    else:
        raise SystemExit('Usage: check_stream.py PRESET | BASE EFFORT')
    home, port = provider.settings()
    expected = 'DOT072-' + secrets.token_hex(8)
    body.update(store=False,stream=True,messages=[{'role':'user','content':'Reply exactly '+expected}])
    conn = http.client.HTTPConnection('127.0.0.1',port,timeout=210)
    try:
        provider.runtime.connect_owned(conn,home,port)
        headers = {'Authorization':'Bearer '+provider.key(home),'Content-Type':'application/json',
                   'Idempotency-Key':secrets.token_hex(16)}
        conn.request('POST',path,json.dumps(body).encode(),headers)
        response = conn.getresponse()
        require(response.status == 200 and response.headers.get_content_type() == 'text/event-stream')
        data = response.read(1048577)
        require(len(data) <= 1048576 and response.isclosed())
        count = verify(data,model,effort,expected)
        print('Requested:',model,effort,'| exact text deltas:',count,'| stop, [DONE], EOF')
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception:
        raise SystemExit('Stream check failed. Inspect the original turn; do not resend.') from None
