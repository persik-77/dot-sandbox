"""Compare two retrieval paths on one pinned, unmodified corpus. No remote calls."""
import argparse, json, statistics, tempfile, time, platform, shutil, resource
from pathlib import Path
from sandbox import context, fixbench as fb, retrieval


def compare(repo, tasks):
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        root = fb.copy_tree(repo,work/'repo')
        idx = context.RepoIndex(root,work/'cache')
        idx.sync()
        rows = []
        for task in tasks:
            path = root/task['file']
            previous = path.read_bytes()
            assert fb.hidden(root,task)[0],task['id']
            fb.mutate(root,task)
            assert not fb.hidden(root,task)[0],task['id']
            idx.sync()
            for enabled in (False, True):
                runs = []
                for _ in range(3):
                    t0 = time.perf_counter()
                    out, info = retrieval.prepare(idx,[dict(role='user',content=task['problem'])],fb.measure,enabled=enabled)
                    encoded = fb.wire(out)
                    runs.append(time.perf_counter()-t0)
                    assert out[0]['content']==task['problem'] and context.utf16_units(encoded)<=context.LIMIT
                ranges = info['retrieved']
                hit = any(r['path']==task['file'] and task['new'] in idx.read(r['path'], r['start'], r['end']) for r in ranges)
                patch = fb.oracle(task,[m['content'] for m in out],root) if hit else ''
                ev = fb.evaluate(root,task,patch,work/'eval')
                if (work/'eval').exists():shutil.rmtree(work/'eval')
                rows.append(dict(id=task['id'],multi=enabled,hit=hit,oracle_hidden=ev['hidden_pass'],
                    queries=info['queries'],files=len({r['path'] for r in ranges}),utf16=info['final'],
                    bytes=len(encoded.encode()),token_estimate=context.token_estimate(encoded),
                    seconds=runs,median=statistics.median(runs),spread=max(runs)-min(runs)))
            path.write_bytes(previous)
            idx.sync()
        stats = idx.stats()
        idx.close()
        return dict(rows=rows, index=stats,disk=sum(f.stat().st_size for f in (work/'cache').iterdir()),
                    architecture=platform.machine(),python=platform.python_version(),model='UNVERIFIED',
                    model_calls=0,transport_calls=0,rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('repo',type=Path)
    p.add_argument('tasks',type=Path)
    args=p.parse_args()
    print(json.dumps(compare(args.repo,fb.load_tasks(args.tasks)['tasks'])))
