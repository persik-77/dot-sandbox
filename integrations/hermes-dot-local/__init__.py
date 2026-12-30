"""Optional middleware for a dedicated local Dot endpoint, no global hooks."""
import hashlib
import os
import re


def route(request, *, session_id='', base_url='', model='', **kwargs):
    url=os.getenv('HERMES_DOT_LOCAL_URL','http://127.0.0.1:18893/hermes/v1')
    if not re.fullmatch(r'http://127[.]0[.]0[.]1:[0-9]{1,5}/hermes/v1',url):return None
    if (not session_id or not isinstance(session_id,str) or not isinstance(base_url,str)
            or base_url.rstrip('/')!=url or not isinstance(request,dict)
            or model not in ('dot-auto','gpt-6.2-astra','astra-6.2-ultra')
            or request.get('model')!=model or not isinstance(request.get('messages'),list)):return None
    headers=request.get('extra_headers') or {}
    if not isinstance(headers,dict) or any(k.lower().startswith('x-dot-') for k in headers):return None
    identity=hashlib.sha256((url+'\0'+session_id).encode()).hexdigest()
    return {'request':dict(request,extra_headers={**headers,'X-Dot-Binding':'hermes-session-'+identity}),
            'source':'hermes-dot-local'}


def register(ctx):
    ctx.register_middleware('llm_request',route)
