"""Read-only, offline selection for merge15za. Does not import or run the checkout."""
import argparse
import ast
from collections import Counter
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

KIT = Path(__file__).resolve().parent
PINS = {"selection.tsv": "57262249b92a3f1beea0ba732e8079d42d21ed71ae2dc339b94e04db90c77b50",
        "failures.tsv": "45f5b21777af9557463a37c58a1f01798794c235e2ba86ca8bc0111a490e4908",
        "not-run.tsv": "19bbf5f32c44fe7dba78ee3c89d79f44082b4f259d670cd387596840a8be9a3e"}
GROUPS = {"DEMO":1,"HISTORICAL":1,"ENV_THREAD":4,"CONTRACT_A016":1,"PREFLIGHT":54,"ENV_CHECKER":4,"OBSERVE":3,"QUEUE":19,"OTHER":57,"NR_CI":25,"NR_RECHECK":29,"NR_GIT_FIXTURE":4,"NR_INSTALL":23,"NR_IPC":4,"NR_SIGN":2,"NR_CROSS_PROCESS":1,"CTRL_A016":10,"CTRL_PREFLIGHT":12,"CTRL_QUEUE":1,"CTRL_CHECKER":6,"CTRL_INSTALL":4}
LIMIT = 16 * 1024 * 1024


def check(ok, why):
    if not ok:
        raise ValueError(why)


def regular(path):
    before = path.lstat()
    check(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= LIMIT,
          "not a regular bounded file: " + path.name)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        check(os.path.samestat(before, os.fstat(f.fileno())), "input replaced")
        data = f.read(LIMIT + 1)
    after = path.lstat()
    check(len(data) == before.st_size and os.path.samestat(before, after)
          and before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns,
          "input changed while reading")
    return data


def digest(b):
    return hashlib.sha256(b).hexdigest()


def pinned(path):
    data = regular(path)
    check(digest(data) == PINS[path.name], "unexpected digest: " + path.name)
    return data.decode("utf-8")


def selection(sources):
    rows = list(csv.DictReader(io.StringIO(pinned(KIT / "selection.tsv")), delimiter="\t"))
    check(Counter(r["group"] for r in rows) == GROUPS, "group counts differ")
    check(len(set(r["method"] for r in rows)) == 265, "missing or repeated ID")
    for start, n, prefix, status, filename in ((0, 144, "F", "FAIL", "failures.tsv"),
                                               (144, 88, "N", "NOT_RUN", "not-run.tsv"),
                                               (232, 33, "C", "CONTROL", None)):
        src = None
        if sources and filename:
            src = pinned(sources / filename).splitlines()
            check(len(src) == n + 1, "wrong historical count")
        for idx, row in enumerate(rows[start:start+n], 1):
            check(row["key"] == f"{prefix}{idx:03d}" and row["history"] == status,
                  "non-canonical ID or status")
            check(row["line"] == (str(idx + 1) if filename else "-"), "source line")
            check(re.fullmatch(r"(?:[a-zA-Z0-9_]+/)+\w+\.py::\w+\.test\w+", row["method"]),
                  "malformed method")
            if src:
                values = src[idx].split("\t")
                pair = values[:2] if prefix == "F" else values[::-1]
                check(pair == [row["prior_reason"], row["method"]], "raw TSV mismatch")
    return rows


def fail(err):
    raise err


def scan(root, rows):
    root = root.absolute()
    check(root.resolve(strict=True) == root and stat.S_ISDIR(root.lstat().st_mode),
          "use a real directory, not linked parents")
    names = {r["method"].split("::")[0] for r in rows}
    inventory, methods = {}, Counter()
    for folder, dirs, files in os.walk(root, topdown=True, onerror=fail, followlinks=False):
        for d in dirs:
            check(stat.S_ISDIR((Path(folder) / d).lstat().st_mode), "directory link")
        for f in files:
            path = Path(folder) / f
            rel = path.relative_to(root).as_posix()
            check(not any(c in rel for c in "\r\n\t\\"), "ambiguous path")
            data = regular(path)
            inventory[rel] = digest(data)
            if rel not in names:
                continue
            for cls in ast.parse(data, filename=rel).body:
                if isinstance(cls, ast.ClassDef):
                    for case in cls.body:
                        if isinstance(case, ast.FunctionDef) and case.name.startswith("test"):
                            methods[f"{rel}::{cls.name}.{case.name}"] += 1
    for row in rows:
        check(methods[row["method"]] == 1, "missing or ambiguous: " + row["key"])
    check({m for m in methods if "test_repair15z_" in m}
          == {r["method"] for r in rows if r["history"] == "CONTROL"},
          "repair control set differs")
    listing = "".join(f"{inventory[k]}  {k}\n" for k in sorted(inventory))
    return digest(listing.encode("utf-8")), len(inventory), len(names)


def plan(row):
    # This is an argv preview for human review, never a shell or subprocess call.
    item = dict(row, current="NOT_RUN", preview=None)
    if row["profile"] in {"OFFLINE", "OFFLINE_LINUX", "OFFLINE_CLI"}:
        path, target = row["method"].split("::")
        f = Path(path)
        item["preview"] = shlex.join(["python3", "-B", "-S", "-m", "unittest",
                                     "discover", "-s", str(f.parent), "-p", f.name,
                                     "-k", "*." + target, "-v"])
    return item


def unique(pairs):
    check(len(dict(pairs)) == len(pairs), "duplicate evidence key")
    return dict(pairs)


def summarize(rows, sha, raw):
    obj = json.loads(raw, object_pairs_hook=unique)
    check(type(obj) is dict and set(obj) == {"sha256", "cases"} and obj["sha256"] == sha,
          "wrong evidence or another candidate")
    cases = obj["cases"]
    known = {r["key"]: r for r in rows}
    check(type(cases) is dict and not (cases.keys() - known.keys()), "extra test key")
    counts = {g: Counter() for g in GROUPS}
    statuses = {}
    for key, row in known.items():
        status = "NOT_RUN"
        if key in cases:
            case = cases[key]
            check(type(case) is dict and set(case) == {"method","status","log_sha256"}
                  and case["method"] == row["method"] and case["status"] in
                  ("PASS", "FAIL", "ERROR", "SKIP", "NOT_RUN"), "mismatched result: " + key)
            log = case["log_sha256"]
            check((case["status"] == "NOT_RUN" and log is None)
                  or (type(log) is str and re.fullmatch("[0-9a-f]{64}", log)),
                  "missing log fingerprint: " + key)
            status = case["status"]
        statuses[key] = status
        counts[row["group"]][status] += 1
    totals = Counter(statuses.values())
    return {"by_group": counts, "totals": totals, "not_run_or_skipped":
            [k for k, s in statuses.items() if s in ("SKIP","NOT_RUN")],
            "red": [k for k,s in statuses.items() if s in ("FAIL","ERROR")],
            "log_origin_verified": False}, (2 if totals["NOT_RUN"] or totals["SKIP"]
                                            else 1 if totals["FAIL"] or totals["ERROR"] else 0)


def selfcheck(rows, sha):
    methods = {r["key"]:r["method"] for r in rows}
    empty, code = summarize(rows, sha, json.dumps({"sha256":sha, "cases":{}}))
    check(code == 2 and empty["totals"] == {"NOT_RUN":265}, "empty evidence")
    invalid = [json.dumps({"sha256":"wrong", "cases":{}}),
               json.dumps({"sha256":sha, "cases":{"X":{}}}),
               '{"sha256":"' + sha + '","cases":{},"cases":{}}',
               json.dumps({"sha256":sha,"cases":{"F001":{"method":methods["F002"],
                                                         "status":"PASS","log_sha256":"a"*64}}}),
               json.dumps({"sha256":sha,"cases":{"F001":{"method":methods["F001"],
                                                         "status":"PASS","log_sha256":None}}})]
    for payload in invalid:
        try:
            summarize(rows, sha, payload)
        except ValueError:
            continue
        raise ValueError("invalid evidence accepted")
    check(sum(plan(r)["preview"] is None for r in rows) == 63, "held set")
    return "PASS: empty evidence retained; 5 bad inputs rejected; 63 gated selectors withheld"


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--checkout", type=Path, required=True)
    p.add_argument("--sources", type=Path)
    p.add_argument("--sha256")
    query = p.add_mutually_exclusive_group()
    query.add_argument("--group", choices=sorted(GROUPS))
    query.add_argument("--case")
    query.add_argument("--evidence", type=Path)
    opt = p.parse_args()
    rows = selection(opt.sources)
    sha, qty, mods = scan(opt.checkout, rows)
    if opt.sha256 or opt.group or opt.case or opt.evidence:
        check(sha == opt.sha256, "need matching independently reviewed --sha256")
    report = {"sha256":sha, "files":qty, "selected_modules":mods, "prior_fail":144,
              "prior_not_run":88, "additional_controls":33, "groups":GROUPS,
              "sources_checked":bool(opt.sources), "expected_digest_checked":bool(opt.sha256),
              "selfcheck":selfcheck(rows, sha), "tests_executed":0, "release_authorized":False}
    code = 0
    if opt.case or opt.group:
        chosen = [plan(r) for r in rows if r["key"] == opt.case or r["group"] == opt.group]
        check(chosen, "empty selection")
        report["plan"] = chosen
    if opt.evidence:
        report["external_evidence"], code = summarize(rows, sha, regular(opt.evidence).decode())
    check(scan(opt.checkout, rows) == (sha,qty,mods), "tree changed during verification")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, SyntaxError, OSError, RuntimeError) as err:
        print(json.dumps({"error":str(err),"release_authorized":False}), file=sys.stderr)
        sys.exit(2)
