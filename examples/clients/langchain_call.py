"""Requires langchain-openai. Use Chat Completions, not Responses."""
import os
import uuid
from langchain_openai import ChatOpenAI

try:
    port = int(os.environ.get('DOT_PORT','18861'))
    llm = ChatOpenAI(base_url=f'http://127.0.0.1:{port}/v1', api_key=os.environ['DOT_LOCAL_API_KEY'],
                     model='astra-6.2-ultra', max_retries=0, timeout=210,
                     default_headers={'X-Dot-Binding':uuid.uuid4().hex, 'Idempotency-Key':uuid.uuid4().hex},
                     use_responses_api=False)
    print(llm.invoke('Reply exactly READY').content)
except Exception:
    raise SystemExit('Check local request status before retrying.') from None
