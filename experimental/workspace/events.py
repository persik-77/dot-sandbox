"""Standalone authenticated Streamable HTTP MCP (POST/JSON); NOT Coding Tools.
REMOTE_USER must come from trusted middleware. Private, persistent volume required.
"""
import base64, hashlib, hmac, http.client, ipaddress, json, os, re, secrets
import socket, sqlite3, ssl, stat, time
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from urllib.parse import urlsplit


def need(ok):
    if not ok: raise ValueError('HOLD')


def pack(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def parse(raw) -> dict:
    def unique(pairs):
        d=dict(pairs); need(len(d)==len(pairs)); return d
    obj=json.loads(raw.decode(),object_pairs_hook=unique)
    need(type(obj) is dict and len(pack(obj))<=524288)
    return obj


def stamp(now):
    return datetime.fromtimestamp(now,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def token(x):
    return type(x) is str and re.fullmatch('[a-zA-Z0-9_.:-]{1,128}',x)


def endpoint(url,hosts):
    need(url.isascii() and all(32<ord(c)<127 for c in url) and len(url)<=2048)
    u=urlsplit(url)
    need(u.scheme=='https' and u.hostname in hosts and u.netloc in (u.hostname,u.hostname+':443')
         and not u.fragment and '#' not in url and '\\' not in url and u.path.startswith('/') and not u.path.startswith('//'))
    return u.hostname,u.path+('?' + u.query if u.query else '')


def destination(url,hosts):
    host,path=endpoint(url,hosts)
    answers=socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)
    need(answers)
    for *_,addr in answers:
        ip=ipaddress.IPv4Address(addr[0]); need(ip.is_global and not ip.is_multicast and not ip.is_reserved
            and ip not in ipaddress.ip_network('192.0.0.0/24') and ip not in ipaddress.ip_network('192.88.99.0/24'))
    return host,path,answers[0][4][0]


def https(url,raw,headers,hosts):
    host,path,ip=destination(url,hosts)
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
        sock.settimeout(4); sock.connect((ip,443))
        with ssl.create_default_context().wrap_socket(sock,server_hostname=host) as tls:
            with closing(http.client.HTTPSConnection(host,timeout=4)) as c:
                c.sock=tls; c.auto_open=0
                c.request('POST',path,body=raw,headers=headers)
                with c.getresponse() as r:
                    body=r.read(4097); need(len(body)<=4096); return r.status,body


def schema(*names) -> dict:
    return dict(type='object',properties={n:dict(type='string') for n in names},required=list(names),additionalProperties=False)


FIELDS=('queue','request','binding','digest')
EVENT=dict(name='task.created',description='A task is available in this authorized queue.',delivery=['webhook'],
           inputSchema=schema('queue'),payloadSchema=schema(*FIELDS))
READ=schema(*FIELDS,'eventId')
RETURN=schema(*FIELDS,'eventId','return_id','answer')
TOOLS=[dict(name='read_task',description='Read one assigned request',inputSchema=READ),
       dict(name='return_turn',description='Record a proposed assistant message as JSON text, not an attestation',inputSchema=RETURN)]


class CallbackError(Exception): pass


class Events:
    def __init__(self,root,authorize,hosts,*,post=None,clock=time.time,create=False):
        need(root==root.resolve(strict=True) and root.is_dir() and root.stat().st_uid==os.getuid()
             and stat.S_IMODE(root.stat().st_mode)==0o700)
        self.path=root/'events.db'; self.authorize=authorize; self.hosts=frozenset(hosts); self.clock=clock
        self.post=post or (lambda u,b,h:https(u,b,h,self.hosts))
        if create: os.close(os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        st=self.path.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o600)
        with self.tx() as db:
            if create:
                db.execute('CREATE TABLE subs(id TEXT PRIMARY KEY,p,q,url,k,old,rotation,verified,expires)')
                db.execute('CREATE TABLE turns(req TEXT PRIMARY KEY,sid,event UNIQUE,fields,body,state,rid UNIQUE,answer)')
                db.execute('CREATE TABLE context(binding TEXT PRIMARY KEY,sid,history,pending,principal)')
                db.execute("CREATE TRIGGER revoke AFTER DELETE ON subs BEGIN UPDATE turns SET state='REVOKED' WHERE sid=old.id AND state!='COMMITTED'; UPDATE context SET pending='REVOKED' WHERE sid=old.id; END")
            db.execute('SELECT req FROM turns LIMIT 0')

    @contextmanager
    def tx(self):
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=5)) as db,db:
            db.row_factory=sqlite3.Row;db.execute('PRAGMA synchronous=FULL');db.execute('BEGIN IMMEDIATE');yield db

    def send(self,url,sid,mid,obj,keys):
        raw=pack(obj); ts=str(int(self.clock())); data=f'{mid}.{ts}.'.encode()+raw
        sig=' '.join('v1,'+base64.b64encode(hmac.digest(k,data,'sha256')).decode() for k in keys)
        return self.post(url,raw,{'Content-Type':'application/json','webhook-id':mid,'webhook-timestamp':ts,
                                  'webhook-signature':sig,'X-MCP-Subscription-Id':sid})

    def subscribe(self,p,a,stop):
        a=dict(a); lifetime=3600
        if not stop:
            ttl=a.pop('ttlMs',None)
            if ttl is not None:
                need(type(ttl) is int and ttl>0)
                lifetime=max(1,min(lifetime,ttl//1000))
        need(set(a) in ({'name','arguments','delivery'},{'name','arguments','delivery','cursor'}) and a.get('cursor') is None)
        args=a['arguments'];q=args['queue']; d=a['delivery'];url=d['url']
        need(a['name']==EVENT['name'] and set(args)=={'queue'} and token(q) and d['mode']=='webhook')
        need(set(d)==({'mode','url'} if stop else {'mode','url','secret'}))
        sid='sub_'+hashlib.sha256(pack([p,url,a['name'],args])).hexdigest()
        with self.tx() as db:
            if stop:
                db.execute('DELETE FROM subs WHERE id=? AND p=?',(sid,p));return {}
            need(self.authorize(p,q) is True and d['secret'].startswith('whsec_'))
            k=base64.b64decode(d['secret'][6:],validate=True);need(24<=len(k)<=64)
            row=db.execute('SELECT * FROM subs WHERE id=?',(sid,)).fetchone();now=int(self.clock())
            if row and row['expires']<=now:
                db.execute('DELETE FROM subs WHERE id=?',(sid,));row=None
            verified=row['verified'] if row else 0
            try:
                endpoint(url,self.hosts)
                if not row or not 0<=now-verified<120:
                    challenge=secrets.token_urlsafe(32);start=time.monotonic()
                    status,raw=self.send(url,sid,'verification_'+secrets.token_hex(16),dict(type='verification',challenge=challenge),[k])
                    need(200<=status<300 and time.monotonic()-start<15 and hmac.compare_digest(parse(raw)['challenge'],challenge))
                    verified=now
            except TimeoutError: raise CallbackError('timeout') from None
            except Exception: raise CallbackError('challenge_failed') from None
            old=None;until=0
            if row and row['k']!=k:old,until=row['k'],now+60
            elif row and row['rotation']>now:old,until=row['old'],row['rotation']
            need(self.authorize(p,q) is True)
            expires=now+lifetime;need(self.clock()<expires)
            db.execute('INSERT INTO subs VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET k=excluded.k,old=excluded.old,rotation=excluded.rotation,verified=excluded.verified,expires=excluded.expires',(sid,p,q,url,k,old,until,verified,expires))
            return dict(id=sid,refreshBefore=stamp(expires),cursor=None,truncated=False)

    def disconnect(self,p):
        with self.tx() as db: db.execute('DELETE FROM subs WHERE p=?',(p,))

    def active(self,db,p,sid):
        r=db.execute('SELECT * FROM subs WHERE id=? AND p=?',(sid,p)).fetchone()
        need(r and r['verified']<=self.clock()<r['expires'] and self.authorize(p,r['q']) is True)
        return r

    def issue(self,p,sid,request,binding,body):
        need(token(request) and token(binding) and type(body) is dict)
        raw=pack(body);need(len(raw)<=262144);event='evt_'+secrets.token_hex(16);ts=stamp(self.clock())
        with self.tx() as db:
            r=self.active(db,p,sid)
            fields=dict(queue=r['q'],request=request,binding=binding,digest=hashlib.sha256(raw).hexdigest())
            need(not db.execute('SELECT 1 FROM turns WHERE req=?',(request,)).fetchone())
            db.execute('INSERT INTO turns VALUES(?,?,?,?,?,?,NULL,NULL)',(request,sid,event,pack(fields),raw,'UNKNOWN'))
        # Commit irreversible intent first. Serialize revocation and outbound I/O.
        with self.tx() as db:
            r=self.active(db,p,sid);keys=[r['k']]
            need(db.execute('SELECT state FROM turns WHERE req=?',(request,)).fetchone()[0]=='UNKNOWN')
            if self.clock()<r['rotation']:keys.append(r['old'])
            obj=dict(eventId=event,name=EVENT['name'],timestamp=ts,data=fields,cursor=None)
            try: status,_=self.send(r['url'],sid,event,obj,keys)
            except Exception:return 'UNKNOWN'
            if status==410:db.execute('DELETE FROM subs WHERE id=?',(sid,))
            if not 200<=status<300:return 'UNKNOWN'
            db.execute("UPDATE turns SET state='RECEIVED' WHERE req=?",(request,));return 'RECEIVED'

    def tool(self,p,name,a):
        need(name in ('read_task','return_turn'))
        with self.tx() as db:
            t=db.execute('SELECT * FROM turns WHERE req=?',(a['request'],)).fetchone();need(t and t['state']=='RECEIVED')
            self.active(db,p,t['sid']); fields=dict(parse(t['fields']),eventId=t['event'])
            if name=='read_task':need(a==fields);return parse(t['body'])
            need(set(a)==set(RETURN['required']) and all(a[k]==v for k,v in fields.items()))
            rid=a['return_id'];answer=a['answer'].encode();need(token(rid) and 0<len(answer)<=131072)
            if t['rid']:need(t['rid']==rid and t['answer']==answer)
            else:db.execute('UPDATE turns SET rid=?,answer=? WHERE req=?',(rid,answer,t['req']))
            return dict(return_id=rid,state='UNVERIFIED')

    def rpc(self,p,m,a):
        if m=='initialize':return dict(protocolVersion='2025-03-26',capabilities=dict(events={},tools={}),serverInfo=dict(name='sandbox-events',version='0.6.0'))
        if m=='ping':return {}
        if m in ('tools/list','events/list'):
            need(not a or a=={'cursor':None});return {'tools':TOOLS} if m=='tools/list' else {'events':[EVENT]}
        if m in ('events/subscribe','events/unsubscribe'):return self.subscribe(p,a,m=='events/unsubscribe')
        if m=='tools/call':return dict(content=[dict(type='text',text=pack(self.tool(p,a['name'],a['arguments'])).decode())],isError=False)
        raise NotImplementedError

    def dispatch(self,p,method,args,meta):
        return self.rpc(p,method,args)

    def __call__(self,env,start):
        def reply(status,obj=None):
            start(status,[('Content-Type','application/json'),('Cache-Control','no-store')]);return [pack(obj) if obj else b'']
        p=env.get('REMOTE_USER');i=None
        if not token(p):return reply('401 Unauthorized')
        if env.get('HTTP_ORIGIN'):return reply('403 Forbidden')
        if env.get('REQUEST_METHOD')!='POST':return reply('405 Method Not Allowed')
        try:
            n=int(env['CONTENT_LENGTH']);need(0<n<=524288 and env['CONTENT_TYPE'].split(';')[0]=='application/json')
            raw=env['wsgi.input'].read(n);need(len(raw)==n);r=parse(raw);need(r['jsonrpc']=='2.0')
            if 'id' not in r and r['method']=='notifications/initialized':return reply('202 Accepted')
            need(type(r['id']) in (int,str));i=r['id'];a=r.get('params',{});need(type(a) is dict);meta=a.pop('_meta',None)
            return reply('200 OK',dict(jsonrpc='2.0',id=i,result=self.dispatch(p,r['method'],a,meta)))
        except CallbackError as ex:err=dict(code=-32015,message='CallbackEndpointError',data=dict(reason=str(ex)))
        except NotImplementedError:err=dict(code=-32601,message='Method not found')
        except Exception:err=dict(code=-32602,message='HOLD')
        return reply('200 OK',dict(jsonrpc='2.0',id=i,error=err))
