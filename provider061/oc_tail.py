"""Check OpenCode JSON stdout; opt in to one public export, never a resend."""
import json, os, re, subprocess, sys


def identifier(value):
    return isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,256}',value)


def visible(part):
    return (part.get('type')=='text' and isinstance(part.get('text'),str)
            and part['text'].strip() and not part.get('ignored') and not part.get('synthetic'))


def missing(doc, step, emitted):
    sid, mid = step['sessionID'], step['messageID']
    last = doc['messages'][-1]
    info, parts = last['info'], last['parts']
    if (doc['info']['id'] != sid or info['sessionID'] != sid or info['id'] != mid
            or info.get('error') or info.get('finish') != 'stop'
            or info.get('providerID') != 'dot-local' or info['role'] != 'assistant'
            or parts[-1].get('reason') != 'stop' or parts[-1]['type'] != 'step-finish'):
        return []
    if not all(identifier(p['id']) for p in parts) or len({p['id'] for p in parts})!=len(parts):return []
    index = next((i for i,p in enumerate(parts) if p['id']==step['id'] and p['type']=='step-start'),None)
    if index is None or step.get('type')!='step-start':return []
    if parts[index]['sessionID']!=sid or parts[index]['messageID']!=mid:return []
    tail = parts[index+1:]
    if (len(tail)<2 or any(p['sessionID']!=sid or p['messageID']!=mid for p in tail)
            or not all(visible(p) for p in tail[:-1])):
        return []
    # Only append a suffix, never fill holes out of order or repeat partial text.
    if isinstance(emitted,dict) and list(emitted.items())!=[(p['id'],p['text']) for p in tail[:-1]][:len(emitted)]:
        return []
    # Do not echo arbitrary private export metadata to stdout.
    fields=('id','sessionID','messageID','type','text','reason')
    return [dict(type=p['type'].replace('-','_'),sessionID=sid,part={k:p[k] for k in fields if k in p},
                 timestamp=p.get('time',{}).get('end',info['time']['completed']),recovered=True)
            for p in tail if p['id'] not in emitted]


def run(args, *, recover=False):
    step=None; emitted={}; failed=False; complete=False; sid=None; line=b''
    with subprocess.Popen(['opencode',*args],stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.buffer.write(line);sys.stdout.buffer.flush()
            try:event=json.loads(line)
            except (ValueError,RecursionError):failed=True;continue
            if not isinstance(event,dict) or not isinstance(event.get('part'),dict):failed=True;continue
            kind,part=event.get('type'),event['part']
            if kind=='error':failed=True;continue
            if kind not in ('step_start','text','step_finish'):continue
            sid=sid or event.get('sessionID')
            if (not isinstance(sid,str) or not re.fullmatch(r'ses_[a-zA-Z0-9_-]{1,252}',sid) or event.get('sessionID')!=sid
                    or part.get('sessionID')!=sid or not identifier(part.get('messageID'))
                    or not identifier(part.get('id')) or part.get('type')!=kind.replace('_','-')):
                failed=True;continue
            if kind=='step_start':
                if step or complete:failed=True
                step=part;emitted={}
            elif not step or part['messageID']!=step['messageID'] or part['id']==step['id'] or part['id'] in emitted:
                failed=True
            elif kind=='text':
                if not visible(part):failed=True
                else:emitted[part['id']]=part['text']
            else:
                complete=part.get('reason')=='stop' and bool(emitted)
                if not complete and part.get('reason')!='tool-calls':failed=True
                step=None
        rc=proc.wait()
    if rc:return rc
    if complete and not failed:return 0
    try:
        if failed or not recover or not step or not sid:raise ValueError()
        env=os.environ.copy();env.pop('DOT_LOCAL_API_KEY',None)
        exported=subprocess.run(['opencode','export','--pure',sid],env=env,stdin=subprocess.DEVNULL,
                                capture_output=True,check=True,timeout=30)
        tail=missing(json.loads(exported.stdout),step,emitted)
        if not tail:raise ValueError()
        separator='' if line.endswith(b'\n') else '\n'
        print(separator+'\n'.join(json.dumps(event,allow_nan=False) for event in tail),flush=True)
        return 0
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError,subprocess.SubprocessError,OSError):
        print('Incomplete OpenCode output; inspect the original session. Do not retry automatically.',file=sys.stderr)
        return 1
