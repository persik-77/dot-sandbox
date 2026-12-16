"""Strict offline unittest gate for rebuild15j. Python 3.11+ -I -B -S.

Default --plan: static inventory only; exit 2, never a successful test run.
--run-isolated SHA256 is for the offline operator ONLY, after authorizing the
entire reviewed inventory, including disposable installer, signing and IPC
fixtures. Run on a frozen, clean candidate; this is not a host/CI smoke gate.
"""
import argparse
from collections import Counter
import contextlib
from hashlib import sha256
import ast
import importlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unittest

# Independent baseline: paths of the 256 inputs, and bytes of the 110
# pre-existing tests/ files. This is NOT a replacement for review46 pins.
PATHS = "2e771b4dd412d48bd44568c43cf4519b5c1c81930e6b26214b70d7a95e86dd70"
PROTECTED = "501e03c8545b26a076d182a68d9b91e67b9e5b9edc3c86a5e06ac55a19b8d7ad"
DRIVER = "tests/run_j4_5_all.py"
REGRESSION = "tests/test_j4_5_all.py"
NEW = re.compile(r"tests/test_j4_[1-6]_[a-zA-Z0-9_]+\.py")
GUEST = Path("/tmp/scratch/checkout")
CYCLE = "review46_2_cycle.LauncherLifecycle."
FIVE = (
    CYCLE + "test_foreign_launcher_is_not_replaced_or_removed",
    CYCLE + "test_install_preview_repeat_remove_and_reinstall",
    CYCLE + "test_unrelated_data_is_unchanged",
    "test_040_lifecycle.Lifecycle.test_operator_channel",
    "test_040_updates.Update.test_roundtrip",
)
EXTERNAL = ("smoke.py", "examples/profile-smoke.py", "tests/integration.py",
            "tests/connect_integration.py", "tests/project_integration.py",
            "tests/review_integration.py")
EXAMPLES = ("examples/demo/test_sums.py", "examples/fullstack/test_api.py",
            "examples/python-bot/test_bot.py")
VALID = ("PASS", "FAIL", "NOT_RUN")


def digest(lines):
    return sha256("".join(lines).encode()).hexdigest()


def methods(module, data):
    """No imports or expression evaluation. Runtime collection must agree."""
    ids = []
    for node in ast.parse(data).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test") or node.name == "load_tests":
                raise ValueError(f"{module}: unsupported top-level {node.name}")
        if isinstance(node, ast.ClassDef):
            for fn in node.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test"):
                    if isinstance(fn, ast.AsyncFunctionDef):
                        raise ValueError(f"{module}: review asynchronous case")
                    ids.append(f"{module}.{node.name}.{fn.name}")
    if not ids or len(ids) != len(set(ids)):
        raise ValueError(f"{module}: empty or duplicate test IDs")
    return sorted(ids)


def inventory(root):
    # Reject unexpected files (including local state) BEFORE reading any bytes.
    names = []
    for path in root.rglob("*"):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 16 * 1024**2:
            raise ValueError("unsafe input: " + str(path.relative_to(root)))
        names.append(path.relative_to(root).as_posix())
    names.sort()
    old = [p for p in names if p != DRIVER and not NEW.fullmatch(p)]
    if digest(p + "\n" for p in old) != PATHS:
        raise ValueError("wrong baseline path set; use a clean candidate, review additions")
    hashes, modules, separate = {}, {}, {}
    for name in names:
        data = (root / name).read_bytes()
        hashes[name] = sha256(data).hexdigest()
        if name.startswith(("tests/test_", "tests/review46_")) and name.endswith(".py"):
            mod = Path(name).stem
            modules[mod] = methods(mod, data)
        elif (name in EXTERNAL and name.endswith("_integration.py")) or name in EXAMPLES:
            separate[name] = methods(Path(name).stem, data)
    if digest(f"{n[6:]}\t{hashes[n]}\n" for n in old if n.startswith("tests/")) != PROTECTED:
        raise ValueError("changed protected tests/ bytes")
    ids = sorted(case for group in modules.values() for case in group)
    if len(ids) < 1459 or not set(FIVE).issubset(ids):
        raise ValueError("baseline coverage or one of the five is missing")
    return dict(sha256=digest(f"{hashes[n]}  {n}\n" for n in names),
                files=names, ids=ids, modules=modules, separate=separate)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def collect(root, modules):
    """Use exactly the two release families. No failed import can disappear."""
    sys.path[:0] = [str(root / "tests"), str(root)]
    suite = unittest.TestSuite()
    for name, ids in modules.items():
        mod = importlib.import_module(name)
        if Path(mod.__file__).resolve() != root / "tests" / (name + ".py"):
            raise ValueError("module from wrong checkout: " + name)
        loader = unittest.TestLoader()
        group = loader.loadTestsFromModule(mod)
        if loader.errors or sorted(t.id() for t in flatten(group)) != ids:
            raise ValueError("runtime collection differs from inventory: " + name)
        suite.addTests(group)
    return suite


class Evidence(unittest.TestResult):
    """Count methods, not subtests. No hidden skips or implicit successes."""
    def __init__(self):
        super().__init__()
        self.started, self.ended, self.passed = Counter(), Counter(), Counter()

    def startTest(self, test):
        self.started[test.id()] += 1
        super().startTest(test)

    def stopTest(self, test):
        self.ended[test.id()] += 1
        super().stopTest(test)

    def addSuccess(self, test):
        self.passed[test.id()] += 1
        super().addSuccess(test)

    def records(self, ids):
        known = set(ids)
        if not known or len(known) != len(ids):
            raise ValueError("empty or duplicate expected tests")
        if (set(self.started) | set(self.ended) | set(self.passed)) - known:
            raise ValueError("unexpected test event")
        if any(v != 1 for c in (self.started, self.ended, self.passed) for v in c.values()):
            raise ValueError("duplicate event")
        rows = {key: {"status": "NOT_RUN"} for key in ids}
        for key in self.passed:
            if self.started[key] != 1 or self.ended[key] != 1:
                raise ValueError("incomplete success event")
            rows[key] = {"status": "PASS"}
        for status, events in (("NOT_RUN", self.skipped), ("FAIL", self.expectedFailures),
                               ("FAIL", [(t, "unexpected success") for t in self.unexpectedSuccesses]),
                               ("FAIL", self.failures), ("FAIL", self.errors)):
            for test, reason in events:
                key = getattr(test, "test_case", test).id()
                if key not in known:
                    raise ValueError("fixture or unknown test: " + key + ": " + reason[-500:])
                rows[key] = {"status": status, "reason": str(reason)[-1200:]}
        return rows


def command(root, inv):
    """One disposable Linux guest. No home, secrets, network or host checkout mount."""
    argv = ["/usr/bin/bwrap", "--die-with-parent", "--new-session",
            "--unshare-user", "--unshare-net", "--unshare-ipc", "--unshare-pid",
            "--unshare-uts", "--cap-drop", "ALL", "--clearenv", "--proc", "/proc",
            "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/usr/bin", "/usr/lib", "/bin", "/lib", "/lib64", "/usr/lib64"):
        if Path(path).is_dir():
            argv += ["--ro-bind", path, path]
    for folder in (GUEST.parent, GUEST, "/tmp/home", "/tmp/temp"):
        argv += ["--perms", "0700", "--dir", str(folder)]
    for name in inv["files"]:
        argv += ["--ro-bind", str(root / name), str(GUEST / name)]
    for k, v in dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", HOME="/tmp/home",
                     DOT_HOME="/tmp/home/state", XDG_CONFIG_HOME="/tmp/home/config",
                     OPENSSL_CONF="/dev/null", TMPDIR="/tmp/temp").items():
        argv += ["--setenv", k, v]
    return argv + ["--chdir", str(GUEST), "--", "/usr/bin/python3", "-I", "-B", "-S",
                   str(GUEST / DRIVER), "--guest-reviewed", inv["sha256"]]


def validate(ids, rows):
    if (not ids or len(ids) != len(set(ids)) or not isinstance(rows, dict)
            or set(rows) != set(ids)):
        raise ValueError("missing or extra case evidence")
    states = []
    for rec in rows.values():
        if not isinstance(rec, dict) or rec.get("status") not in VALID:
            raise ValueError("invalid test result")
        states.append(rec["status"])
    return {k: states.count(k) for k in VALID}


def gate_code(ids, rows):
    counts = validate(ids, rows)
    return 2 if counts["NOT_RUN"] else int(counts["FAIL"] != 0)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON evidence")
    return dict(pairs)


def run(root, inv):
    proc = subprocess.run(command(root, inv), cwd="/", env={"PATH": "/usr/bin:/bin"},
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace", timeout=1800, check=False)
    if proc.returncode not in (0, 1, 2) or not proc.stdout.strip():
        raise ValueError(f"guest exit {proc.returncode}: " + proc.stderr[-1200:])
    result = json.loads(proc.stdout, object_pairs_hook=unique)
    if not isinstance(result, dict) or result.get("sha256") != inv["sha256"]:
        raise ValueError("wrong guest inventory")
    if inventory(root)["sha256"] != inv["sha256"]:
        raise ValueError("candidate drift")
    rows = result.get("cases")
    if gate_code(inv["ids"], rows) != proc.returncode:
        raise ValueError("exit status contradicts case evidence")
    return rows


def guard(root, inv, approved):
    if approved != inv["sha256"]:
        raise ValueError("approval does not match candidate")
    if (DRIVER not in inv["files"] or REGRESSION not in inv["files"]
            or Path(__file__).resolve() != root / DRIVER):
        raise ValueError("use the final candidate driver and its regressions")
    if (sys.platform != "linux" or sys.version_info < (3, 11)
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode
            or sys.flags.optimize or os.getuid() != os.geteuid() or os.getgid() != os.getegid()
            or not os.getuid() or not os.getgid()):
        raise ValueError("requires non-root Linux, Python 3.11+ -I -B -S without optimization")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--plan", action="store_true")
    modes.add_argument("--run-isolated", metavar="REVIEWED_SHA256")
    modes.add_argument("--guest-reviewed", help=argparse.SUPPRESS)
    opt = cli.parse_args(argv)
    report = dict(scope="offline tests/test_*.py + tests/review46_*.py",
                  result="NOT_RUN", cases={}, five=list(FIVE),
                  separate_ci_not_run=list(EXTERNAL))
    code = 2
    try:
        root = opt.checkout.resolve(strict=True)
        inv = inventory(root)
        ids = inv["ids"]
        report.update(sha256=inv["sha256"], files=len(inv["files"]), selected=len(ids),
                      review46=sum(i.startswith("review46_") for i in ids),
                      modules={n: len(v) for n, v in inv["modules"].items()},
                      separate_methods_not_run=inv["separate"],
                      cases={i: {"status": "NOT_RUN"} for i in ids})
        if opt.guest_reviewed is not None:
            guard(root, inv, opt.guest_reviewed)
            if root != GUEST or Path.cwd() != GUEST or os.environ.get("HOME") != "/tmp/home":
                raise ValueError("not inside disposable checkout")
            with contextlib.redirect_stdout(sys.stderr):
                result = Evidence()
                collect(root, inv["modules"]).run(result)
                rows = result.records(ids)
                status = gate_code(ids, rows)
            print(json.dumps({"sha256": inv["sha256"], "cases": rows}))
            return status
        if opt.run_isolated is None:
            report["reason"] = "static plan only; not a test result"
        else:
            guard(root, inv, opt.run_isolated)
            rows = run(root, inv)
            code = gate_code(ids, rows)
            report["cases"] = rows
            report["result"] = "BLOCKED" if code else "PASS_OFFLINE_ONLY"
    except (OSError, ValueError, SyntaxError, RuntimeError, subprocess.SubprocessError) as exc:
        report["blocked"] = f"{type(exc).__name__}: {exc}"
        if opt.guest_reviewed is not None:
            print(report["blocked"], file=sys.stderr)
            return 2
    if report["cases"]:
        report["counts"] = validate(ids, report["cases"])
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
