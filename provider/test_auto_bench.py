"""Run directly to measure only local routing + prompt construction, no driver."""
from statistics import median
from time import perf_counter_ns
import unittest

import provider_api
import server


# Supplied 0.7.2 observation. Offsets except transfer, which is a duration.
# Neither first visible text nor a 0.7.3 sample can be inferred from this.
WARM_TEXT_ULTRA_072_MS = dict(before_driver=34, transfer=636, helper_seen=20536, total=20616)
TAG = 'a'*12


def fixtures():
    def request(text,model=provider_api.AUTO_MODEL,**kw) -> dict:
        return dict(model=model,messages=[dict(role='user',content=text)],**kw)
    yield 'direct',request('hello'),None
    yield 'ordinary',request('What is a queue?'),None
    yield 'complex',request('Compare two queue designs.'),None
    yield 'hard',request('Prove correctness.'),None
    yield 'manual',request('hello','astra-6.2-ultra'),None
    yield 'manual-stream',request('hello','astra-6.2-ultra',stream=True),None
    yield 'manual-max',request('hello','gpt-6.2-astra',reasoning_effort='max'),None
    b = request('Explain queues')
    _,config,_ = server.prompt(b,server.prepare(b),TAG,None)
    b['messages'].append(dict(role='assistant',content='FIFO '*1000))
    previous = (2,server.digest(b['messages']),config,'fixture-child')
    b['messages'].append(dict(role='user',content='Continue'))
    yield 'history-fresh',b,None
    yield 'history-resume',b,previous


def sample(b,previous):
    report = {}
    parts = server.prepare(b)
    _,_,expected = server.prompt(b,parts,TAG,previous,report)
    return parts[-1],report['browser_units'],expected


class Benchmark(unittest.TestCase):
    def test_trace_reference_only(self):
        trace = WARM_TEXT_ULTRA_072_MS
        submitted = trace['before_driver']+trace['transfer']
        self.assertEqual(trace['helper_seen']-submitted,19866)
        self.assertEqual(trace['total']-trace['helper_seen'],80)
        self.assertNotIn('first_write',trace)

    def test_route_matrix_and_wire_units(self):
        results = {name:sample(b,prev) for name,b,prev in fixtures()}
        self.assertEqual([x[0] for x in results.values()],
                         [None,'medium','high','ultra','ultra','ultra','max','medium','medium'])
        self.assertLess(results['direct'][1],results['manual'][1])
        self.assertLess(results['history-resume'][1],results['history-fresh'][1])
        self.assertEqual(results['history-resume'][2],'fixture-child')
        self.assertIsNone(results['history-fresh'][2])


if __name__=='__main__':
    print('Historical warm text Ultra 0.7.2 only (ms):',WARM_TEXT_ULTRA_072_MS)
    print('Synthetic local prepare + prompt only, 201 runs, no Dot or HTTP latency')
    print('case effort utf16 median_us')
    for name,b,previous in fixtures():
        level,units,_ = sample(b,previous)
        elapsed = []
        for _ in range(201):
            start = perf_counter_ns()
            sample(b,previous)
            elapsed.append(perf_counter_ns()-start)
        print(name,level or '-',units,round(median(elapsed)/1000,2))
