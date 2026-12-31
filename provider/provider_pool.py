"""Optional loopback gateway. Each node is a separate, owner-configured Provider."""
import collections,asyncio,hashlib,hmac,json,os,re,sqlite3,time
from pathlib import Path
from aiohttp import web,ClientSession,ClientTimeout,ClientError
import provider_api

class Full(Exception):pass

class Queue:
    def __init__(self,path,nodes,limit):
        self.db=sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS pins(scope TEXT PRIMARY KEY,node TEXT NOT NULL)')
        self.online=set(nodes);self.busy=set();self.limit=limit
        self.wait={n:[] for n in nodes};self.current={};self.last={};self.mean={}
        self.count=dict(self.db.execute('SELECT node,count(*) FROM pins GROUP BY node'))
    def pin(self,scope):
        row=self.db.execute('SELECT node FROM pins WHERE scope=?',(scope,)).fetchone()
        if row:return row[0]
        eligible=self.online-self.busy
        if not eligible:raise Full
        n=min(eligible,key=lambda k:(len(self.wait[k])+int(k in self.current),self.count.get(k,0),k))
        with self.db:self.db.execute('INSERT INTO pins VALUES(?,?)',(scope,n))
        self.count[n]=self.count.get(n,0)+1
        return n
    def enter(self,n,owner,interactive=True):
        if n not in self.online or len(self.wait[n])+int(n in self.current)>=self.limit:raise Full
        ticket=asyncio.get_running_loop().create_future()
        self.wait[n].append((owner,ticket,interactive,time.monotonic()));self.next(n);return ticket
    def next(self,n):
        if n in self.current:return
        jobs=self.wait[n];jobs[:]=[j for j in jobs if not j[1].cancelled()]
        if not jobs:return
        now=time.monotonic()
        # FIFO within an owner, alternate between owners, age out priority.
        first={}
        for i,j in enumerate(jobs):first.setdefault(j[0],i)
        def rank(i):
            owner,_,interactive,at=jobs[i]
            return (now-at<60,owner==self.last.get(n) if now-at<60 else False,not interactive if now-at<60 else False,i)
        owner,ticket,_,_=jobs.pop(min(first.values(),key=rank))
        self.current[n]=ticket,now;self.last[n]=owner;ticket.set_result(None)
    def leave(self,n,ticket):
        if self.current.get(n,(None,))[0] is ticket:
            _,start=self.current.pop(n);duration=time.monotonic()-start
            self.mean[n]=.8*self.mean.get(n,duration)+.2*duration
        else:
            ticket.cancel();self.wait[n][:]=[j for j in self.wait[n] if j[1] is not ticket]
        self.next(n)
    def close(self):self.db.close()


def app(root,nodes,clients,limit=8):
    if not nodes or not clients or not 1<=limit<=128:raise ValueError('invalid pool size')
    if any(not re.fullmatch('[a-zA-Z0-9_-]{1,48}',n) for n in [*nodes,*clients]):raise ValueError('invalid name')
    ports=[v['port'] for v in nodes.values()]
    if len(set(ports))!=len(ports) or not all(type(p) is int and 1024<=p<=65535 for p in ports):raise ValueError('invalid ports')
    keys=[*clients.values(),*[v['key'] for v in nodes.values()]]
    if len(set(keys))!=len(keys) or not all(re.fullmatch('[a-zA-Z0-9._-]{32,256}',k) for k in keys):raise ValueError('use separate tokens')
    q=Queue(root/'routes.sqlite',nodes,limit);q.online.clear()
    api=web.Application(client_max_size=32*1024**2)
    session=None
    metrics={name:collections.deque(maxlen=256) for name in clients}
    q.db.execute('CREATE TABLE IF NOT EXISTS timings(id INTEGER PRIMARY KEY, client TEXT, data TEXT)')
    for name in clients:
        rows=q.db.execute('SELECT data FROM timings WHERE client=? ORDER BY id DESC LIMIT 256',(name,)).fetchall()
        metrics[name].extend(json.loads(row[0]) for row in reversed(rows))
    running={}
    def record(owner,item):
        metrics[owner].append(item)
        with q.db:
            q.db.execute('INSERT INTO timings(client,data) VALUES(?,?)',(owner,json.dumps(item)))
            q.db.execute('DELETE FROM timings WHERE client=? AND id NOT IN (SELECT id FROM timings WHERE client=? ORDER BY id DESC LIMIT 256)',(owner,owner))
    def snapshot(owner):
        rows=list(metrics[owner]);summary=[]
        for n in sorted(nodes):
            history=[x for x in rows if x['node']==n]
            durations=sorted(x['total_ms'] for x in history if x['status']==200)
            ahead=[i+int(n in q.current) for i,t in enumerate(q.wait[n]) if t[0]==owner]
            summary.append(dict(name=n,online=n in q.online,active=running.get(n)==owner,
                queued=len(ahead),completed=len(durations),errors=len(history)-len(durations),
                median_ms=durations[len(durations)//2] if durations else None,
                p95_ms=durations[(len(durations)*95-1)//100] if durations else None,
                estimate_ms=round(min(ahead)*q.mean[n]*1000) if ahead and n in q.mean else None))
        return dict(nodes=summary,recent=rows,queued=sum(row['queued'] for row in summary))
    def url(n,path):return 'http://127.0.0.1:'+str(nodes[n]['port'])+path
    def auth(n):return {'Authorization':'Bearer '+nodes[n]['key']}
    async def probe(n):
        try:
            async with session.get(url(n,'/health'),headers=auth(n),allow_redirects=False,timeout=ClientTimeout(total=4)) as res:
                health=await res.json() if res.status==200 else {}
                if (health.get('authorized') is True and not health.get('pending_verification') and
                        (health.get('ready') is True or health.get('busy') is True)):
                    if health.get('busy') is True:q.busy.add(n)
                    else:q.busy.discard(n)
                    q.online.add(n);return
        except (ClientError,ValueError,TimeoutError,AttributeError):pass
        q.online.discard(n);q.busy.discard(n)
    async def check():
        while True:
            await asyncio.sleep(10);await asyncio.gather(*(probe(n) for n in nodes))
    async def manage(application):
        nonlocal session
        async with ClientSession(timeout=ClientTimeout(total=650),trust_env=False) as session:
            await asyncio.gather(*(probe(n) for n in nodes));worker=asyncio.create_task(check())
            try:yield
            finally:
                worker.cancel();await asyncio.gather(worker,return_exceptions=True);q.close()
    api.cleanup_ctx.append(manage)
    async def handle(r):
        if r.headers.get('Origin') or any(len(r.headers.getall(k))!=1 for k in r.headers):raise web.HTTPForbidden()
        token=r.headers.get('Authorization','').encode()
        owner=next((k for k,v in clients.items() if hmac.compare_digest(token,('Bearer '+v).encode())),None)
        if not owner:raise web.HTTPUnauthorized()
        if r.path=='/health':return web.json_response(dict(online=len(q.online),nodes=len(nodes)))
        if r.path=='/metrics':
            return web.json_response(snapshot(owner),headers={'Cache-Control':'no-store'})
        if r.headers.get('X-Dot-Supersede') is not None:
            raise web.HTTPConflict(text='active steering requires a direct Provider connection')
        headers={k:r.headers[k] for k in ('X-Dot-Client','X-Dot-User','X-Dot-Task','X-Stainless-Retry-Count','Idempotency-Key','X-Dot-Resume','X-Dot-Steerable','X-Dot-Supersede','X-Dot-Replay-Only','X-Dot-Reasoning-Policy','X-Dot-Store') if k in r.headers}
        try:
            binding=provider_api.binding(r.headers)
            if not binding or not binding.isascii():raise ValueError
        except ValueError:raise web.HTTPBadRequest(text='unique ASCII chat binding required')
        scope=hashlib.sha256(json.dumps([owner,headers.get('X-Dot-Client'),headers.get('X-Dot-User'),binding]).encode()).hexdigest()
        headers['X-Dot-Binding']='pool-'+scope
        if r.content_type!='application/json':raise web.HTTPUnsupportedMediaType()
        raw=await r.read()
        try:
            n=q.pin(scope)
            if n not in q.online:raise web.HTTPServiceUnavailable(text='bound provider offline; no transfer')
            ticket=q.enter(n,owner,r.headers.get('X-Dot-Priority')!='background')
        except Full:raise web.HTTPTooManyRequests(text='pool full or offline',headers={'Retry-After':'5'})
        start=time.monotonic();response=None;admitted=None;first=None
        try:
            async with asyncio.timeout(600):
                while not ticket.done():
                    await asyncio.wait([ticket],timeout=.25)
                    if not r.transport or r.transport.is_closing():raise web.HTTPRequestTimeout()
            if not r.transport or r.transport.is_closing():raise web.HTTPRequestTimeout()
            if n not in q.online:raise web.HTTPServiceUnavailable(text='bound provider offline')
            admitted=time.monotonic();running[n]=owner
            headers.update(auth(n));headers['Content-Type']='application/json'
            async with session.post(url(n,r.path),data=raw,headers=headers,allow_redirects=False) as upstream:
                if upstream.status>=300 and upstream.status<400:raise web.HTTPBadGateway()
                if upstream.status==409 and upstream.headers.get('X-Dot-Draining')=='1':q.busy.add(n)
                response=web.StreamResponse(status=upstream.status,headers={'Content-Type':upstream.headers.get('Content-Type','application/json'),'Cache-Control':'no-store','X-Dot-Queue-Ms':str(round((admitted-start)*1000))})
                await response.prepare(r)
                async for block in upstream.content.iter_any():
                    if first is None:first=time.monotonic()
                    await response.write(block)
                await response.write_eof();return response
        except (ClientError,TimeoutError,ConnectionError):
            if response is not None and response.prepared:
                if r.transport:r.transport.close()
                return response
            raise web.HTTPBadGateway(text='delivery uncertain; inspect before retry')
        finally:
            q.leave(n,ticket)
            if admitted is not None:running.pop(n,None)
            record(owner,dict(node=n,status=response.status if response is not None else None,
                queue_ms=round(((admitted or time.monotonic())-start)*1000),
                first_byte_ms=round((first-start)*1000) if first else None,
                total_ms=round((time.monotonic()-start)*1000)))
    api.router.add_get('/health',handle)
    api.router.add_get('/metrics',handle)
    for path in ('/v1/chat/completions','/hermes/v1/chat/completions'):api.router.add_post(path,handle)
    return api


def serve(filename):
    import stat
    if os.name!='posix' or os.getuid()==0:raise ValueError('pool requires an unprivileged POSIX owner')
    config=Path(filename).absolute();root=config.parent
    if config.resolve()!=config:raise ValueError('no symlinked pool paths')
    for path in (root,config):
        info=path.stat()
        if info.st_uid!=os.getuid() or info.st_mode&0o077:raise ValueError('private pool directory and file required')
    if not stat.S_ISREG(config.stat().st_mode) or config.stat().st_nlink!=1:raise ValueError('regular configuration required')
    os.umask(0o077)
    import fcntl
    with config.open() as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        data=json.load(stream);port=data.get('port',18870)
        if not 1024<=port<=65535 or port in [n['port'] for n in data['nodes'].values()]:raise ValueError('invalid pool port')
        web.run_app(app(root,data['nodes'],data['clients'],data.get('limit',8)),host='127.0.0.1',port=port,access_log=None)