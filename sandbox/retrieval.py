"""Opt-in multi-query retrieval; inputs are the problem and a local index only."""
from collections import Counter
from math import log
import re
from sandbox import context

STOP = frozenset('the a an as at of in on for by is if it do no to this that with then there from and or are was were should must have be not but can does using when which its so these has get use than into after before them instead out one all also what will through'.split())

def words(text):
    for term in re.findall(r'[^\W_]+', text.casefold()):
        if term in STOP or len(term) < 2 or len(term) > 64:
            continue
        yield term
        if len(term) > 4 and term.endswith('s'):
            yield term[:-1]


def rank(index, problem, *, decisions='', limit=75):
    terms = list(dict.fromkeys(words(problem)))[:64]
    queries = [terms[i:i+8] for i in range(0, len(terms), 8)]
    queries += [list(words(decisions))[:12]] if decisions else []
    rows, prior = {}, Counter()
    def expand(query, weight):
        for i, hit in enumerate(index.search(' '.join(query), limit=90)):
            k = hit['path'], hit['start']
            rows[k] = hit
            prior[k] += weight / (1 + i/12)
    for q in queries:
        expand(q, 1)
    # Discover dependency names in top hits, including imports from related tests.
    links = Counter()
    for key, _ in prior.most_common(16):
        h = rows[key]
        text = index.read(h['path'], h['start'], h['end'])
        if not text:
            continue
        imports = re.findall(r'^\s*(?:from|import)\s+([\w.]+)', text, re.M)
        links.update(t for t in words(' '.join(imports) + ' ' + h['symbols']) if t in terms or len(t)>7)
    if links:
        queries.append([k for k,v in links.most_common(12)])
        expand(queries[-1], .35)
    # Re-rank short spans, not whole files. Prefer implementation to examples,
    # keeping tests eligible. Reserve exact paths, line ranges and file digests.
    spans, df = [], Counter()
    for key, row in rows.items():
        path, start = key
        text = index.read(path, start, row['end'])
        if not text:
            continue
        lines = text.splitlines(True)
        names = set(words(path+' '+row['symbols']))
        for i in range(0,len(lines),20):
            part = ''.join(lines[i:i+20])
            matched = set(words(part)).intersection(terms)
            if not matched:
                continue
            df.update(matched)
            spans.append((key,i,part,matched,names.intersection(terms)))
    def score(item):
        key,i,part,match,names = item
        path = key[0]
        code = path.endswith(('.py','.js','.ts','.rs','.go','.cpp','.java','.sh'))
        weight = (.68 if re.search(r'(^|/)(tests?/|test_)',path) else 1) if code else .5
        return weight * (sum(1+log((len(spans)+1)/(df[t]+1)) for t in sorted(match)) + 2*len(names) + prior[key])
    selected = []
    for key, i, part, _, _ in sorted(spans, key=score, reverse=True)[:limit]:
        path,start = key
        end = start+i+len(part.splitlines())-1
        if index.read(path,start+i,end) == part:
            selected.append(dict(path=path,start=start+i,end=end,text=part,sha=rows[key]['sha']))
    return selected, dict(queries=len(queries), candidates=len(rows))


def prepare(index, messages, measure, *, enabled=False, decisions='', checkpoint=None, executed=()):
    problem = next(m['content'] for m in reversed(messages) if m['role']=='user')
    if enabled:
        chunks, stats = rank(index,problem,decisions=decisions)
    else:
        chunks, stats = context.retrieve(index,problem,limit=40), dict(queries=1)
    if checkpoint is not None:
        stats['checkpoint'] = checkpoint.save('retrieval',messages,executed_tool_calls=executed)
    result, info = context.pack(messages,measure,retrieved=chunks)
    return result, dict(info,**stats)
