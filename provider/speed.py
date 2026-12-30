"""Hermes-only turn optimizations. No ambient session, history or tool access."""
import hashlib
import json
import os
import re
import secrets
import time

import auto_route


def greeting(text):
    if not isinstance(text,str) or len(text)>16000:
        return None
    line,sep,tail=text.strip().partition('\n')
    if sep and not tail.strip().startswith(('<memory-context>\n','<tinyfish-routing-context ')):return None
    if sep and not re.fullmatch(r'\s*(?:<memory-context>.*?</memory-context>\s*)?(?:<tinyfish-routing-context version="1">\s*TinyFish tool-routing guidance:.*?(?:unavailable|available) rather than silently dropping it\.(?:\s*</tinyfish-routing-context>)?)?' ,tail,re.S):
        return None
    return line if line.lower().removesuffix('!') in auto_route._GREETINGS else None


def hello(body, headers):
    if (body.get('model')!='dot-auto' or body.get('tool_choice','auto')!='auto'
            or body.get('response_format',{'type':'text'})!={'type':'text'}
            or any(k.lower().startswith('x-dot-') for k in headers)):
        return None
    msgs=body['messages']
    if len(msgs)!=2 or [m['role'] for m in msgs]!=['system','user']:
        return None
    if not all(set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs):
        return None
    pin=os.environ.get('DOT_HERMES_GREETING_PIN')
    if not pin or hashlib.sha256(msgs[0]['content'].encode()).hexdigest()!=pin:
        return None
    return greeting(msgs[-1]['content'])


def local_title(body):
    # Never echo the system prompt, private recalled context or tool results.
    opening=next((m.get('content') for m in body.get('messages',[]) if isinstance(m,dict) and m.get('role')=='user'),None)
    title='Dot'
    if isinstance(opening,str) and opening.strip():
        first=opening.strip().splitlines()[0]
        if not first.startswith(('<','[')) and not re.search(r'(?i)https?://|password|token|key|парол|ключ|[A-Za-z0-9_-]{18}',first):
            title=' '.join(first.split()[:7])[:56] or title
    return dict(id='chatcmpl-'+secrets.token_hex(12),object='chat.completion',
                created=int(time.time()),model=body['model'],dot={'route':'local-title'},
                choices=[dict(index=0,finish_reason='stop',message=dict(role='assistant',
                  content=json.dumps({'title':title}) if body.get('response_format') else title))])


def index(tools):
    return {'available_tools':list(tools),'schema_request':'Before any tool call return only {"need":["name"]} for up to 8 needed names. Otherwise return {"content":"answer"}.'}


def resolve(raw,tools):
    obj=json.loads(raw)
    if not isinstance(obj,dict) or set(obj)!={'need'}:
        return None
    names=obj['need']
    if not isinstance(names,list) or not 1<=len(names)<=8 or not all(isinstance(n,str) and n in tools for n in names):
        raise ValueError('unknown tool request')
    return {n:tools[n] for n in names}
