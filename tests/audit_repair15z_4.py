"""Independent, read-only accounting of the repair15z diagnostics and frozen tree.
Run locally on a reviewed checkout. This helper never imports any product code.
The optional runtime probe is a separate, controlled and explicit operation.
"""
import ast
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import stat
import sys


def digest(b):
    return sha256(b).hexdigest()


def manifest(root):
    result = {}
    for p in root.rglob("*"):
        mode = p.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode) or p.stat().st_nlink != 1:
            raise ValueError(f"unverified input: {p.name}")
        result[p.relative_to(root).as_posix()] = digest(p.read_bytes())
    raw = "".join(f"{h}  {p}\n" for p, h in sorted(result.items()))
    return digest(raw.encode()), result


def inventory(base, files):
    cases = {}
    for p in sorted(files):
        if not p.endswith(".py") or not p.startswith(("tests/", "examples/", "watcher/")):
            continue
        name = Path(p).name
        if not (name.startswith(("test_", "review46_")) or name.endswith("_integration.py")):
            continue
        module = ast.parse((base/p).read_bytes(), filename=p)
        group = []
        for obj in module.body:
            if not isinstance(obj, ast.ClassDef):
                continue
            for fn in obj.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test"):
                    group.append(p + "::" + obj.name + "." + fn.name)
        if not group or len(set(group)) != len(group):
            raise ValueError(p)
        cases[p] = sorted(group)
    return cases


def archive(root, cases):
    def rows(name):
        with (root/name).open(encoding="utf-8") as inp:
            return list(csv.DictReader(inp, delimiter="\t", quoting=csv.QUOTE_NONE))

    old = rows("modules.tsv")
    failed = rows("failures.tsv")
    pending = rows("not-run.tsv")
    f = {r["method"]:r["category"] for r in failed}
    n = {r["method"]:r["reason"] for r in pending}
    assert (len(old), len({r["module"] for r in old})) == (150, 150)
    assert len(f) == len(failed) == 144 and len(n) == len(pending) == 88
    assert not (set(f) & set(n))
    ids = {x for group in cases.values() for x in group}
    assert (set(f) | set(n)) <= ids
    for row in old:
        p = row["module"]
        assert len(cases[p]) == int(row["methods"])
        assert sum(id_ in f for id_ in cases[p]) == int(row["FAIL"])
        assert sum(id_ in n for id_ in cases[p]) == int(row["NOT_RUN"])
        assert sum(int(row[c]) for c in ("PASS", "FAIL", "NOT_RUN")) == len(cases[p])
    assert sum(int(row["methods"]) for row in old) == 1878
    added = sorted(set(cases) - {row["module"] for row in old})
    return f, n, added


def pins(base, files):
    tree = ast.parse((base/"tests/review46_6_snapshot.py").read_bytes())
    pins = ast.literal_eval(next(x.value for x in tree.body if isinstance(x, ast.Assign)
                                 and getattr(x.targets[0], "id", None) == "PINS"))
    return {p: [h, files.get(p)] for p,h in pins.items() if h != files.get(p)}


def audit(root):
    base = root/"base"
    commit, files = manifest(base)
    cases = inventory(base, files)
    failed, pending, added = archive(root, cases)
    return dict(sha256=commit, files=len(files), modules=len(cases), methods=sum(map(len,cases.values())),
                added={m:len(cases[m]) for m in added}, pin_diffs=pins(base, files),
                previous_failures=dict(Counter(failed.values())),
                previous_pending=dict(Counter(pending.values())), release_authorized=False)


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve()), sort_keys=True))
