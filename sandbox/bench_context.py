"""Offline retrieval benchmark on the deterministic stress repository.

Accuracy here is retrieval accuracy: whether the held-out answer is inside the packed request. It is not
model accuracy; no model is called and every request is simulated (counted, not sent).
"""
import argparse
import json
import os
import platform
import resource
import shutil
import statistics
import tempfile
import time
from pathlib import Path

from sandbox import context, stress


def wire(messages):
    return context.compact_json(dict(model='dot', messages=messages, tools=[]))


def measure(messages):
    return context.utf16_units(wire(messages))


def files_in_order(root):
    return sorted(p for p in Path(root).rglob('*.py'))


def baseline_prefix(root, question):
    """B0: one request filled with whole files in path order until the limit."""
    body, sent = '', 0
    for path in files_in_order(root):
        text = f'# {path.relative_to(root)}\n' + path.read_text()
        if measure([dict(role='user', content=question + '\n' + body + text)]) > context.LIMIT:
            break
        body += text
    msg = [dict(role='user', content=question + '\n' + body)]
    sent = len(wire(msg).encode())
    return wire(msg), 1, sent


def baseline_scan(root, question, answer):
    """B1: an agent reads one file per request in path order until the answer is seen."""
    requests = sent = 0
    for path in files_in_order(root):
        msg = [dict(role='user', content=question + '\n' + path.read_text())]
        requests += 1
        sent += len(wire(msg).encode())
        if answer in msg[0]['content']:
            return True, requests, sent
    return False, requests, sent


def candidate(index, question):
    hits = context.retrieve(index, question, limit=40)
    out, report = context.pack([dict(role='user', content=question)], measure, retrieved=hits)
    return wire(out), 1, len(wire(out).encode()), report


def run(files, lines, runs, workdir):
    rows = []
    for r in range(runs):
        work = Path(tempfile.mkdtemp(dir=workdir))
        os.chmod(work, 0o700)
        meta = stress.generate(work / 'repo', files=files, lines=lines, seed=11)
        t = time.perf_counter()
        index = context.RepoIndex(meta['root'], work / 'cache')
        index.sync()
        cold = time.perf_counter() - t
        t = time.perf_counter()
        index.sync()
        warm = time.perf_counter() - t
        disk = sum(p.stat().st_size for p in (work / 'cache').iterdir())
        result = dict(run=r, cold_index_s=cold, warm_sync_s=warm, index_bytes=disk, repo_bytes=meta['bytes'],
                      repo_tokens_estimate=meta['tokens_estimate'], tasks=[])
        tasks = [(k, n['query'], n['code']) for k, n in meta['needles'].items()]
        for label, question, answer in tasks:
            t = time.perf_counter()
            text, req, sent, report = candidate(index, question)
            q = time.perf_counter() - t
            b0, _, b0_sent = baseline_prefix(meta['root'], question)
            found, b1_req, b1_sent = baseline_scan(meta['root'], question, answer)
            result['tasks'].append(dict(id='needle-' + label, candidate_hit=answer in text, candidate_requests=req,
                                        candidate_bytes=sent, candidate_query_s=q, candidate_units=measure([]) and
                                        context.utf16_units(text), b0_hit=answer in b0, b0_requests=1,
                                        b0_bytes=b0_sent, b1_hit=found, b1_requests=b1_req, b1_bytes=b1_sent))
        stress.make_stale(meta)
        stale = meta['stale']
        before = [h['text'] for h in context.retrieve(index, stale['query'])]
        index.sync()
        after = [h['text'] for h in context.retrieve(index, stale['query'])]
        result['stale_excluded_before_resync'] = not any(stale['old'] in t for t in before)
        result['fresh_after_resync'] = any(stale['new'] in t for t in after) and not any(stale['old'] in t for t in after)
        index.close()
        shutil.rmtree(work)
        rows.append(result)
    return rows


def summary(rows):
    def stat(values):
        return dict(median=statistics.median(values), min=min(values), max=max(values))
    tasks = [t for r in rows for t in r['tasks']]
    return dict(
        runs=len(rows), repo_bytes=rows[0]['repo_bytes'], repo_tokens_estimate=rows[0]['repo_tokens_estimate'],
        cold_index_s=stat([r['cold_index_s'] for r in rows]), warm_sync_s=stat([r['warm_sync_s'] for r in rows]),
        index_bytes=stat([r['index_bytes'] for r in rows]),
        candidate_query_s=stat([t['candidate_query_s'] for t in tasks]),
        hit_rate=dict(candidate=sum(t['candidate_hit'] for t in tasks) / len(tasks),
                      b0_prefix=sum(t['b0_hit'] for t in tasks) / len(tasks),
                      b1_scan=sum(t['b1_hit'] for t in tasks) / len(tasks)),
        requests=dict(candidate=stat([t['candidate_requests'] for t in tasks]),
                      b0_prefix=stat([t['b0_requests'] for t in tasks]),
                      b1_scan=stat([t['b1_requests'] for t in tasks])),
        bytes=dict(candidate=stat([t['candidate_bytes'] for t in tasks]),
                   b0_prefix=stat([t['b0_bytes'] for t in tasks]), b1_scan=stat([t['b1_bytes'] for t in tasks])),
        stale_excluded_before_resync=all(r['stale_excluded_before_resync'] for r in rows),
        fresh_after_resync=all(r['fresh_after_resync'] for r in rows))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--files', type=int, default=1200)
    parser.add_argument('--lines', type=int, default=400)
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp())
    os.chmod(work, 0o700)
    rows = run(args.files, args.lines, args.runs, work)
    shutil.rmtree(work)
    data = dict(machine=dict(system=platform.system(), machine=platform.machine(), python=platform.python_version(),
                             cpus=os.cpu_count()),
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                note='Simulated requests only; retrieval accuracy, not model accuracy.',
                summary=summary(rows), runs=rows)
    text = json.dumps(data, indent=1)
    if args.out:
        args.out.write_text(text)
    print(json.dumps(dict(data['summary'], peak_rss_kib=data['peak_rss_kib']), indent=1))


if __name__ == '__main__':
    main()
