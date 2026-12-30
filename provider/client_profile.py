"""Summarize content-free timing evidence. Never opens a network connection."""
import argparse
import json
from math import isfinite
from statistics import median

LIMITS = {'greeting':3000,'ordinary':7000,'followup':5000,'difficult':15000}
STAGES = {'prepare':('received','submitted'), 'visible_to_client':('visible','client'),
          'first_text':('received','client'), 'total':('received','finish'),
          'tool_delivery':('tool_ready','tool_sent'), 'parent_delay':('helper_end','parent_received')}

def provider_traces(lines):
    """Existing server JSONL. These timings never prove client delivery."""
    intervals={'prepare':('started','launch'),'transfer':('launch','submitted'),
               'source':('submitted','first'),'tail':('first','source_end'),
               'finish':('source_end','finished')}
    data={name:[] for name in intervals}
    incomplete=0
    for line in lines:
        if not line.startswith('{'): continue
        try: r=json.loads(line)
        except ValueError: continue
        if not isinstance(r,dict) or not ('source_end' in r or {'started','launch'}<=r.keys()): continue
        if any(type(r.get(k)) not in (int,float) or not isfinite(r[k]) or r[k]<0
               for pair in intervals.values() for k in pair) or any(r[b]<r[a] for a,b in intervals.values()):
            incomplete+=1
            continue
        for name,(a,b) in intervals.items(): data[name].append((r[b]-r[a])*1000)
    return dict(scope='server only',complete=len(data['prepare']),incomplete=incomplete,
                median_ms={k:round(median(v),3) for k,v in data.items() if v})

def summary(rows):
    groups={}
    seen=set()
    for r in rows:
        group=(r['phase'],r['route'],r['scenario'],r['warm'])
        phase,route,case,warm=group
        if phase not in ('before','after') or route not in ('dot','api','hermes') or case not in LIMITS or type(warm)!=bool:
            raise ValueError('invalid series')
        key=group+(r['index'],)
        if key in seen or type(r['index'])!=int or not 1<=r['index']<=10:
            raise ValueError('duplicate or invalid sample')
        seen.add(key)
        g=groups.setdefault(group,{'errors':0,'times':{}})
        if r['ok'] is not True:
            g['errors']+=1
            continue
        # All timestamps must be captured on one collector monotonic clock.
        t=r['monotonic_ms']
        if not {'received','client','finish'}<=t.keys() or any(type(v) not in (int,float) or not isfinite(v) or v<0 for v in t.values()):
            raise ValueError('incomplete or invalid timing')
        chain=[t[s] for s in ('received','submitted','visible','client','finish') if s in t]
        if chain!=sorted(chain): raise ValueError('non-monotone trace')
        for name,(a,b) in STAGES.items():
            if a in t and b in t:
                if t[b]<t[a]: raise ValueError('negative duration')
                g['times'].setdefault(name,[]).append(t[b]-t[a])
    result=[]
    for (phase,route,case,warm),g in sorted(groups.items()):
        stats={}
        for name,values in g['times'].items():
            limit={'first_text':LIMITS[case],'tool_delivery':500,'visible_to_client':300}.get(name)
            stats[name]=dict(n=len(values),median_ms=median(values),max_ms=max(values),min_ms=min(values),
                            met=median(values)<=limit if limit and len(values)==10 and not g['errors'] else None)
        result.append(dict(phase=phase,route=route,scenario=case,warm=warm,errors=g['errors'],stats=stats))
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jsonl')
    parser.add_argument('--server',action='store_true')
    args=parser.parse_args()
    with open(args.jsonl,encoding='utf8') as f:
        print(json.dumps(provider_traces(f) if args.server else summary(json.loads(line) for line in f),indent=2))
