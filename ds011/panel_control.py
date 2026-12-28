"""Local owner control lease. No model calls, code execution or new runner grants."""
import re
import hashlib
from contextlib import closing
import secrets
import threading
import time
from ds011 import safety, memory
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
        self.preview = None
        self.diff_sha, self.notes = diff_sha, notes
        self.remaining=12

    def _inspect(self, row):
        data=dict(seconds=int(self.until-time.monotonic()),remaining=self.remaining,
                  allowed=sorted(self.actions),entries=[],diff=None)
        if self.notes:
            store,key=self.notes
            with closing(memory.Store(store)) as db:
                entries=db.list(key,scope='project')
                data['entries']=[dict(id=e['id'],version=e['version'],kind=e['kind'],
                                      body=safety.check_text(e['body'])) for e in entries[:30]]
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

    def request(self,key,doc):
        with self.lock:
            if not secrets.compare_digest(key.encode(),self.key) or time.monotonic()>=self.until:
                raise PermissionError('expired')
            if not isinstance(doc,dict):
                raise ValueError('request object required')
            row = self._read(doc.get('task'))
            action = doc.get('action')
            if action=='inspect':return self._inspect(row)
            if action=='forget' and self.notes:
                entry=doc.get('entry')
                found=next((x for x in self._inspect(row)['entries'] if x['id']==entry),None)
                if not found or type(doc.get('version')) is not int or doc['version']!=found['version']:
                    raise ValueError('entry unavailable or changed; inspect again')
                row=dict(row,entry=entry,entry_version=found['version'])
            elif action=='restrict':
                if not self.remaining:raise PermissionError('no changes available')
            elif not isinstance(action,str) or action not in self.actions:
                raise PermissionError('action not granted')
            if not self.remaining and action!='revoke':raise PermissionError('lease exhausted')
            if action=='resume' and row['state']!='PAUSED':
                raise PermissionError('reconcile first')
            if 'confirm' not in doc:
                ticket = secrets.token_hex(16)
                self.preview = (ticket,action,row,time.monotonic()+60)
                return dict(ticket=ticket,action=action,**row,
                    effect={'pause':'Pause the local queue only.', 'cancel':'Cancel locally. A remote turn may continue.',
                            'resume':'Resume an empty queue phase only. Never resend.',
                            'forget':'Permanently forget note '+str(row.get('entry',''))+' v'+str(row.get('entry_version','')),
                            'restrict':'Remove resume and cancel for this session and limit remaining changes to one.',
                            'revoke':'End this control session; runner grants are unchanged.'}[action])
            saved,self.preview = self.preview,None
            if not saved or saved[:3]!=(doc['confirm'],action,row) or time.monotonic()>=saved[3]:
                raise ValueError('stale preview')
            if action=='revoke':
                self.until=0
                return dict(ok=True,action=action)
            self.remaining-=1
            if action=='restrict':
                self.actions.difference_update({'resume','cancel'})
                self.remaining=min(self.remaining,1)
                return dict(ok=True,action=action,state='Lease restricted')
            if action=='forget':
                store,project=self.notes
                with closing(memory.Store(store)) as db:
                    if not db.forget(project,row['entry'],expected_version=row['entry_version']):
                        raise ValueError('stale entry')
                return dict(ok=True,action=action,state='Note removed')
            # The runner records each transition in the same transaction, and rechecks version.
            result = release.command(action,state_root=self.root,task_id=row['task_id'],
                                     expected=(self.project,row['version']))
            return {k:result[k] for k in ('ok','action','state','version')}