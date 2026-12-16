"""Five exact offline exclusions, not unittest discovery. Default: read-only plan.

Run with Python 3.11+ -I -B -S. Only --run-isolated-fixtures SHA256 allows the
unmodified tests to exercise local IPC, an ephemeral OpenSSL identity and
temporary --apply operations. Never run on an unreviewed or changing tree.
"""
import argparse
import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

# repair15b/2/out/run_offline.py, non-inline branch only.
CYCLE = "review46_2_cycle.LauncherLifecycle."
CASES = (
    CYCLE + "test_foreign_launcher_is_not_replaced_or_removed",
    CYCLE + "test_install_preview_repeat_remove_and_reinstall",
    CYCLE + "test_unrelated_data_is_unchanged",
    "test_040_lifecycle.Lifecycle.test_operator_channel",
    "test_040_updates.Update.test_roundtrip",
)
# These identify the original test sources, NOT new installer acceptance pins.
TESTS = {
    "tests/review46_2_cycle.py": "39140d907034deb66309e77a576f524d7ff2191e87e8d006cd379416140eeec7",
    "tests/test_040_lifecycle.py": "77948410b65f7343c7a0c4321775d6b716cf279480baa173c9272139d244d6a3",
    "tests/test_040_updates.py": "b0127f596a46b1138bdc37f02ae5c146b7a8f5738dd2f7d5e2f119540ef442b3",
}
# Exact fixture inputs, including the hidden build recipe. No Git metadata,
# local state, credentials, other tests or parent checkout mount.
PY = frozenset("""
build_env.py checkpoints.py cli040.py compare.py connect_guide.py core.py dashboard.py
dot.py environments.py handoff.py init_wizard.py integrations.py intelligence.py
lifecycle.py policy.py projects.py release_pack.py results.py review.py sessions.py
setup_cli.py smoke.py storage.py updater.py verify.py wire_meter.py
""".split())
MEMBERS = sorted(PY | TESTS.keys() | set("""
.dockerignore Dockerfile LICENSE NOTICE requirements.lock requirements-test.lock
dot dot-sandbox run.sh install46.sh remote/connect.py profiles/manifest.json
profiles/package.json examples/profile-smoke.py examples/demo/sums.py
examples/demo/test_sums.py examples/demo/README.md examples/fullstack/api.py
examples/fullstack/test_api.py examples/fullstack/package.json examples/fullstack/index.html
examples/fullstack/src/main.jsx examples/react/package.json examples/react/index.html
examples/react/src/main.jsx autopilot/cli46.py autopilot/hermes_tools.py
autopilot/personal_bridge.py autopilot/release.py autopilot/runtime46/__init__.py
autopilot/runtime46/controls.py autopilot/runtime46/ledger.py autopilot/runtime46/supervisor.py
autopilot/verify46/__init__.py autopilot/verify46/_export.py autopilot/verify46/_flow.py
autopilot/verify46/_patch.py autopilot/verify46/_schema.py
""".split()) | {f"autopilot/a{i:03d}.py" for i in (*range(9, 43), *range(48, 53))})
GUEST = "/tmp/scratch/checkout"
BWRAP = "/usr/bin/bwrap"
RUNTIME = ("/usr/bin", "/usr/lib", "/bin", "/lib", "/lib64", "/usr/lib64")


def inspect(root):
    # The unmodified update test globs *.py. Do not silently drop extra code.
    if {p.name for p in root.glob("*.py")} != PY:
        raise ValueError("unexpected top-level Python inventory")
    digest = sha256()
    controls = {}
    for name in MEMBERS:
        p = root / name
        info = p.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or p.resolve(strict=True) != p or info.st_size > 16 * 1024 * 1024):
            raise ValueError("unsafe input: " + name)
        data = p.read_bytes()
        value = sha256(data).hexdigest()
        if name in TESTS and value != TESTS[name]:
            raise ValueError("changed original test: " + name)
        digest.update(f"{value}  {name}\n".encode())
        if name in ("tests/review46_2_cycle.py", "install46.sh", "dot-sandbox"):
            controls[name] = data
    if b" -c " in controls["dot-sandbox"]:
        raise ValueError("legacy selector would exclude additional cases")
    tree = ast.parse(controls["tests/review46_2_cycle.py"])
    pin, = (ast.literal_eval(node.value) for node in tree.body
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "PIN" for t in node.targets))
    actual = sha256(controls["install46.sh"]).hexdigest()
    return dict(inputs=len(MEMBERS), inventory_sha256=digest.hexdigest(),
                installer_sha256=actual, cycle_pin=pin, cycle_pin_matches=(actual == pin))


def command(root, case):
    if case not in CASES:
        raise ValueError("unknown case")
    argv = [BWRAP, "--die-with-parent", "--new-session", "--unshare-user",
            "--unshare-net", "--unshare-ipc", "--unshare-pid", "--unshare-uts",
            "--cap-drop", "ALL", "--clearenv", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp"]
    for path in RUNTIME:
        if Path(path).is_dir():
            argv += ["--ro-bind", path, path]
    for folder in ("/tmp/scratch", GUEST, "/tmp/home", "/tmp/temp"):
        argv += ["--perms", "0700", "--dir", folder]
    for name in MEMBERS:
        argv += ["--ro-bind", str(root / name), GUEST + "/" + name]
    for k, v in dict(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", HOME="/tmp/home",
                     DOT_HOME="/tmp/home/state", XDG_CONFIG_HOME="/tmp/home/config",
                     OPENSSL_CONF="/dev/null", TMPDIR="/tmp/temp").items():
        argv += ["--setenv", k, v]
    # The three original modules add ROOT themselves. Only the guest tests
    # directory is needed on sys.path for precise unittest dotted-name lookup.
    return argv + ["--chdir", GUEST + "/tests", "--", "/usr/bin/python3",
                   "-E", "-s", "-B", "-S", "-m", "unittest", "-v", case]


def unavailable():
    if (sys.platform != "linux" or not sys.flags.isolated or not sys.flags.no_site
            or not sys.dont_write_bytecode or sys.version_info < (3, 11)):
        return "requires Linux and Python 3.11+ with -I -B -S"
    if (os.getuid() != os.geteuid() or os.getgid() != os.getegid()
            or not os.getuid() or not os.getgid()):
        return "requires an ordinary, non-root user"
    if Path(sys.executable).resolve() != Path("/usr/bin/python3").resolve():
        return "use /usr/bin/python3 for a matching guest interpreter"
    for path in (BWRAP, "/usr/bin/python3", "/bin/sh"):
        if not os.access(path, os.X_OK):
            return "missing required system executable: " + path
    return None


def classify(case, code, output):
    # No skips, empty runs, duplicate cases or failed imports count as PASS.
    lines = [line for line in output.splitlines() if line.strip()]
    one = len(re.findall(r"(?m)^Ran 1 test in [0-9.]+s$", output)) == 1
    method = case.rsplit(".", 1)[-1]
    expected = lines and lines[0].startswith(method + " (" + case + ") ... ")
    if not one or not expected:
        return "NOT_RUN"
    if (code == 0 and len(lines) == 4 and lines[0].endswith(" ... ok")
            and re.fullmatch("-+", lines[1]) and lines[-1] == "OK"):
        return "PASS"
    if " ... skipped " in lines[0] or any(marker in output for marker in (
            "can't start new thread", "BlockingIOError: [Errno 11]",
            "Address family not supported by protocol", "Socket type not supported")):
        return "NOT_RUN"
    return "FAIL"


def invoke(root, case):
    try:
        proc = subprocess.run(command(root, case), cwd="/", env={"PATH": "/usr/bin:/bin"},
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                              text=True, errors="replace", check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return dict(id=case, status="NOT_RUN", reason=type(exc).__name__)
    state = classify(case, proc.returncode, proc.stderr)
    record = dict(id=case, status=state, exit_code=proc.returncode)
    if state != "PASS":
        record["diagnostic"] = proc.stderr.strip()[-1800:] or "no unittest evidence"
    return record


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="inspect only (default)")
    mode.add_argument("--run-isolated-fixtures", metavar="SHA256",
                      help="allow signing, activation, IPC and installer fixtures for this reviewed inventory")
    opt = parser.parse_args(args)
    run = opt.run_isolated_fixtures is not None
    report = dict(mode="isolated" if run else "plan", selected=len(CASES), cases=[])
    try:
        root = opt.checkout.resolve(strict=True)
        report.update(inspect(root))
        if run and opt.run_isolated_fixtures != report["inventory_sha256"]:
            raise ValueError("reviewed inventory SHA256 required; inspect --plan first")
        reason = unavailable() if run else "plan only"
        for case in CASES:
            if reason:
                row = dict(id=case, status="NOT_RUN", reason=reason)
            elif case == CASES[-1] and not os.access("/usr/bin/openssl", os.X_OK):
                row = dict(id=case, status="NOT_RUN", reason="missing /usr/bin/openssl")
            else:
                if inspect(root)["inventory_sha256"] != report["inventory_sha256"]:
                    raise ValueError("source drift before fixture")
                row = invoke(root, case)
                if row.get("diagnostic", "").startswith("bwrap:"):
                    reason = "isolation unavailable; stopped at first bubblewrap error"
            report["cases"].append(row)
        if run and inspect(root)["inventory_sha256"] != report["inventory_sha256"]:
            raise ValueError("source drift during fixture run")
    except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
        report["blocked"] = str(exc)
        for case in CASES[len(report["cases"]):]:
            report["cases"].append(dict(id=case, status="NOT_RUN", reason="invalid checkout"))
    states = [row["status"] for row in report["cases"]]
    report["counts"] = {key: states.count(key) for key in ("PASS", "FAIL", "NOT_RUN")}
    print(json.dumps(report, indent=2, sort_keys=True))
    if "blocked" in report or (run and "NOT_RUN" in states):
        return 2
    return int("FAIL" in states)


if __name__ == "__main__":
    sys.exit(main())
