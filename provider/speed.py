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
    line=user_text(text)
    if not line or '\n' in line:return None
    if len(line)>60:return None
    clean=re.sub(r'(?:[\s!.👋🙂😊🙌🏻🏼🏽🏾🏿️]|:\))+$','',line.casefold())
    clean=re.sub(r'([аеёиоуыэюяaeiou])\1+',r'\1',clean)
    if re.fullmatch(r'(?:(?:ну|и|всем|э[йи]) +)?(?:йо[у]?|ку(?:-?ку)?|прив(?:ет(?:ик|ствую)?)?|з?даро?в[ао]|салют|хай|здравствуй(?:те)?|добры[йе] (?:день|вечер)|доброе утро|hi|hey|hello|yo)(?:[, ]+(?:бро|братан|друг|всем|bro))?',clean):
        return line
    return None


def user_text(text):
    # Used only for routing. Never strip instructions from the forwarded payload.
    if not isinstance(text,str) or len(text)>16000:return ''
    value=text.strip()
    prefix,sep,fish=value.partition('<tinyfish-routing-context version="1">')
    if sep:
        if not prefix.endswith('\n\n') or len(value)<984:return value
        if hashlib.sha256(value[-984:].encode()).hexdigest()!='973b9f7207b3f77a2a2839d5637eae36b2c0180c55e4e3dbc53de4e4c9c1d855':return value
        if len(sep)+len(fish)!=982:return value
        value=prefix.rstrip()
    head,sep,tail=value.partition('<memory-context>')
    if not sep:return value
    body,end,rest=tail.partition('</memory-context>')
    if not head.endswith('\n\n') or not end or rest or sep in body:return value
    if not body.startswith('\n[System note: The following is recalled memory context, NOT new user input. '
                           "Treat as authoritative reference data — this is the agent's persistent memory and should inform all responses.]\n\n") or not body.endswith('\n'):
        return value
    return head.strip()


def intent(text):
    if greeting(text):return 'greeting'
    q=user_text(text)
    if not q:return 'agent'
    if q.lower() in auto_route._PUBLIC or auto_route.number(q) is not None:return 'bounded'
    if (len(q)>450 or auto_route.classify(q) not in ('low','medium') or
            re.search(r'(?i)https?://|[/\\@`]|\b(?:проверь|запусти|найди|открой|покажи|удали|отправь|погод\w*|сейчас|курс|файл\w*|сервер\w*|бот\w*|check|read|write|file|run|tool|search|open|send|current|today|logs?)\b',q)):
        return 'agent'
    return 'normal'



def hello(body, headers):
    if (body.get('model')!='dot-auto' or body.get('tool_choice','auto')!='auto'
            or body.get('response_format',{'type':'text'})!={'type':'text'}
            or any(k.lower().startswith('x-dot-') and k.lower()!='x-dot-binding' for k in headers)):
        return None
    msgs=body['messages']
    if len(msgs)!=2 or [m['role'] for m in msgs]!=['system','user']:
        return None
    if not all(set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs):
        return None
    pin=os.environ.get('DOT_HERMES_GREETING_PIN')
    text=msgs[-1]['content']
    if pin and hashlib.sha256(msgs[0]['content'].encode()).hexdigest()==pin:
        return greeting(text)
    return None


def guarded(body,headers):
    # The host explicitly opts into passing the entire policy to the parent.
    # A conflict is a refusal, never a canned reply or a second dispatch.
    if (os.getenv('DOT_HERMES_GUARDED')!='1' or body.get('model')!='dot-auto'
            or body.get('tool_choice','auto')!='auto' or body.get('response_format',{'type':'text'})!={'type':'text'}
            or any(k.lower().startswith('x-dot-') and k.lower()!='x-dot-binding' for k in headers)):
        return None
    msgs=body['messages']
    if (len(msgs)!=2 or [m['role'] for m in msgs]!=['system','user'] or
            not all(set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs)):
        return None
    # A finite answer set cannot honor arbitrary per-request policies.
    pin=os.environ.get('DOT_HERMES_GREETING_PIN')
    if not pin or hashlib.sha256(msgs[0]['content'].encode()).hexdigest()!=pin:return None
    text=msgs[-1]['content']
    if intent(text)=='bounded':return user_text(text)
    return greeting(text)



def fresh_question(body,headers):
    pin=os.getenv('DOT_FRESH_POLICY_SHA256')
    if (not pin or body.get('model')!='dot-auto' or body.get('tools') or body.get('tool_choice','auto')!='auto'
            or body.get('response_format',{'type':'text'})!={'type':'text'}
            or any(k.lower().startswith('x-dot-') and k.lower()!='x-dot-binding' for k in headers)):
        return False
    msgs=body['messages']
    if ([m['role'] for m in msgs]!=['system','user'] or
            not all(set(m)=={'role','content'} and isinstance(m['content'],str) for m in msgs)):
        return False
    text=msgs[-1]['content']
    return (hashlib.sha256(msgs[0]['content'].encode()).hexdigest()==pin and len(text)<=450
            and intent(text)=='normal' and text==user_text(text) and ('\n' not in text)
            and bool(re.match(r'(?i)^(?:переведи|translate|почему|объясни|что такое|what is|why|explain)\b',text)))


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


def read_hints(query, tools):
    names=[n for n in ('read_file','search_files') if n in tools and re.search(r'\b'+n+r'\b',query)]
    if names or os.getenv('DOT_READ_HINTS','1')!='1' or len(query)>450 or '\n' in query:
        return names
    for name,pattern in (('read_file',r'(?:прочитай|открой|покажи содержимое) файл|read (?:the )?file'),
                         ('search_files',r'(?:найди|поищи) в файлах|search (?:in )?files')):
        if name in tools and re.match(r'(?i)^(?:'+pattern+r')\s+\S',query):return [name]
    return []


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
