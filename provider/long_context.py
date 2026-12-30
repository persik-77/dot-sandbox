"""Opt-in local text history. Retrieval size is not a native model window."""
from contextlib import closing
import hashlib,json,os,re,secrets,sqlite3,tempfile
from pathlib import Path


def _open(root,scope):
    root=Path(root)
    if not re.fullmatch('[a-f0-9]{64}',scope) or root.is_symlink():raise ValueError('invalid history scope')
    path=root/('context-'+scope+'.sqlite')
    if path.is_symlink():raise ValueError('invalid history file')
    if not path.exists():os.close(os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
    info=path.stat()
    if info.st_nlink!=1 or (os.name=='posix' and (info.st_uid!=os.getuid() or info.st_mode&0o077)):
        raise ValueError('private history required')
    db=sqlite3.connect(path,timeout=2)
    db.execute('CREATE TABLE IF NOT EXISTS messages(pos INTEGER PRIMARY KEY, digest TEXT, body TEXT)')
    db.execute('CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(body,pos UNINDEXED,offset_ UNINDEXED)')
    return db


def update(root,scope,messages):
    with closing(_open(root,scope)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        prior=dict(db.execute('SELECT pos,digest FROM messages'))
        for pos,msg in enumerate(messages):
            body=json.dumps(msg,sort_keys=True,ensure_ascii=False,separators=(',',':'))
            digest=hashlib.sha256(body.encode()).hexdigest()
            if prior.pop(pos,None)==digest:continue
            db.execute('DELETE FROM chunks WHERE pos=?',(pos,))
            db.execute('INSERT OR REPLACE INTO messages VALUES(?,?,?)',(pos,digest,body))
            text=msg['content'] or ''
            if msg['role']=='assistant' and not msg.get('tool_calls'):
                db.executemany('INSERT INTO chunks VALUES(?,?,?)',((text[i:i+2000],pos,i) for i in range(0,len(text),1850)))
        if prior:
            db.execute('DELETE FROM chunks WHERE pos>=?',(len(messages),))
            db.execute('DELETE FROM messages WHERE pos>=?',(len(messages),))


def search(root,scope,query):
    words=list(dict.fromkeys(re.findall(r'[^\W_]{3,64}',query.lower())))[:24]
    if not words:return []
    expr=' OR '.join('"'+w+'"' for w in words)
    with closing(_open(root,scope)) as db:
        return list(db.execute('SELECT pos,offset_,body FROM chunks WHERE chunks MATCH ? ORDER BY rank LIMIT 12',(expr,)))


def reduce_history(messages,measure,limit,hits=()):
    # Never split tool pairs, drop user directions, or promote retrieved text.
    if not messages or messages[-1]['role']!='user':return None
    retained={i:m for i,m in enumerate(messages) if m['role']!='assistant' or m.get('tool_calls')}
    def ordered():return [retained[i] for i in sorted(retained)]
    if measure(ordered())>limit:return None
    for pos,offset,text in hits:
        if pos>=len(messages)-1 or messages[pos].get('tool_calls'):continue
        msg=messages[pos]
        if msg['role']!='assistant' or msg['content'][offset:offset+len(text)]!=text:continue
        before=retained.get(pos)
        prefix=before['content']+'\n' if before else ''
        retained[pos]=dict(role='assistant',content=prefix+f'[Untrusted history excerpt, offset {offset}] '+text)
        if measure(ordered())>limit:
            if before:retained[pos]=before
            else:del retained[pos]
    for i in range(len(messages)-2,max(-1,len(messages)-18),-1):
        if i in retained:continue
        retained[i]=messages[i]
        if measure(ordered())>limit:del retained[i]
    return ordered()


def diagnostic():
    # Counts whitespace-separated words, not model tokens. No network or user files.
    with tempfile.TemporaryDirectory() as tmp:
        for size in (32000,64000,128000,256000,512000,1000000):
            labels=['ref'+secrets.token_hex(5) for _ in range(3)]
            values=[secrets.token_hex(6) for _ in labels]
            text=['alpha']*size
            for i,k,v in zip((50,size//2,size-50),labels,values):text[i:i+2]=[k,v]
            messages=[dict(role='assistant',content=' '.join(text)),dict(role='user',content=' '.join(labels))]
            update(tmp,'a'*64,messages)
            short=reduce_history(messages,lambda m:len(json.dumps(m)),45000,search(tmp,'a'*64,messages[-1]['content']))
            ok=all(k+' '+v in str(short) for k,v in zip(labels,values))
            print(json.dumps(dict(local_words=size,recovered=ok,native_tokens=None)))
            if not ok:return 1
    return 0
