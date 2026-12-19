"""One OpenAI Python SDK call; run in an environment with openai installed."""
import os
import uuid
from openai import OpenAI


def main():
    port = int(os.environ.get('DOT_PORT','18861'))
    client = OpenAI(base_url=f'http://127.0.0.1:{port}/v1', api_key=os.environ['DOT_LOCAL_API_KEY'],
                    max_retries=0, timeout=210, default_headers={'X-Dot-Binding':uuid.uuid4().hex})
    reply = client.chat.completions.create(model='astra-6.2-ultra',
        messages=[{'role':'user','content':'Reply exactly READY'}],
        extra_headers={'Idempotency-Key':uuid.uuid4().hex})
    print(reply.choices[0].message.content)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Check local request status before retrying.') from None
