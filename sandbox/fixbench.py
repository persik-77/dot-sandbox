"""Operator benchmark: context strategies on repository-fix tasks with hidden regression tests.

Each task injects one real-looking defect into a copy of a real repository and gives a problem statement
written from observable behaviour only. Every strategy gets the same input: the same statement and the same
45,000 UTF-16 unit budget. Hidden tests are never shown to the agent; they run afterwards on a clean copy
with the patch applied, and also guard nearby behaviour (regressions).

Two kinds of numbers are kept apart:
  * retrieval: did the faulty line reach the context, how many requests, bytes, seconds, stale chunks;
  * patch quality: patch applies, hidden tests pass, regressions, patch size. With the built-in agent this
    measures context sufficiency only: it is a context-limited oracle (not a model) that can repair the
    defect exactly when the faulty line is in the text it received. Model quality needs --agent-cmd and is
    reported as UNVERIFIED otherwise.
"""
import argparse
import difflib
import json
import os
import platform
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

from sandbox import context

SCHEMA = 'dot-sandbox.fixbench/1'
HERE = Path(__file__).resolve().parent
ORACLE = 'context-limited oracle (not a model): repairs the defect only if the faulty line is in its context'
STRATEGIES = ('prefix', 'scan', 'retrieval_stale', 'retrieval')
SCAN_CAP = 2000
TEST_TIMEOUT = 120
AGENT_TIMEOUT = 900


def wire(messages):
    return context.compact_json(dict(model='dot', messages=messages, tools=[]))


def measure(messages):
    return context.utf16_units(wire(messages))


def source_files(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in context.SKIP_DIRS)
        out += [Path(base) / f for f in sorted(files) if f.endswith('.py')]
    return sorted(out)


def load_tasks(path):
    doc = json.loads(Path(path).read_text(encoding='utf-8'))
    if doc.get('schema') != SCHEMA:
        raise SystemExit(f'{path}: expected schema {SCHEMA}')
    return doc


def mutate(root, task):
    file = Path(root) / task['file']
    text = file.read_text(encoding='utf-8')
    if text.count(task['old']) != 1:
        raise ValueError(f"{task['id']}: the original line must occur exactly once in {task['file']}")
    # The fixture and its unified diff must use the same LF bytes on every OS.
    file.write_bytes(text.replace(task['old'], task['new']).encode('utf-8'))


def hidden(root, task, only=None):
    """Run the hidden test in a scratch directory outside the copy; return (passed, summary)."""
    with tempfile.TemporaryDirectory(prefix='fixbench-test-') as tmp:
        (Path(tmp) / 'test_hidden.py').write_text(task['hidden_test'], encoding='utf-8')
        paths = [str(Path(root) / task['import_path']) if task.get('import_path') else str(root), tmp]
        env = dict(PATH=os.environ.get('PATH', ''), PYTHONPATH=os.pathsep.join(paths), PYTHONDONTWRITEBYTECODE='1',
                   HOME=tmp, TMPDIR=tmp)
        try:
            done = sp.run([sys.executable, '-B', '-m', 'unittest', '-q', *(['-k', only] if only else []), 'test_hidden'], cwd=tmp, env=env,
                          capture_output=True, text=True, timeout=TEST_TIMEOUT)
        except sp.TimeoutExpired:
            return False, 'timeout'
        tail = (done.stderr.strip().splitlines() or [''])[-1]
        return done.returncode == 0, tail[:200]


def copy_tree(src, dst):
    shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '.git'))
    return Path(dst)


# ------------------------------------------------------------------ strategies (equal input, equal budget)

def ctx_prefix(root, problem):
    body = ''
    for path in source_files(root):
        text = f'# {path.relative_to(root).as_posix()}\n' + path.read_text(encoding='utf-8', errors='replace')
        if measure([dict(role='user', content=problem + '\n' + body + text)]) > context.LIMIT:
            break
        body += text
    return [problem + '\n' + body], {}


def ctx_scan(root, problem, needle):
    """One file per request in path order until the agent has seen the faulty line, as a naive agent would."""
    sent = []
    for path in source_files(root)[:SCAN_CAP]:
        text = path.read_text(encoding='utf-8', errors='replace')
        msg = f'{problem}\n# {path.relative_to(root).as_posix()}\n{text}'
        if measure([dict(role='user', content=msg)]) > context.LIMIT:
            msg = msg[:context.LIMIT // 2]
        sent.append(msg)
        if needle in msg:
            break
    return sent, {}


def ctx_retrieval(index, problem):
    hits = index.search(problem, limit=40)
    chunks = context.retrieve(index, problem, limit=40)
    out, report = context.pack([dict(role='user', content=problem)], measure, retrieved=chunks)
    return [m['content'] for m in out], dict(hits=len(hits), stale_dropped=len(hits) - len(chunks),
                                             retrieved=len(report['retrieved']))


# ------------------------------------------------------------------ agents

def oracle(task, texts, root):
    """Fixture agent. Emits the inverse edit only when the faulty line is visible to it."""
    if not any(task['new'] in t for t in texts):
        return ''
    before = (Path(root) / task['file']).read_text(encoding='utf-8')
    after = before.replace(task['new'], task['old'], 1)
    return ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        'a/' + task['file'], 'b/' + task['file']))


def external(cmd, task, texts):
    payload = json.dumps(dict(task=task['id'], problem=task['problem'], context=texts, budget_utf16=context.LIMIT,
                              reply='a unified diff with a/ and b/ prefixes on stdout'))
    try:
        command = cmd if os.name == 'nt' else shlex.split(cmd)
        done = sp.run(command, input=payload.encode('utf-8'), capture_output=True, timeout=AGENT_TIMEOUT)
    except sp.TimeoutExpired:
        return ''
    if done.returncode != 0:
        return ''
    return done.stdout.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n')


def _external_agent_name(command):
    if os.name == 'nt':
        return command
    parts = shlex.split(command)
    return parts[0] if parts else 'external responder'


def evaluate(mutated, task, patch, work):
    """Apply the patch to a fresh copy of the defective tree and run the hidden tests there."""
    lines = [ln for ln in patch.splitlines() if ln[:1] in '+-' and not ln.startswith(('+++', '---'))]
    touched = sorted({ln[6:].split('\t')[0] for ln in patch.splitlines() if ln.startswith('+++ b/')})
    result = dict(patch_produced=bool(patch.strip()), patch_lines=len(lines), patch_bytes=len(patch.encode()),
                  files_touched=touched, applies=False, hidden_pass=False, regression_pass=False)
    if not patch.strip():
        return result
    tree = copy_tree(mutated, work)
    (tree / '.fixbench.patch').write_bytes(patch.encode('utf-8'))
    done = sp.run(['git', 'apply', '--whitespace=nowarn', '.fixbench.patch'], cwd=tree, capture_output=True, text=True)
    (tree / '.fixbench.patch').unlink()
    result['applies'] = done.returncode == 0
    if not result['applies']:
        result['apply_error'] = done.stderr.strip()[:200]
        return result
    passed, summary = hidden(tree, task)
    result.update(hidden_pass=passed, hidden_summary=summary)
    result['regression_pass'] = hidden(tree, task, only='test_regression')[0]
    return result


# ------------------------------------------------------------------ run

def run(repo, tasks, workdir, agent_cmd=None, strategies=STRATEGIES):
    workdir = Path(workdir)
    clean = copy_tree(repo, workdir / 'clean')
    started = time.monotonic()
    index = context.RepoIndex(clean, workdir / 'index')
    cold = index.sync()
    cold_s = time.monotonic() - started
    stats = index.stats()
    rows, preflight = [], []
    for task in tasks:
        mutated = copy_tree(clean, workdir / f"bug-{task['id']}")
        mutate(mutated, task)
        clean_ok, mutated_ok = hidden(clean, task)[0], hidden(mutated, task)[0]
        valid = clean_ok and not mutated_ok
        preflight.append(dict(task=task['id'], clean_passes=clean_ok, defect_fails=not mutated_ok, valid=valid))
        if not valid:
            continue
        stale_index = context.RepoIndex(mutated, workdir / 'index')  # built on the clean tree, not yet synced
        for name in strategies:
            t0 = time.monotonic()
            extra = {}
            if name == 'prefix':
                texts, extra = ctx_prefix(mutated, task['problem'])
            elif name == 'scan':
                texts, extra = ctx_scan(mutated, task['problem'], task['new'])
            elif name == 'retrieval_stale':
                texts, extra = ctx_retrieval(stale_index, task['problem'])
            else:
                s0 = time.monotonic()
                extra['sync'] = stale_index.sync()
                extra['sync_seconds'] = round(time.monotonic() - s0, 4)
                texts, more = ctx_retrieval(stale_index, task['problem'])
                extra.update(more)
            ctx_s = time.monotonic() - t0
            requests = len(texts) if name == 'scan' else 1
            sent = sum(len(wire([dict(role='user', content=t)]).encode()) for t in texts)
            in_ctx = any(task['new'] in t for t in texts)
            t1 = time.monotonic()
            patch = external(agent_cmd, task, texts) if agent_cmd else oracle(task, texts, mutated)
            agent_s = time.monotonic() - t1
            quality = evaluate(mutated, task, patch, workdir / f"eval-{task['id']}-{name}")
            shutil.rmtree(workdir / f"eval-{task['id']}-{name}", ignore_errors=True)
            rows.append(dict(task=task['id'], strategy=name,
                             retrieval=dict(fault_in_context=in_ctx, requests=requests, bytes_sent=sent,
                                            context_seconds=round(ctx_s, 4), **extra),
                             patch=dict(quality, agent_seconds=round(agent_s, 4))))
        # Restore the shared index to the clean tree for the next task.
        stale_index.close()
        index.close()
        index = context.RepoIndex(clean, workdir / 'index')
        index.sync()
        shutil.rmtree(mutated, ignore_errors=True)
    index.close()
    return dict(cold_index_seconds=round(cold_s, 3), cold=cold, index=stats, preflight=preflight, rows=rows,
                total_seconds=round(time.monotonic() - started, 1))


def summary(rows, strategies=STRATEGIES):
    out = {}
    for name in strategies:
        sel = [r for r in rows if r['strategy'] == name]
        if not sel:
            continue
        n = len(sel)
        out[name] = dict(
            tasks=n,
            fault_in_context=round(sum(r['retrieval']['fault_in_context'] for r in sel) / n, 4),
            requests_total=sum(r['retrieval']['requests'] for r in sel),
            bytes_sent_total=sum(r['retrieval']['bytes_sent'] for r in sel),
            hidden_pass=round(sum(r['patch']['hidden_pass'] for r in sel) / n, 4),
            regression_pass=round(sum(r['patch']['regression_pass'] for r in sel if r['patch']['applies'])
                                  / max(1, sum(r['patch']['applies'] for r in sel)), 4),
            patch_lines_total=sum(r['patch']['patch_lines'] for r in sel),
            stale_dropped_total=sum(r['retrieval'].get('stale_dropped', 0) for r in sel),
            context_seconds_total=round(sum(r['retrieval']['context_seconds'] for r in sel), 3))
    return out


def markdown(report):
    lines = [f"# Fix benchmark ({report['agent_kind']})", '',
             f"Agent: {report['agent']}", f"Model quality: {report['model_quality']}", '',
             f"Corpus: {report['corpus']['files']} indexed files, {report['corpus']['bytes']} bytes; "
             f"cold index {report['cold_index_seconds']} s.", '',
             '| Strategy | Tasks | Fault in context | Requests | Bytes sent | Hidden tests pass | Regressions pass '
             '| Patch lines | Stale chunks dropped |', '|---|---|---|---|---|---|---|---|---|']
    for name, s in report['summary'].items():
        lines.append(f"| {name} | {s['tasks']} | {s['fault_in_context']} | {s['requests_total']} | {s['bytes_sent_total']} "
                     f"| {s['hidden_pass']} | {s['regression_pass']} | {s['patch_lines_total']} | {s['stale_dropped_total']} |")
    lines += ['', 'Retrieval columns measure what reached the context. Patch columns with the oracle agent measure '
              'context sufficiency, not model quality.']
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--repo', type=Path, required=True, help='a copy of the real repository (never modified)')
    parser.add_argument('--tasks', type=Path, default=HERE / 'fixbench_tasks.json')
    parser.add_argument('--agent-cmd', help='command that reads the task JSON on stdin and prints a unified diff')
    parser.add_argument('--only', action='append', choices=STRATEGIES)
    parser.add_argument('--out', type=Path, required=True, help='directory for report.json and report.md')
    args = parser.parse_args(argv)
    doc = load_tasks(args.tasks)
    strategies = tuple(args.only or STRATEGIES)
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fixbench-') as tmp:
        result = run(args.repo.resolve(strict=True), doc['tasks'], tmp, args.agent_cmd, strategies)
    report = dict(schema=SCHEMA, corpus=dict(result['index'], description=doc.get('corpus', '')),
                  agent_kind='external agent' if args.agent_cmd else 'fixture',
                  agent=f'external: {_external_agent_name(args.agent_cmd)}' if args.agent_cmd else ORACLE,
                  model_quality=('operator-run: see agent; one run, no repetition' if args.agent_cmd else
                                 'UNVERIFIED: no model was called'),
                  budget_utf16=context.LIMIT, host=dict(system=platform.system(), machine=platform.machine(),
                                                         python=platform.python_version()),
                  **{k: v for k, v in result.items() if k != 'index'}, summary=summary(result['rows'], strategies))
    (args.out / 'report.json').write_text(json.dumps(report, indent=1), encoding='utf-8')
    (args.out / 'report.md').write_text(markdown(report), encoding='utf-8')
    print(markdown(report))
    return 0 if all(p['valid'] for p in result['preflight']) else 1


if __name__ == '__main__':
    sys.exit(main())
