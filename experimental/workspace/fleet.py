"""One writer for the owner queue. Only a GET may follow a committed claim."""
import os,sys,sqlite3,json,http.client,hashlib,time,re,fcntl,socket
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import repair

from ap_service import evaluate_tick,PackageAdapters
from ap_service.contract import decision
PORT={1:18832,3:18833,4:18834,9:18839}

def intent(s):
    return decision(s,'ASSIGN','owner queue',digest=s['checkpoint']['digest'])

def choose(s):
    slot=min(s['allowed_slots'],key=lambda x:(s['checkpoint']['load'][x],x))
    return decision(s,'ASSIGN','least assigned available',slot_id=slot,digest=s['checkpoint']['digest'])

def verify(s,i,r):
    return r['payload']['slot_id'] in s['allowed_slots'] and i['payload']['digest']==r['payload']['digest']==s['checkpoint']['digest']

def plan(task,q,slots,paused):
    names={'dot'+str(n):v for n,v in slots.items() if n in PORT}
    if not names:return None
    digest=hashlib.sha256(q.encode()).hexdigest()
    s=dict(version=1,project_id='workspace',task_id=task,status='READY',revision=1,attempt=1,now_utc=int(time.time()),requirements=[],dependencies=[],evidence=[],history=[],artifacts=[],allowed_slots=list(names),workers=list(names),checkpoint=dict(digest=digest,load=names),limits={},policy=dict(mode='PAUSE' if paused else 'RUN'))
    r=evaluate_tick(s,packages=PackageAdapters(decide=intent,assign=choose,route_proof=verify))
    if r['action']=='ASSIGN' and verify(s,intent(s),r):return int(r['payload']['slot_id'][3:])

def request(n,task,q):
    key=Path('/etc/dot-return/access'+('' if n==1 else str(n))).read_text().strip()
    c=http.client.HTTPConnection('127.0.0.1',PORT[n],timeout=4 if q is None else 134)
    headers={'Authorization':'Bearer '+key}
    try:
        if q is None:c.request('GET','/receipt/job-'+task,headers=headers)
        else:
            headers.update({'Content-Type':'application/json','Idempotency-Key':'job-'+task,'X-Dot-Binding':'queue-'+task})
            c.request('POST','/v1/chat/completions',json.dumps(dict(model='astra-6.2-ultra',messages=[dict(role='user',content=q)])),headers)
        res=c.getresponse()
        if res.status!=200:return None
        data=json.loads(res.read(262144));ch=data['choices'][0];msg=ch['message'];ans=msg['content']
        if data['id']=='chatcmpl-job-'+task and ch['finish_reason']=='stop' and msg['role']=='assistant' and type(ans)==str and ans.strip():return ans
    except (OSError,http.client.HTTPException,ValueError,TypeError,KeyError,IndexError):return None
    finally:c.close()

def available(n):
    if (ROOT/('pause'+str(n))).exists():return False
    try:
        with socket.create_connection(('127.0.0.1',PORT[n]),timeout=.5):return True
    except OSError:return False

def init(db):
    repair.init(db)
    db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, prompt TEXT, state TEXT, answer TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS fleet(id TEXT PRIMARY KEY, slot INTEGER NOT NULL, started INTEGER NOT NULL, recovered INTEGER DEFAULT 0)')
    db.execute('CREATE TABLE IF NOT EXISTS expected(id TEXT PRIMARY KEY, value TEXT NOT NULL)')

def finish(db,t,a,recovery):
    if a is None:return
    with db:
        check=db.execute('SELECT value FROM expected WHERE id=?',(t,)).fetchone()
        state=('accepted' if a.strip()==check[0] else 'review') if check else 'returned'
        changed=db.execute("UPDATE jobs SET answer=?,state=? WHERE id=? AND state='unknown'",(a,state,t)).rowcount
        if changed and recovery:db.execute('UPDATE fleet SET recovered=1 WHERE id=?',(t,))

def tick(db,send=request,online=available):
    repair.advance(db)
    with ThreadPoolExecutor(4) as pool:
        old=db.execute("SELECT jobs.id,slot FROM jobs LEFT JOIN fleet USING(id) WHERE state='unknown'").fetchall()
        if any(n not in PORT for t,n in old):return
        for t,f in [(t,pool.submit(send,n,t,None)) for t,n in old]:finish(db,t,f.result(),True)
        if (ROOT/'pause').exists():return
        free={n:db.execute('SELECT count(*) FROM fleet WHERE slot=?',(n,)).fetchone()[0] for n in PORT if online(n)}
        for n, in db.execute("SELECT slot FROM jobs JOIN fleet USING(id) WHERE state='unknown'"):free.pop(n,None)
        jobs=[]
        while free and not (ROOT/'pause').exists():
            with db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute("SELECT id,prompt FROM jobs WHERE state='ready' ORDER BY rowid LIMIT 1").fetchone()
                if not row:break
                t,q=row
                if not re.fullmatch('[a-z0-9-]{5,48}',t) or not 0<len(q)<9000:raise ValueError('job')
                n=plan(t,q,free,(ROOT/'pause').exists())
                if n not in free:break
                db.execute("UPDATE jobs SET state='unknown' WHERE id=? AND state='ready'",(t,))
                db.execute('INSERT INTO fleet(id,slot,started) VALUES(?,?,?)',(t,n,int(time.time())))
            free.pop(n);jobs.append((t,pool.submit(send,n,t,q)))
        for t,f in jobs:finish(db,t,f.result(),False)
    repair.advance(db)

if __name__=='__main__':
    os.umask(0o077)
    with (ROOT/'fleet.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db=sqlite3.connect(ROOT/'queue.sqlite');init(db)
        if sys.argv[1:]==['submit']:repair.submit(db,**json.load(sys.stdin))
        elif not sys.argv[1:]:tick(db)
        else:raise SystemExit('use submit')
