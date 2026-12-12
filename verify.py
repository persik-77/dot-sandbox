"""Run frozen checks only through the isolated Docker runner."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile
import time

import dot
import policy
import projects
from core import atomic_json, private, state_root, locked


def delta(old, current):
    return {"fixed": sorted(set(old)-set(current)), "new": sorted(set(current)-set(old))}


from compare import summary, transitions


def run(check, runner):
    started = time.monotonic()
    try:
        result = runner(check)
        log = result.stdout + b"\n" + result.stderr
        policy.scan(log)
        missing = re.findall(rb"(?m)^MISSING ([a-zA-Z0-9_]{1,80})$",log)
        unavailable = bool(missing) or result.returncode in (125,126,127) or any(
            marker in log for marker in (b"No module named",b"command not found",b": not found",b"Permission denied"))
        row = summary(log)
        from compare import evidence_kind
        row["conclusive"] &= evidence_kind(check,log,result.returncode)=='suite'
        return dict(row, exit=result.returncode, missing=[n.decode() for n in missing],
                    unavailable=unavailable, command_sha256=dot.sha(check.encode()),
                    seconds=round(time.monotonic()-started, 4))
    except sp.TimeoutExpired:
        return dict(exit=None, failures=[], timeout=True,conclusive=False,unavailable=True)


PY_DEPS = """python -I -B - <<'PY'
import ast, importlib.util, pathlib, sys
missing = set()
for path in pathlib.Path('.').rglob('*.py'):
    for node in ast.walk(ast.parse(path.read_bytes())):
        names = [e.name for e in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
        for module in names:
            top = module.split('.')[0]
            if any((root / (top+'.py')).exists() or (root/top).is_dir()
                   for root in (path.parent, pathlib.Path('.'), pathlib.Path('src'))):
                continue
            if importlib.util.find_spec(top) is None:
                missing.add(top)
for name in sorted(missing):
    print("MISSING",name)
sys.exit(bool(missing))
PY
python -I -m pip check"""


def protected_commands(tests):
    # Keep /checks immutable. Merge into a per-container scratch tree for
    # runners which require package-local imports and test discovery.
    commands = {}
    prepare = ('suite=$(mktemp -d) && cp -R /workspace/. "$suite/" && '
               'cp -R /checks/. "$suite/" && cd "$suite" && ')
    if any(f.endswith(".py") for f in tests):
        commands["unit_python"] = "PYTHONPATH=/workspace:/workspace/src python -B -m pytest -p no:cacheprovider -v /checks"
    if any(f.endswith(".go") for f in tests):
        commands["unit_go"] = prepare+"go test -v ./..."
    if any(f.endswith(".rs") for f in tests):
        commands["unit_rust"] = prepare+"cargo test --offline"
    if any(f.endswith((".ts",".tsx",".jsx")) for f in tests):
        commands["unit_js"] = prepare+WEB_LINK+"vitest run --no-cache --maxWorkers=1 --minWorkers=1 --reporter=verbose"
    elif any(f.endswith(".js") for f in tests):
        commands["unit_js"] = prepare+"node --test"
    return commands


WEB_LINK = ('if test -d /opt/dot-web/node_modules; then ln -s /opt/dot-web/node_modules node_modules; fi && ')


def plan(files, tests, check):
    steps = {"unit": check}
    if any(f.endswith(".py") for f in files):
        steps.update(syntax="PYTHONPYCACHEPREFIX=/tmp/pyc python -m compileall -q .",
                     types="mypy --cache-dir=/tmp/mypy .", lint="ruff check --no-cache .",
                     dependencies=PY_DEPS)
        if any("integration" in f for f in tests):
            steps["integration"] = "PYTHONPATH=/workspace:/workspace/src python -m pytest -v -p no:cacheprovider -k integration /checks"
        if any("benchmark" in f for f in tests):
            steps["performance"] = "PYTHONPATH=/workspace:/workspace/src python -m pytest -v -p no:cacheprovider -k benchmark /checks"
    if any(f.endswith((".ts",".tsx",".js",".jsx")) for f in [*files,*tests]):
        scratch = 'mkdir /tmp/web && cp -R /workspace/. /tmp/web/ && cd /tmp/web && '+WEB_LINK
        if any(f.endswith(('.ts','.tsx')) for f in files):
            steps['js_types'] = scratch + ('tsc --noEmit' if 'tsconfig.json' in files else
                'find . -type f \\( -name "*.ts" -o -name "*.tsx" \\) -exec tsc --noEmit --jsx react-jsx {} +')
        if any(f.startswith('eslint.config.') for f in files):
            steps['js_lint'] = scratch+'eslint .'
        if 'package.json' in files:
            steps['js_dependencies'] = scratch+'npm ls --offline --depth=0'
            if 'index.html' in files and any(f.endswith(('.jsx','.tsx')) for f in files):
                steps['web_build'] = scratch+'vite build'
    for key, command in protected_commands(tests).items():
        if command != check:
            steps[key] = command
    return steps


def doctor(key):
    from init_wizard import drift
    p = projects.profile(key)
    if p.get("wizard"):
        drift(p)
    repo = Path(p["repo"])
    commit, inputs = dot.source_files(repo,p["revision"],p["include"])
    print("Git and source preflight passed", commit)
    print("Docker", bool(shutil.which("docker")), "Tunnel client", bool(shutil.which("tunnel-client")))
    if p["mode"] == "review":
        import review
        review.arm(review.selected_snapshot(review.load_profile(p["review_profile"])))
        print("Review snapshot validated. Execution disabled.")
        return
    tests = dot.source_files(repo,commit,p["protected"])[1]
    try:
        image = dot.image_id(p["image"])
    except (OSError, dot.SetupError):
        raise ValueError("Image unavailable. Check Docker and run dot env rebuild " + key) from None
    with tempfile.TemporaryDirectory() as tmp:
        source, checks = Path(tmp)/"source", Path(tmp)/"checks"
        dot.write_blobs(source,inputs)
        dot.write_blobs(checks,tests)
        from environments import SMOKE
        probe = SMOKE.get(p["profile"],"git --version")
        steps = plan(p["include"],p["protected"],p["check"])
        # A generated protected command can be folded into the saved unit step.
        planned = steps.keys() | protected_commands(p['protected']).keys()
        required = {'types':'mypy', 'lint':'ruff', 'unit_go':'go', 'unit_rust':'cargo',
                    'js_types':'tsc', 'js_lint':'eslint', 'js_dependencies':'npm', 'web_build':'vite'}
        tools = [tool for step,tool in required.items() if step in planned]
        if planned & {'unit_js','js_types','js_lint','js_dependencies','web_build'}:
            tools.append('node')
        if 'unit_js' in planned and any(f.endswith(('.ts','.tsx','.jsx')) for f in p['protected']):
            tools.append('vitest')
        probe = " && ".join(["command -v coding-tools-mcp",*["command -v "+n for n in tools],probe])
        if planned & {'unit_python','integration','performance'}:
            probe += " && python -I -m pytest --version"
        rows = {"environment":run(probe,lambda cmd:dot.docker(source,cmd,image=image))}
        if rows['environment']['exit']!=0:
            rows['environment']['unavailable']=True
        else:
            for k,v in steps.items():
                rows[k]=run(v,lambda cmd:dot.docker(source,cmd,image=image,checks=checks,timeout=90))
                if rows[k]['unavailable']:
                    break
        record = dict(commit=commit, image=image, protected=dot.blob_hashes(tests), rows=rows)
        cache=private(state_root()/'diagnostics')
        with locked(cache/(key+'.lock')):
            atomic_json(cache/(key+'.json'),record)
        print(json.dumps(rows,indent=2))
        if rows["environment"]["exit"]!=0 or any(r["unavailable"] for r in rows.values()):
            raise ValueError("Environment unavailable. Check tools "+", ".join(tools)+" or run dot env rebuild "+key)
        if any(is_test(k) and (r.get('collection_error') or not r["conclusive"] and not r["failures"]) for k,r in rows.items()):
            raise ValueError("Inconclusive baseline. Check discovery, skipped tests and collection errors.")
        return int(any(r["exit"] != 0 or is_test(k) and not r["conclusive"] for k,r in rows.items()))


def resolve(value):
    path = Path(value)
    if path.is_dir() and (path/"task.json").is_file():
        return path.absolute()
    from core import name
    paths = [p for p in (state_root()/"tasks").glob(name(value)+"-*")
             if re.fullmatch(re.escape(value)+r"-[0-9a-f]{12}",p.name) and not p.is_symlink()]
    if not paths:
        raise ValueError("No prepared task. Run dot start NAME --local first.")
    return max(paths, key=lambda p:p.stat().st_mtime_ns)


def is_test(key):
    return key.startswith("unit") or key in ("integration","performance")


def binding(d):
    payload = [d["check"],d["protected_checks"],d.get("scopes"),d["baseline_files"],
               plan(d["files"],d["protected_checks"],d["check"])]
    return dot.sha(json.dumps(payload,sort_keys=True).encode())


def evidence(task, baseline, image, patch, manifest=None):
    """Only reuse private evidence bound to exactly this artifact."""
    from core import bounded_read
    try:
        record = json.loads(bounded_read(task/"verification.json", 1048576, owner=0, private_file=True))
    except FileNotFoundError:
        return None
    expected = dict(baseline=baseline, image=image, verifier=dot.verifier_digest(), patch=dot.sha(patch))
    if manifest is not None:
        expected["inputs"] = binding(manifest)
    elif (task/"task.json").exists():
        expected["inputs"] = binding(dot.task_data(task)[1])
    if all(record.get(k)==v for k,v in expected.items()):
        return record["rows"]
    return None


def main(argv):
    parser = argparse.ArgumentParser(prog="dot verify")
    parser.add_argument("task")
    a = parser.parse_args(argv)
    task = resolve(a.task)
    work,d = dot.task_data(task)
    if not d.get("snapshot") or not d.get("protected_checks") or d["mode"] == "review":
        raise ValueError("Verification needs a writable task with protected checks")
    checks = task/"checks"
    dot.verify_inputs(task/"baseline",d["baseline_files"])
    dot.verify_inputs(checks,d["protected_checks"])
    image = dot.image_id(d.get("image"))
    patch = dot.docker(work,dot.DIFF.replace("BASELINE",d["baseline"]),image=image)
    if patch.returncode:
        raise ValueError("Cannot collect candidate")
    policy.patch_scan(patch.stdout)
    if d.get("scopes") is not None:
        policy.scope_patch(patch.stdout,d["baseline_files"],**d["scopes"],cwd=task)
    rows = {}
    failed = False
    for k,cmd in plan(d["files"],d["protected_checks"],d["check"]).items():
        before,after = [run(cmd, lambda check:dot.check_patch(task,work,data,dict(d,check=check),image,checks))
                        for data in (b"",patch.stdout)]
        change = transitions(before,after)
        rows[k] = dict(before=before,after=after,regression=change)
        if is_test(k):
            failed |= (not after["conclusive"] or bool(change["missing"]) or change['count_loss'] or
                       not before["conclusive"] and not before["failures"] or
                       bool(before.get("collection_error")))
        if before["unavailable"] or after["unavailable"]:
            rows[k]["error"] = "Tool unavailable or timed out: "+k
            failed = True
        failed |= after["exit"] != 0 or bool(change["new"]) or before["exit"] is None
        if k == "performance" and before.get("seconds") and after.get("seconds"):
            rows[k]["wall_ratio"] = after["seconds"]/before["seconds"]
            failed |= rows[k]["wall_ratio"] > 1.2
    record = dict(rows=rows, inputs=binding(d), accepted=not failed,
                  security="passed", scope="passed" if d.get("scopes") is not None else "unscoped",
                  image=image, verifier=dot.verifier_digest(), patch=dot.sha(patch.stdout), baseline=d["baseline"])
    atomic_json(task/"verification.json",record)
    print(json.dumps(record,indent=2))
    return int(failed)
