"""Independent offline QA for merge15za. No output files; private test fixtures only."""
import collections
import contextlib
import hashlib
import importlib
import inspect
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest

if sys.argv[1:] not in (["check"], ["."]):
    raise SystemExit("use: python3 -I -B -S <script> check [or . on a disposable checkout]")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve(strict=True)
os.chdir(ROOT)
if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
    raise SystemExit("require -I -B -S")
expected = {path: h for h, path in (line.split("  ",1) for line in
            (HERE / "merge15za_1.sha256").read_text().splitlines())}
def evidence():
    mismatches = []
    for path, digest in expected.items():
        p = ROOT / path
        if p.resolve(strict=True) != p or hashlib.sha256(p.read_bytes()).hexdigest() != digest:
            mismatches.append(path)
    if mismatches:
        raise RuntimeError(("HASH_MISMATCH", mismatches))
    return len(expected)

def out(*values):
    print(*values, sep="\t", flush=True)

def guards(event, args):
    if event == "subprocess.Popen":
        exe, argv, cwd, env = args
        src = ROOT/"watcher/runner.py"
        if (exe == sys.executable and list(argv) == [exe, "-I", "-S", "-B", str(src), "--isolated-profile"]
                and env == {} and Path(cwd).resolve() == src.parent):
            return
        raise RuntimeError("unexpected child")
    if event.startswith("socket.") or event in ("os.fork","os.forkpty","os.posix_spawn","os.system","os.exec"):
        raise RuntimeError("unexpected external action")

sys.addaudithook(guards)
tempfile.tempdir = str(ROOT)
os.environ["HOME"] = str(ROOT)
os.environ["DOT_HOME"] = str(ROOT / "unused-dot-home")
sys.path.insert(0,str(ROOT))
started = time.time()
out("BEFORE",time.strftime("%FT%TZ", time.gmtime()),sys.version.split()[0],evidence())
from watcher import config_live, launch, runner
from autopilot import a016

launch._require_release()
all_source = (HERE / "merge15za_1.tsv").read_text().splitlines()
targets = {name: tag for tag,name in (r.split("\t") for r in all_source)}
assert len(targets)==len(all_source)==140
assert all(re.fullmatch(r"(?:tests|watcher)\.[A-Za-z0-9_.]+\.test_[A-Za-z0-9_]+", n)
           and "test_two_processes" not in n for n in targets)
loader = unittest.TestLoader()
def flatten(t):
    if isinstance(t,unittest.TestSuite):
        for sub in t:
            yield from flatten(sub)
    else:
        yield t
tests = {}
labels = {}
def add(group, selector):
    picks = list(flatten(loader.loadTestsFromName(selector)))
    if not picks or loader.errors:
        raise RuntimeError(("DISCOVERY",selector,loader.errors))
    for obj in picks:
        name = obj.id()
        if name not in tests:
            tests[name] = obj
            labels[name] = group

for n, g in targets.items():
    add(g, n)
assert list(tests)==list(targets)
for g, selector in [
    ("CLOCK", "tests.test_ap016"),
    ("CLOCK", "tests.test_finish15y_cycle.Requests"),
    ("NEW_CLOCK", "tests.test_repair15z_a016"),
    ("NEW_COLD", "tests.test_repair15z_preflight.ColdBoundary"),
    ("NEW_INTEGRATION", "tests.test_repair15z_preflight.ColdIntegration"),
    ("NEW_QUEUE", "watcher.tests.test_repair15z_queue"),
    ("QUEUE", "watcher.tests.test_coordinator_queue"),
    ("QUEUE", "watcher.tests.test_j3_4_reconcile"),
    ("RECEIVER", "tests.test_transport15"),
    ("IMPORTS", "tests.test_j3_1_imports"),
    ("OBSERVER", "tests.test_j3_2_atspi_preflight"),
    ("OBSERVER", "tests.test_finish15y_watcher.PinnedTransport"),
]:
    add(g,selector)
for name in tests:
    file = Path(sys.modules[name.rsplit(".",2)[0]].__file__).resolve().relative_to(ROOT)
    assert file.as_posix() in expected
out("DISCOVERED",len(tests),"historical",len(targets),"required",len(launch._REQUIRED))
path_code = config_live._path.__code__
thread_code = threading.Thread.start.__code__
checker_code = runner._check.__code__
counts = collections.Counter()
def local(f, e, a):
    if f.f_code is path_code and e=="exception" and a[0] is ValueError:
        raw = f.f_locals.get("value")
        if type(raw) is str and Path(raw).is_relative_to(ROOT) and any(
                re.fullmatch(r"0*[12]",s) for s in ROOT.parts):
            counts["path_rejected@"+str(f.f_lineno)] += 1
        else:
            counts["other_path_rejected"] += 1
    if f.f_code is thread_code and e=="exception" and a[0] is RuntimeError:
        counts["thread_runtime_error"] += 1
    if f.f_code is checker_code and e=="return":
        counts["checker_"+str(getattr(a,"status",None))+"_"+str(runner.checker_issue())] += 1
    return local
def trace(f,e,a):
    if e=="call" and f.f_code in (path_code,thread_code,checker_code):
        f.f_trace_lines = False
        return local
    return None

totals = collections.Counter()
summary = collections.defaultdict(collections.Counter)
errors = collections.Counter()
for name, obj in tests.items():
    counts.clear()
    result = unittest.TestResult()
    group = labels[name]
    if (group in ("PREFLIGHT_ACCESS","OBSERVE_ACCESS","OBSERVE_COUNT","NO_ISOLATION","THREAD","NEW_INTEGRATION")
          or name.startswith("tests.test_live15.")):
        sys.settrace(trace)
    try:
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            obj.run(result)
    finally:
        sys.settrace(None)
    assert result.testsRun==1
    bad = result.errors + result.failures
    if result.errors:
        kind = "ERROR"
    elif result.failures:
        kind = "FAIL"
    elif result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        kind = "OTHER"
    else:
        kind = "PASS"
    details = ""
    if bad:
        parts=bad[0][1].strip().splitlines()
        last=next((x for x in reversed(parts) if re.match(r"[A-Za-z_.]+(?:Error|Exception):",x)),parts[-1])
        where=[x for x in parts if "File " in x and str(ROOT) in x]
        details = ((where[-1].strip()+" " if where else "")+last).replace(str(ROOT)+"/","")[:260]
    hints = ",".join(k+":"+str(v) for k,v in sorted(counts.items()))
    if kind!="PASS":
        errors[hints or "unattributed"]+=1
    out("CASE",group,name,kind,hints or "-",details.replace("\t"," ").replace("\r"," "))
    totals[kind]+=1
    summary[group][kind]+=1
out("TOTAL",json.dumps(totals,sort_keys=True))
out("BY_GROUP",json.dumps(summary,sort_keys=True))
out("NONPASS_OBSERVATIONS",json.dumps(errors,sort_keys=True))
out("AFTER",time.strftime("%FT%TZ", time.gmtime()),evidence(),"seconds",round(time.time()-started,3))
raise SystemExit(0 if totals["PASS"]==len(tests) else 1)
