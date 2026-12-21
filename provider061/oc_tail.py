"""Check OpenCode JSON stdout; opt in to one public export, never a resend."""
import json, os, re, subprocess, sys, time


def json_run(args):
    """Keep the validator in front of both spellings of --pure run."""
    args=list(args)
    pos=int(args[:1]==['--pure'])
    if args[pos:pos+1]!=['run']:return None
    options=args[pos+1:args.index('--') if '--' in args else None]
    if '--format=json' not in options and ('--format','json') not in zip(options,options[1:]):return None
    # 1.15.12 otherwise makes a separate title request on the same serialized
    # provider, with no stdout step. Don't change a supplied title or session.
    reserved={'--title','--session','--continue','--fork','--attach','-s','-c'}
    if not any(a.partition('=')[0] in reserved or a.startswith('-s') for a in options):
        args[pos+1:pos+1]=['--title','Dot']
    return args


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
    events=[]
    for p in tail:
        if p['id'] in emitted:continue
        stamp=p.get('time',{}).get('end',info['time']['completed'])
        if type(stamp) not in (int,float) or not 0 <= stamp < 10**15:return []
        fields=('id','sessionID','messageID','type','text' if p['type']=='text' else 'reason')
        events.append(dict(type=p['type'].replace('-','_'),sessionID=sid,part={k:p[k] for k in fields},
                           timestamp=stamp,recovered=True))
    return events


def _lines(proc, timeout):
    # poll() can wake on a single byte. A subsequent buffered readline(),
    # partial JSON record or closed stdout with a live process must not hang.
    if timeout is None:
        yield from proc.stdout
        return
    import select
    poll=select.poll()
    poll.register(proc.stdout,select.POLLIN)
    pending=bytearray()
    deadline=time.monotonic()+timeout
    while True:
        left=deadline-time.monotonic()
        if left<=0 or not poll.poll(max(1,int(left*1000))):
            raise subprocess.TimeoutExpired('opencode',timeout)
        chunk=os.read(proc.stdout.fileno(),65536)
        if not chunk:
            if pending:yield bytes(pending)
            if proc.poll() is None:proc.wait(timeout=max(0,deadline-time.monotonic()))
            return
        pieces=chunk.split(b'\n')
        for piece in pieces[:-1]:
            pending.extend(piece)
            yield bytes(pending)+b'\n'
            pending.clear()
            deadline=time.monotonic()+timeout
        pending.extend(pieces[-1])


def run(args, *, recover=False, first_timeout=None):
    # Emit each fixed milestone once, even across many tool steps. An outer
    # timeout can kill the wrapper before wait() returns a child exit code.
    diagnostic=os.environ.get('DOT_OPENCODE_DIAGNOSTICS')=='1'
    started=time.monotonic(); reported=set()
    def mark(stage):
        if not diagnostic or stage in reported:return
        reported.add(stage)
        try:
            print(f'dot-oc +{time.monotonic()-started:.1f}s {stage}',file=sys.stderr,flush=True)
        except (OSError,ValueError):pass

    step=None; emitted={}; failed=False; complete=False; sid=None; line=b''
    mark('launch')
    command=['opencode',*args]
    if first_timeout is not None:
        # Keep argv and pipes intact. A killed wrapper must not leave the Linux
        # client running with the provider credential in its environment.
        if sys.platform.startswith('linux') and os.access('/usr/bin/setpriv',os.X_OK):
            command[:0]=['/usr/bin/setpriv','--pdeathsig','KILL','--']
    with subprocess.Popen(command,stdout=subprocess.PIPE) as proc:
        mark('spawned')
        assert proc.stdout is not None
        lines=_lines(proc,first_timeout)
        while True:
            try:line=next(lines)
            except StopIteration:break
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                mark(('output_timeout' if line else 'first_output_timeout')+' no_export no_replay')
                print('Incomplete OpenCode output before deadline. Check the original session; do not resend.',file=sys.stderr)
                return 124
            mark('stdout_line')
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
                mark('step_start')
                if step or complete:failed=True
                step=part;emitted={}
            elif not step or part['messageID']!=step['messageID'] or part['id']==step['id'] or part['id'] in emitted:
                failed=True
            elif kind=='text':
                if not visible(part):failed=True
                else:
                    emitted[part['id']]=part['text']
                    mark('text')
            else:
                complete=part.get('reason')=='stop' and bool(emitted)
                if complete:mark('stop')
                elif part.get('reason')=='tool-calls':mark('tool_calls')
                if not complete and part.get('reason')!='tool-calls':failed=True
                step=None
        if not line:mark('stdout_empty')
        if failed:mark('invalid_events')
        mark('stdout_eof')
        rc=proc.wait()
    mark(f'exit={rc}')
    if rc:
        mark('no_export no_replay')
        return rc
    if complete and not failed:return 0
    try:
        if failed or not recover or not step or not sid:
            mark('no_export no_replay')
            raise ValueError()
        env=os.environ.copy();env.pop('DOT_LOCAL_API_KEY',None)
        mark('export')
        exported=subprocess.run(['opencode','export','--pure',sid],env=env,stdin=subprocess.DEVNULL,
                                capture_output=True,check=True,timeout=30)
        tail=missing(json.loads(exported.stdout),step,emitted)
        if not tail:raise ValueError()
        separator='' if line.endswith(b'\n') else '\n'
        print(separator+'\n'.join(json.dumps(event,allow_nan=False) for event in tail),flush=True)
        mark('recovered')
        return 0
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError,subprocess.SubprocessError,OSError) as exc:
        if 'export' in reported:
            mark('export_timeout' if isinstance(exc,subprocess.TimeoutExpired) else 'export_rejected')
        print('Incomplete OpenCode output; inspect the original session. Do not retry automatically.',file=sys.stderr)
        return 1
