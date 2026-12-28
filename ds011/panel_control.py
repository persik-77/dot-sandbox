"""Local owner control lease. No model calls, code execution or new runner grants."""
import re
import secrets
import threading
import time
from ds011 import safety
from autopilot import release


class Lease:
    def __init__(self, root, project, secret, *, minutes=15):
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',project) or len(secret)<32 or not 1<=minutes<=30:
            raise ValueError('invalid project, lease or key')
        self.root = safety.private_dir(root)
        self.project, self.key = project, secret.encode()
        self.lock = threading.Lock()
        self.until = time.monotonic()+minutes*60
        self.actions = {'pause','cancel','resume','revoke'}
        self.preview = None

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
            if not isinstance(action,str) or action not in self.actions:
                raise PermissionError('action not granted')
            if action=='resume' and row['state']!='PAUSED':
                raise PermissionError('reconcile first')
            if 'confirm' not in doc:
                ticket = secrets.token_hex(16)
                self.preview = (ticket,action,row,time.monotonic()+60)
                return dict(ticket=ticket,action=action,**row,
                    effect={'pause':'Pause the local queue only.', 'cancel':'Cancel locally. A remote turn may continue.',
                            'resume':'Resume an empty queue phase only. Never resend.',
                            'revoke':'End this control session; runner grants are unchanged.'}[action])
            saved,self.preview = self.preview,None
            if not saved or saved[:3]!=(doc['confirm'],action,row) or time.monotonic()>=saved[3]:
                raise ValueError('stale preview')
            if action=='revoke':
                self.until=0
                return dict(ok=True,action=action)
            # The runner records each transition in the same transaction, and rechecks version.
            result = release.command(action,state_root=self.root,task_id=row['task_id'],
                                     expected=(self.project,row['version']))
            return {k:result[k] for k in ('ok','action','state','version')}
