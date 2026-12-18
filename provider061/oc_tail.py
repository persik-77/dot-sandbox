"""Recover a missing OpenCode JSON tail only for this process's exact last step."""
import json, re, subprocess, sys


def missing(doc, step, emitted):
    sid, mid = step['sessionID'], step['messageID']
    last = doc['messages'][-1]
    info, parts = last['info'], last['parts']
    if (doc['info']['id'] != sid or info['sessionID'] != sid or info['id'] != mid
            or info.get('error') or info.get('finish') != 'stop'
            or info.get('providerID') != 'dot-local' or info['role'] != 'assistant'
            or parts[-1].get('reason') != 'stop' or parts[-1]['type'] != 'step-finish'):
        return []
    index = next(i for i,p in enumerate(parts) if p['id']==step['id'] and p['type']=='step-start')
    if parts[index]['sessionID']!=sid or parts[index]['messageID']!=mid:return []
    tail = parts[index+1:]
    if any(p['sessionID']!=sid or p['messageID']!=mid or p['type'] not in ('text','step-finish') for p in tail):
        return []
    return [dict(type=p['type'].replace('-','_'),sessionID=sid,part=p,
                 timestamp=p.get('time',{}).get('end',info['time']['completed']),recovered=True)
            for p in tail if p['id'] not in emitted]


def run(args):
    step=None; emitted=set(); failed=False
    with subprocess.Popen(['opencode',*args],stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.buffer.write(line);sys.stdout.buffer.flush()
            try:event=json.loads(line)
            except ValueError:continue
            if not isinstance(event,dict):continue
            part=event.get('part') or {}
            if event.get('type')=='error':failed=True
            if event.get('type')=='step_start':
                step=part
                if not step.get('sessionID') or event.get('sessionID')!=step.get('sessionID'):failed=True
            if part.get('id'):emitted.add(part['id'])
            if step and event.get('type')=='step_finish' and part.get('messageID')==step.get('messageID'):step=None
        rc=proc.wait()
    if rc or failed or not step:return rc or int(failed)
    try:
        sid=step['sessionID']
        if not re.fullmatch('ses_[a-zA-Z0-9_-]+',sid):return 1
        exported=subprocess.run(['opencode','export','--pure',sid],capture_output=True,check=True,timeout=30)
        tail=missing(json.loads(exported.stdout),step,emitted)
        if not tail:raise ValueError()
        for event in tail:print(json.dumps(event,ensure_ascii=False),flush=True)
        return 0
    except (ValueError,TypeError,KeyError,IndexError,StopIteration,subprocess.SubprocessError,OSError):
        print('Incomplete OpenCode output; inspect the original session. Do not retry automatically.',file=sys.stderr)
        return 1
