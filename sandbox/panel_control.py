"""Local owner control lease. No model calls, code execution or new runner grants."""
import re
import os
import json
import hashlib
from contextlib import closing
import secrets
import threading
import time
from sandbox import safety, memory
from autopilot import release


class Lease:
    def __init__(self, root, project, secret, *, minutes=15, diff_sha=None, notes=None):
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',project) or len(secret)<32 or not 1<=minutes<=30:
            raise ValueError('invalid project, lease or key')
        self.root = safety.private_dir(root)
        self.project, self.key = project, secret.encode()
        self.lock = threading.Lock()
        self.until = time.monotonic()+minutes*60
        self.actions = {'pause','cancel','resume','revoke'}
        if notes:self.actions.update(('create','edit','forget'))
        self.preview = None
        self.diff_sha, self.notes = diff_sha, notes
        self.remaining=12

    def _inspect(self, row, query='', offset=0):
        if not isinstance(query,str) or len(query)>200 or type(offset) is not int or not 0<=offset<=memory.MAX_ENTRIES:
            raise ValueError('invalid filter')
        data=dict(seconds=int(self.until-time.monotonic()),remaining=self.remaining,
                  allowed=sorted(self.actions),entries=[],diff=None,total=0,offset=offset,
                  kinds=list(memory.KINDS) if self.notes else [])
        if self.notes:
            store,key=self.notes
            with closing(memory.Store(store)) as db:
                entries=db.list(key,scope='project')
                entries=[e for e in entries if query.casefold() in e['body'].casefold()]
                entries.sort(key=lambda e:(e['updated'],e['id']),reverse=True)
                data['total']=len(entries)
                data['entries']=[dict(id=e['id'],version=e['version'],kind=e['kind'],source=e['source'],
                                      body=safety.check_text(e['body'])) for e in entries[offset:offset+30]]
        if self.diff_sha and row['state']=='COMPLETED':
            patch=self.root/'autopilot'/'exports'/row['task_id']/'changes.patch'
            if patch.resolve()!=patch or safety.private_file(patch).stat().st_size>131072:
                raise PermissionError('unapproved patch')
            raw=patch.read_bytes()
            if hashlib.sha256(raw).hexdigest()==self.diff_sha:
                data['diff']=safety.check_text(raw.decode('utf-8'),allow_patch=True)
        return data

    def _read(self, task):
        if not isinstance(task,str) or not re.fullmatch('[a-f0-9]{32}',task):
            raise ValueError('invalid task')
        rows = release.command('status',state_root=self.root)['tasks']
        row = next((r for r in rows if r['task_id']==task and r['project']==self.project),None)
        if not row:
            raise ValueError('task unavailable')
        return row

    def _audit(self,action,row):
        # Do not log keys, confirmation tickets or note text.
        path=safety.private_file(self.root/'panel-actions.jsonl')
        line=dict(ts=time.time(),action=action,project=self.project,task=row['task_id'],
                  version=row['version'],allow=row.get('allow',[]),limit=row.get('limit',0))
        fd=os.open(path,os.O_APPEND|os.O_CREAT|os.O_WRONLY|getattr(os,'O_NOFOLLOW',0),0o600)
        with os.fdopen(fd,'a') as out:
            out.write(json.dumps(line)+'\n')
            out.flush();os.fsync(out.fileno())

    def request(self,key,doc):
        with self.lock:
            if not secrets.compare_digest(key.encode(),self.key) or time.monotonic()>=self.until:
                raise PermissionError('expired')
            if not isinstance(doc,dict):
                raise ValueError('request object required')
            saved=self.preview
            if 'confirm' in doc:self.preview=None
            row=self._read(doc.get('task'))
            action=doc.get('action')
            if action=='inspect':return self._inspect(row,doc.get('query',''),doc.get('offset',0))
            if not isinstance(action,str) or (action!='restrict' and action not in self.actions):
                raise PermissionError('action not granted')
            if not self.remaining and action!='revoke':raise PermissionError('lease exhausted')
            if action=='resume' and row['state']!='PAUSED':raise PermissionError('reconcile first')
            effect={'pause':'Pause the local queue only.', 'cancel':'Cancel locally. A remote turn may continue.',
                    'resume':'Resume an empty queue phase only. Never resend.',
                    'revoke':'End this control session; runner grants are unchanged.'}.get(action)
            if action=='restrict':
                default=sorted(self.actions-{'resume','cancel','revoke'})
                allow=doc.get('allow',default);limit=doc.get('limit',min(1,self.remaining-1))
                if (not isinstance(allow,list) or not all(isinstance(a,str) and a in self.actions for a in allow)
                        or type(limit) is not int or not 0<=limit<self.remaining):
                    raise PermissionError('may only narrow current lease')
                row.update(allow=sorted(set(allow)|{'revoke'}),limit=limit)
                effect='Keep only '+', '.join(row['allow'])+f'; {limit} writes left. No runner permissions change.'
            if action in ('edit','forget'):
                store,project=self.notes
                entry=doc.get('entry')
                with closing(memory.Store(store)) as db:
                    found=db.get(project,entry)
                if (not found or found['scope']!='project' or found['status']!='active'
                        or found['expires'] is not None and found['expires']<=time.time()
                        or type(doc.get('version')) is not int or doc['version']!=found['version']):
                    raise ValueError('entry unavailable or changed; inspect again')
                if action=='edit' and found['source']!='owner':raise PermissionError('protected provenance')
                row.update(entry=entry,entry_version=found['version'])
                effect=f"{action.title()} {entry} v{found['version']}: {safety.check_text(found['body'])}"
            if action in ('create','edit'):
                body=safety.check_text(doc.get('body'))
                if not body.strip() or len(body.encode())>memory.MAX_BODY:raise ValueError('invalid note')
                row['body']=body
                if action=='create':
                    kind=doc.get('kind')
                    if kind not in memory.KINDS:raise ValueError('invalid kind')
                    row['kind']=kind
                    effect=f'Create owner {kind}: {body}'
                else:effect+='\nReplace with: '+body
            if 'confirm' not in doc:
                ticket=secrets.token_hex(16)
                self.preview=(ticket,action,row,time.monotonic()+60)
                return dict(ticket=ticket,action=action,**row,effect=effect)
            if not saved or saved[:3]!=(doc['confirm'],action,row) or time.monotonic()>=saved[3]:
                raise ValueError('stale preview')
            if action in ('restrict','revoke'):
                self._audit(action,row)
                if action=='revoke':
                    self.until=0
                    return dict(ok=True,action=action)
                self.actions=set(row['allow']);self.remaining=limit
                return dict(ok=True,action=action,state='Lease restricted')
            self.remaining-=1
            if action in ('create','edit','forget'):
                store,project=self.notes
                with closing(memory.Store(store)) as db:
                    if action=='create':
                        entry=db.add(project,kind,body,source='owner',worktree=project,panel=True)
                        state='Note saved'
                    elif action=='edit':
                        db.update(project,entry,body,expected_version=row['entry_version'],panel=True)
                        state='Note updated'
                    else:
                        if not db.forget(project,entry,expected_version=row['entry_version']):
                            raise ValueError('stale entry')
                        state='Note removed'
                return dict(ok=True,action=action,state=state,entry=entry)
            # The runner records each transition in the same transaction, and rechecks version.
            result = release.command(action,state_root=self.root,task_id=row['task_id'],
                                     expected=(self.project,row['version']))
            return {k:result[k] for k in ('ok','action','state','version')}
