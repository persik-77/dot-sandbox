"""Chat Completions WSGI adapter. No default trusted host; no network listener."""
import base64, re
from typing import Any
from events import need, pack, parse, token
from bridge_parallel import indexed_calls, ordered_results
from bridge_recovery import reconcile_pending
from bridge_sequence import seen_call_ids

PROFILE='astra-6.2-ultra'
ROUTE=dict(profile=PROFILE,model='gpt-6.2-astra',effort='ultra',fallback=False)


def content(value:Any):
    if type(value) is str:need(value);return
    need(isinstance(value,list) and 0<len(value)<=16)
    for part in value:
        kind=part['type'];need(kind in ('text','image_url','file') and set(part)=={'type',kind})
        item=part[kind]
        if kind=='text':need(type(item) is str and item);continue
        if kind=='file':
            need(set(item)=={'filename','file_data'} and re.fullmatch(r'[A-Za-z0-9_-]{1,64}\.txt',item['filename']))
            uri=item['file_data'];prefix='data:text/plain;base64,'
        else:
            need(set(item)=={'url'});uri=item['url'];prefix='data:image/png;base64,'
        need(uri.startswith(prefix));raw=base64.b64decode(uri[len(prefix):],validate=True);need(raw)
        if kind=='file':need('\x00' not in raw.decode())
        else:need(raw.startswith(b'\x89PNG\r\n\x1a\n'))


def validate(body,history):
    need(set(body)<={'model','messages','tools','stream','reasoning_effort'} and body['model']==PROFILE)
    need(type(body.get('stream',False)) is bool and body.get('reasoning_effort','ultra')=='ultra')
    need(len(pack(body))<=262144);msgs:list[dict]=body['messages'];need(isinstance(msgs,list) and msgs and msgs[:len(history)]==history)
    tools:list[dict]=body.get('tools',[]);need(isinstance(tools,list) and len(tools)<=64);names=set()
    for spec in tools:
        need(set(spec)=={'type','function'} and spec['type']=='function');fn=spec['function']
        need(set(fn)<={'name','description','parameters'} and token(fn['name']) and fn['name'] not in names)
        need(fn['parameters']['type']=='object');names.add(fn['name'])
    tail=msgs[len(history):]
    if not history and tail and tail[0]['role']=='system':
        need(set(tail[0])=={'role','content'} and type(tail[0]['content']) is str);tail=tail[1:]
    if history and history[-1].get('tool_calls'):
        # Match a complete batch by ID. Keep the submitted request byte binding
        # and its transcript order; the helper's ordered view is not new input.
        ordered_results(history[-1]['tool_calls'],tail)
    else:
        need(len(tail)==1);msg=tail[0]
        need(set(msg)=={'role','content'} and msg['role']=='user');content(msg['content'])
    return names


def render(body,msg,request,created):
    need(msg['role']=='assistant');reason='stop';delta=dict(msg)
    if 'tool_calls' in msg:
        names={s['function']['name'] for s in body.get('tools',[])}
        delta['tool_calls']=indexed_calls(msg,names,seen_call_ids(body['messages']))
        reason='tool_calls'
    else:need(set(msg)=={'role','content'} and type(msg['content']) is str and msg['content'])
    meta=dict(id='chatcmpl-'+request,created=created,model=PROFILE)
    if not body.get('stream'):
        return pack(dict(meta,object='chat.completion',choices=[dict(index=0,message=msg,finish_reason=reason)]))
    def chunk(d,finish):
        return b'data: '+pack(dict(meta,object='chat.completion.chunk',choices=[dict(index=0,delta=d,finish_reason=finish)]))+b'\n\n'
    return chunk(delta,None)+chunk({},reason)+b'data: [DONE]\n\n'


class Provider:
    def __init__(self,events,principal,sid,binding,host:Any=None):
        self.events=events;self.p=principal;self.sid=sid;self.binding=binding;self.host=host

    def complete(self,body,req):
        h=self.host;need(h is not None and token(req) and token(self.binding))
        identity=dict(principal=self.p,subscription=self.sid,binding=self.binding,route=dict(ROUTE))
        need(h.admitted(identity) is True)
        with self.events.tx() as db:
            self.events.active(db,self.p,self.sid)
            row=db.execute('SELECT * FROM context WHERE binding=?',(self.binding,)).fetchone()
            if row:need(row['sid']==self.sid and row['principal']==self.p and row['pending'] is None)
            validate(body,parse(row['history'])['messages'] if row else [])
            need(not db.execute('SELECT 1 FROM turns WHERE req=?',(req,)).fetchone())
            if row:db.execute('UPDATE context SET pending=? WHERE binding=?',(req,self.binding))
            else:db.execute('INSERT INTO context VALUES(?,?,?,?,?)',(self.binding,self.sid,pack(dict(messages=[])),req,self.p))
        need(self.events.issue(self.p,self.sid,req,self.binding,body)=='RECEIVED')
        return self.reconcile(req)

    def reconcile(self,req):
        return reconcile_pending(self,req,render)

    def __call__(self,env,start):
        try:
            need(env.get('REMOTE_USER')==self.p and not env.get('HTTP_ORIGIN') and env['REQUEST_METHOD']=='POST')
            need(env['PATH_INFO']=='/v1/chat/completions' and env['CONTENT_TYPE'].split(';')[0]=='application/json')
            n=int(env['CONTENT_LENGTH']);need(0<n<=262144);raw=env['wsgi.input'].read(n);need(len(raw)==n)
            body=parse(raw);wire=self.complete(body,env['HTTP_IDEMPOTENCY_KEY'])
            mime='text/event-stream' if body.get('stream') else 'application/json'
        except Exception:
            start('409 Conflict',[('Content-Type','application/json'),('x-should-retry','false')]);return [pack(dict(error=dict(message='HOLD',type='invalid_request_error')))]
        start('200 OK',[('Content-Type',mime),('Cache-Control','no-store')]);return wire.splitlines(keepends=True)
