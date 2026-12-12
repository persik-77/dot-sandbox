"""Export observable state only. Notes and test output are untrusted."""
import argparse
import json
import tempfile
from pathlib import Path

import dot
import lifecycle
import policy
import results
from core import atomic_json
from verify import resolve, summary, is_test


def unresolved(rows):
    return [k for k,v in rows.items() if v['after']['exit']!=0 or v.get('error')
            or is_test(k) and (not v['after']['conclusive'] or v['regression']['missing']
                               or v['regression'].get('count_loss') or v.get('before',{}).get('collection_error')
                               or ('before' in v and not v['before']['conclusive'] and not v['before']['failures']))
            or v.get('wall_ratio',0)>1.2]


def main(argv):
    p = argparse.ArgumentParser(prog="dot handoff")
    p.add_argument("task")
    a = p.parse_args(argv)
    task = resolve(a.task)
    work, state = dot.task_data(task)
    if not state.get("snapshot") or state.get("mode") == "review":
        raise ValueError("A prepared writable snapshot is required")
    image = dot.image_id(state["image"])
    diff = dot.docker(work,dot.DIFF.replace("BASELINE",state["baseline"]),image=image)
    if diff.returncode:
        raise ValueError("Diff unavailable")
    policy.patch_scan(diff.stdout)
    policy.scan(state["request"].encode())
    if state.get("scopes") is not None:
        policy.scope_patch(diff.stdout,state["baseline_files"],**state["scopes"],cwd=task)
    checkpoint = lifecycle.save(task,"handoff")
    from verify import evidence
    checks = evidence(task,state["baseline"],image,diff.stdout,state)
    again = dot.docker(work,dot.DIFF.replace('BASELINE',state['baseline']),image=image)
    if again.returncode or again.stdout != diff.stdout:
        raise ValueError("Workspace changed. Stop editing before handoff")
    dot.verify_inputs(task/"baseline",state["baseline_files"])
    if state["protected_checks"]:
        dot.verify_inputs(task/"checks",state["protected_checks"])
    inventory = dot.docker(task/"baseline",
        "python -I -m pip list --disable-pip-version-check --format=json", image=image)
    packages = []
    if inventory.returncode == 0:
        policy.scan(inventory.stdout)
        packages = json.loads(inventory.stdout)
    tests = None
    for out in sorted(task.glob("result-*"), key=lambda f:f.lstat().st_mtime_ns,reverse=True):
        record, patch, log = results.receipt(task,out)
        if patch == diff.stdout and not results.inventory_changed(record,image):
            tests = dict(summary(log),exit=record["test_exit"])
            tests['conclusive'] &= tests['exit']==0 and record.get('evidence')=='suite'
            break
    problems=unresolved(checks or {})
    data = dict(request=state["request"], commit=state["source_commit"], image=image,
                packages=packages, verification=checks, scopes=state.get("scopes"),
                unresolved=problems,
                checkpoint=checkpoint, stages=list(lifecycle.history(task)), tests=tests,
                files=[l.decode() for l in diff.stdout.splitlines() if l.startswith(b"diff --git ")],
                next_step="Review verified patch" if tests and tests['conclusive'] and checks and not problems else "Run protected verification and export; investigate failures",
                patch_sha256=dot.sha(diff.stdout))
    policy.scan(json.dumps(data).encode())
    path = Path(tempfile.mkdtemp(prefix="handoff-",dir=task))
    dot.private_write(path/"changes.patch",diff.stdout)
    atomic_json(path/"handoff.json",data)
    print(path)
