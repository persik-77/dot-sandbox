"""Verify historical Dot 4 rows and static method identities. No imports from checkout."""
import argparse
import ast
import csv
from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parents[3]
OLD = "35e26dcdbf70b3455b597574e2e32f7c32fd73c81e6ab471aff2089df6d25cd9"
PINS = {
    "REPORT.md": "d3891869d77e1abd13f8522e759135541ccb206aca6e3cf30730eafd0d2af72a",
    "TASK.md": "0ada56f2845a6760bb87ec1f1e21df78c2741f2964d64d3909fac4f5dc98d071",
    "failures.tsv": "45f5b21777af9557463a37c58a1f01798794c235e2ba86ca8bc0111a490e4908",
    "not-run.tsv": "19bbf5f32c44fe7dba78ee3c89d79f44082b4f259d670cd387596840a8be9a3e",
    "modules.tsv": "0f32cdc2d10b0f10ddf92f22df5806c1d50484ed5bca55407df90397de556ed4",
    "1/out/files/classification.csv": "b273d317722f525f672642da9569a25e7a71bfa9f3df3e559f6839a0d9eba79b",
    "1/out/files/not_run.csv": "c556d38acf16758032add21b723328202c162cf039e2beb18ebdc76d84d36b19"
}


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_size < 8000000, path)
    result = path.read_bytes()
    after = path.lstat()
    fields = ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    require(all(getattr(before, n) == getattr(after, n) for n in fields), path)
    return result


def inputs():
    data = {}
    for name, fingerprint in PINS.items():
        raw = read(ROOT / name)
        require(sha(raw) == fingerprint, "input changed: " + name)
        data[name] = raw.decode("utf-8")
    return data


def inventory():
    base = ROOT / "base"
    require(stat.S_ISDIR(base.lstat().st_mode), "non-directory base")
    stack, hashes, methods = [base], {}, []
    while stack:
        for path in stack.pop().iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                stack.append(path)
                continue
            name = path.relative_to(base).as_posix()
            raw = read(path)
            hashes[name] = sha(raw)
            if not (name.startswith(("tests/", "watcher/", "examples/"))
                    and name.endswith(".py")
                    and (path.name.startswith("test_")
                         or name.startswith("tests/") and
                         (path.name.startswith("review46_") or name.endswith("_integration.py")))):
                continue
            for cls in ast.parse(raw, filename=name).body:
                if isinstance(cls, ast.ClassDef):
                    for body in cls.body:
                        if isinstance(body, (ast.FunctionDef, ast.AsyncFunctionDef)) and body.name.startswith("test"):
                            methods.append(f"{name}::{cls.name}.{body.name}")
    require(len(methods) == len(set(methods)), "non-unique static method ID")
    manifest = "".join(f"{hashes[p]}  {p}\n" for p in sorted(hashes))
    return sha(manifest.encode()), len(hashes), set(methods)


def module(k):
    return k.split("::")[0]


def check(data):
    raw = {}
    for filename, state in [("failures.tsv","FAIL"),("not-run.tsv","NOT_RUN")]:
        for row, line in enumerate(data[filename].splitlines()[1:], 2):
            if state == "FAIL":
                label, key, tail = line.split("\t")
                events = int(json.loads(tail).split(" fail/error events, last:", 1)[0])
            else:
                key, label = line.split("\t")
                events = 0
            require(key not in raw, "duplicate or overlapping method ID: " + key)
            raw[key] = (state, filename, str(row), label, str(events))
    rows, skipped = (list(csv.DictReader(io.StringIO(data["1/out/files/" + p])))
                     for p in ("classification.csv", "not_run.csv"))
    require(len(rows) == len(raw) == 232 and len(skipped) == 88, "row counts")
    require(skipped == [r for r in rows if r["dot4_status"] == "NOT_RUN"], "subset mismatch")
    require({r["method"] for r in rows} == set(raw), "CSV ID mismatch")
    for r in rows:
        wanted = raw[r["method"]]
        require(wanted == tuple(r[x] for x in ("dot4_status","source","row","source_category","events")), r["method"])
        require(all(r.values()) and r["certainty"] in {"CONFIRMED","DIRECT","UNRESOLVED","EXCLUDED"}, r["method"])
    bad = {k for k, v in raw.items() if v[0] == "FAIL"}
    nr = set(raw) - bad
    require(len(bad) == 144 and not bad & nr and sum(int(v[-1]) for v in raw.values()) == 180, "partition")
    fm, nm = Counter(map(module, bad)), Counter(map(module, nr))
    tally, modules = [0]*4, {}
    for line in data["modules.tsv"].splitlines()[1:]:
        mod, *counts = line.split("\t")
        pp, ff, nn, total = map(int, counts)
        require(mod not in modules and pp+ff+nn == total and ff == fm[mod] and nn == nm[mod], mod)
        modules[mod] = total
        tally = [x+int(y) for x,y in zip(tally, counts)]
    require(len(modules) == 150 and tally == [1646, 144, 88, 1878] and
            (set(fm)|set(nm)) <= set(modules), "aggregate mismatch")
    print("DOT4 historical only:", tally, "modules", len(modules))
    print("FAIL events 180; unique method ID intersection", len(bad & nr))
    print("module counts FAIL/NOT_RUN", len(fm), len(nm), "shared", sorted(set(fm)&set(nm)))
    print("certainty", dict(Counter(r["certainty"] for r in rows)))
    print("OTHER by symptom", dict(Counter(r["cause"] for r in rows if r["source_category"]=="OTHER_ASSERT_OR_ERROR")))
    return set(raw), modules, skipped


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan-not-run", action="store_true", help="print method IDs only; do not execute tests")
    args = parser.parse_args()
    data = inputs()
    historic, old_counts, skipped = check(data)
    snapshot = inventory()
    digest, n, names = snapshot
    print("Merged static inventory, NOT a test run:", digest, "files", n, "methods", len(names))
    print("same digest as previous Dot4?", digest == OLD)
    counts = Counter(map(module, names))
    print("Module count changes", [(m,old_counts.get(m, 0),counts[m]) for m in sorted(set(old_counts)|set(counts))
                                  if old_counts.get(m,0)!=counts[m]])
    print("Unresolved IDs in merged source", sorted(historic - names))
    require(historic <= names, "review unmatched ID")
    require(inventory() == snapshot and data == inputs(), "input drift")
    print("OK: 232/232 mapped; no product execution; pins, CSV and module arithmetic consistent.")
    if args.plan_not_run:
        for r in skipped:
            print("NOT_RUN", r["cause"], r["method"], sep="\t")


if __name__ == "__main__":
    main()
