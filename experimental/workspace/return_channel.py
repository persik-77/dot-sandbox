"""Opt-in single-user MCP workspace return. Not ChatGPT transcript verification."""
import os,stat,time,secrets,hashlib,hmac,sqlite3,json,re
from pathlib import Path
"""Capabilities address a bounded in-memory snapshot, never host paths."""
import hashlib,re,json
NAMES=('dot_echo_probe','dot_list','dot_read','dot_sha256','dot_find','dot_stats','dot_json_keys')

def check(name,args):
    if name not in NAMES or type(args)!=dict: raise ValueError('tool')
    if name in NAMES[:2]:
        if args: raise ValueError('unexpected argument')
    elif name=='dot_find':
        if set(args)!={'text'} or type(args['text'])!=str or not 1<=len(args['text'])<=100:raise ValueError('query')
    elif set(args)!={'file'} or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}\.(txt|md|json|py)',args['file']): raise ValueError('file')

def snapshot(files):
    if len(files)>32: raise ValueError('count')
    items=dict(files)
    for k,v in items.items():
        check('dot_read',{'file':k})
        if type(v)!=str or len(v.encode())>4096: raise ValueError('size')
    def run(name,args):
        check(name,args)
        if name=='dot_list': return sorted(items)
        if name=='dot_find':
            return [[k,i] for k,v in sorted(items.items()) for i,line in enumerate(v.splitlines(),1) if args['text'] in line][:24]
        if name not in NAMES[2:] or args['file'] not in items: raise ValueError('not granted')
        value=items[args['file']]
        if name=='dot_stats':return dict(bytes=len(value.encode()),lines=len(value.splitlines()))
        if name=='dot_json_keys':
            obj=json.loads(value)
            if type(obj)!=dict:raise ValueError('object required')
            return sorted(obj)[:32]
        return value if name=='dot_read' else hashlib.sha256(value.encode()).hexdigest()
    return run

def unwrap(fn):
    if fn['name']=='tool_call':
        wrapper=json.loads(fn['arguments'])
        if set(wrapper)!={'calls'} or len(wrapper['calls'])!=1: raise ValueError('batch')
        c=wrapper['calls'][0]
        if set(c)!={'name','arguments'}: raise ValueError('wrapper')
        fn={'name':c['name'],'arguments':json.dumps(c['arguments'],sort_keys=True,separators=(',',':'))}
    check(fn['name'],json.loads(fn['arguments']))
    return fn
from bridge import validate,render,pack,parse,need,token

def take(d,name,uid):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=d)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(fd);need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==uid and 0<s.st_size<=65536)
        raw=f.read(65537);need(len(raw)==s.st_size);return raw

class WorkspaceReturn:
    def __init__(self,parent,ledger,uid,send,timeout=150):
        self.parent,self.uid,self.send,self.timeout=Path(parent),uid,send,timeout
        need(self.parent.resolve(strict=True)==self.parent and self.parent.stat().st_uid==os.getuid() and not self.parent.stat().st_mode&0o022)
        self.db=sqlite3.connect(ledger);self.db.execute('CREATE TABLE IF NOT EXISTS turns(req TEXT PRIMARY KEY, binding TEXT UNIQUE, history BLOB, pending TEXT, proof TEXT)');self.db.execute('CREATE TABLE IF NOT EXISTS used(id TEXT PRIMARY KEY)')
        self.db.execute("CREATE TABLE IF NOT EXISTS receipts(req TEXT PRIMARY KEY,wire BLOB)")
    def complete(self,body,req,binding):
        need(token(req) and token(binding) and len(req)<=64 and len(binding)<=64 )
        with self.db as db:
            db.execute('INSERT INTO used VALUES(?)',(req,))
            prev=db.execute('SELECT history,pending FROM turns WHERE binding=?',(binding,)).fetchone()
            need(not prev or prev[1] is None);validate(body,json.loads(prev[0]) if prev else [])
            need(all((type(m['content']) is str or m.get('tool_calls')) and m['role'] in ('user','assistant','system','tool') for m in body['messages']))
            db.execute('INSERT INTO turns VALUES(?,?,?,?,?) ON CONFLICT(binding) DO UPDATE SET req=excluded.req,pending=excluded.pending',(req,binding,b'[]',req,None))
        name='turn-'+secrets.token_hex(16)
        challenge=secrets.token_hex(16);raw=pack(dict(challenge=challenge,request=req,messages=body['messages'],profile=body['model'],tools=body.get('tools',[])))
        flags=os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY
        parent=os.open(self.parent,flags)
        try:
            st=os.fstat(parent);need(st.st_uid==os.getuid() and not st.st_mode&0o022)
            os.mkdir(name,0o700,dir_fd=parent);folder=os.open(name,flags,dir_fd=parent)
        finally:os.close(parent)
        try:
            os.fchown(folder,-1,self.uid)
            with os.fdopen(os.open('input.json',os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o400,dir_fd=folder),'wb') as f:
                f.write(raw);os.fchown(f.fileno(),-1,self.uid);os.fchmod(f.fileno(),0o440)
            os.mkdir('out',0o700,dir_fd=folder);fd=os.open('out',flags,dir_fd=folder)
            os.fchown(fd,-1,self.uid);os.fchmod(fd,0o770);os.fchmod(folder,0o750)
        finally:os.close(folder)
        try:
            self.send(name)
            end=time.monotonic()+self.timeout
            while True:
                try: answer=take(fd,'reply.json',self.uid);break
                except FileNotFoundError:
                    if time.monotonic()>end:raise TimeoutError('UNKNOWN; do not resend')
                    time.sleep(.5)
            obj=parse(answer);need(set(obj) in ({'challenge','request','content'},{'challenge','request','tool_calls'}) and hmac.compare_digest(obj['challenge'],challenge) and obj['request']==req)
            msg=dict(role='assistant',content=obj.get('content'))
            if 'tool_calls' in obj:
                need(1<=len(obj['tool_calls'])<=4 and sum(len(m.get('tool_calls',[])) for m in body['messages'])+len(obj['tool_calls'])<=8)
                for call in obj['tool_calls']:
                    fn=call['function'];args=parse(fn['arguments'].encode());check(fn['name'],args)
                    fn['arguments']=json.dumps(args,sort_keys=True,separators=(',',':'))
                msg['tool_calls']=obj['tool_calls']
            else:need(type(msg['content']) is str and msg['content'].strip())
            wire=render(body,msg,req,int(time.time()))
            proof=hashlib.sha256(raw+b'\0'+answer).hexdigest()
            with self.db as db:
                if req.startswith("job-"):db.execute("INSERT INTO receipts VALUES(?,?)",(req,wire))
                need(db.execute('UPDATE turns SET history=?,pending=NULL,proof=? WHERE binding=? AND pending=?',(pack(body['messages']+[msg]),proof,binding,req)).rowcount==1)
            return wire
        finally:os.close(fd)
    def __call__(self,env,start):
        try:
            need(env['REMOTE_USER']=='owner' and not env.get('HTTP_ORIGIN') and env['REQUEST_METHOD']=='POST' and env['PATH_INFO']=='/v1/chat/completions' and env['CONTENT_TYPE'].split(';')[0]=='application/json')
            n=int(env['CONTENT_LENGTH']);need(0<n<=65536);raw=env['wsgi.input'].read(n);need(len(raw)==n);body=parse(raw)
            wire=self.complete(body,env['HTTP_IDEMPOTENCY_KEY'],env['HTTP_X_DOT_BINDING'])
        except Exception as e:
            start('409 Conflict',[('Content-Type','application/json'),('x-should-retry','false')]);return [pack(dict(error=dict(message='HOLD',type=type(e).__name__)))]
        start('200 OK',[('Content-Type','text/event-stream' if body.get('stream') else 'application/json'),('Cache-Control','no-store'),('X-Dot-Source','mcp-workspace')]);return [wire]