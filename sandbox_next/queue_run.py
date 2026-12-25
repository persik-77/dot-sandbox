"""Explicit, local single-file queue. Never replay a claimed run after a crash."""
import fcntl
import json
import re
import secrets
import sys
import time
from hashlib import sha256

from .executor import docker, require, run
from .owner_check import review
from .project_grant import claimed
from .registry import _directory, _id


_SCHEMA = """CREATE TABLE IF NOT EXISTS copy_queue(
    task TEXT PRIMARY KEY, token TEXT UNIQUE, args TEXT, proposal BLOB,
    revision TEXT, status TEXT, receipt TEXT)"""


def current(book, args, rev):
    g, _ = book.review_source(*args[:4])
    require(g['revision'] == rev)
    return g


def cleanup(token, image):
    require(re.fullmatch('[a-f0-9]{48}',token))
    ids = docker('ps','-aq','--no-trunc','--filter','label=dot.copy.job='+token).decode().split()
    for cid in ids:
        require(re.fullmatch('[a-f0-9]{64}',cid))
        item, = json.loads(docker('inspect','--type=container',cid))
        require(item['Id']==cid and item['Image']==image and
                item['Config']['Labels']['dot.copy.job']==token)
        require(docker('rm','-f','-v',cid).decode().strip()==cid)


def finish(book, task, token, status, result=None):
    with book._tx(write=True) as db:
        if result is not None:
            role, grant = book._active(db,task,result.pop('project'),int(time.time()))
            require(role=='primary' and grant['revision']==result['source_sha'])
        changed = db.execute("UPDATE copy_queue SET status=?,receipt=?,proposal=NULL "
                             "WHERE task=? AND token=? AND status='running'",
                             (status,json.dumps(result) if result else None,task,token))
        require(changed.rowcount==1)


def drain(book):
    counts = dict(done=0,blocked=0,interrupted=0)
    with _directory(book._state,state=True) as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        with book._tx() as db:
            # Retain tombstones. An outstanding daemon create may finish after
            # an interrupted client's first recovery sweep.
            stale = dict(db.execute("SELECT token,args FROM copy_queue WHERE status IN ('interrupted','uncertain')"))
            rows = db.execute("SELECT task,token,args,status FROM copy_queue "
                              "WHERE status IN ('running','queued') ORDER BY status DESC,rowid LIMIT 32").fetchall()
        if stale:
            labels = docker('ps','-a','--filter','label=dot.copy.job','--format','{{.Label "dot.copy.job"}}')
            for token in set(labels.decode().splitlines()).intersection(stale):
                cleanup(token,json.loads(stale[token])[4])
        for task,token,raw,status in rows:
            args = json.loads(raw)
            if status=='running':
                cleanup(token,args[4])
                finish(book,task,token,'interrupted')
                counts['interrupted'] += 1
                continue
            with book._tx(write=True) as db:
                proposal,rev = db.execute("SELECT proposal,revision FROM copy_queue "
                                          "WHERE task=? AND token=? AND status='queued'",(task,token)).fetchone()
                db.execute("UPDATE copy_queue SET status='running' WHERE task=?",(task,))
            started = False
            try:
                current(book,args,rev)
                started = True
                result = run(book,*args,proposal=proposal,job=token)
                current(book,args,rev)
                result['project'] = args[0]
                finish(book,task,token,'done',result)
            except Exception:
                # No output on failure. Cleanup of an uncertain submission must
                # succeed before clearing the durable running marker.
                if started:
                    cleanup(token,args[4])
                finish(book,task,token,'uncertain' if started else 'blocked')
                counts['blocked'] += 1
            else:
                counts['done'] += 1
    return counts


def command(book, action, args):
    require(sys.platform=='linux')
    with book._tx(write=True) as db:
        db.execute(_SCHEMA)
    if action=='enqueue' and len(args)==6:
        require(re.fullmatch('sha256:[a-f0-9]{64}',args[4]) and re.fullmatch('[a-f0-9]{64}',args[5]))
        proposal = sys.stdin.buffer.read(65537)
        doc = review(book,*args[:4],proposal=proposal)
        with book._tx(write=True) as db:
            require(not claimed(db,args[2]))
            db.execute("INSERT INTO copy_queue VALUES (?,?,?,?,?,'queued',NULL)",
                       (args[2],secrets.token_hex(24),json.dumps(args),proposal,doc['source_sha']))
        return dict(queued=True,after_sha=doc['after_sha'])
    if action=='drain' and not args:
        return drain(book)
    if action=='export-copy' and len(args)==1:
        with book._tx(write=True) as db:
            raw,rev,receipt = db.execute("SELECT args,revision,receipt FROM copy_queue "
                                         "WHERE task=? AND status='done'",(_id(args[0]),)).fetchone()
            fields = json.loads(raw)
            current(book,fields,rev)
            doc = json.loads(receipt)
            require(doc['source_sha']==rev and doc['stdout_sha256']==fields[5] and
                    doc['patch_sha']==sha256(doc['patch'].encode()).hexdigest())
            # Keep the writer lock through delivery. A blocked pipe can delay
            # revocation, but a successful revoke cannot race a later flush.
            print(json.dumps(doc, sort_keys=True), flush=True)
            return None
    raise ValueError
