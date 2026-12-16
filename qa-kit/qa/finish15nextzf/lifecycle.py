#!/usr/bin/env python3
"""Independent offline lifecycle gates for finish15nextzf. Standard library only.

Run outside the checkout with Python 3.11+ -I -B -S.
Only 'preflight' runs in Dot. Real gates require explicit operator opt-in,
private scratch space and already authenticated input snapshots. No downloads.
"""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

PIN = "dd513730de047e4e022e5bc4bf83afa7ff5215adf12521764c3b7e0d84127493"
SHA = re.compile("[0-9a-f]{64}")
LIMIT = 64 * 1024 * 1024


class Stop(Exception):
    pass


def require(condition, label):
    if not condition:
        raise Stop(label)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def record(step, **fields):
    print(json.dumps(dict(step=step, **fields), sort_keys=True), flush=True)


def direct(name):
    path = Path(name).absolute()
    require(path == path.resolve(strict=True), "indirect input")
    return path


def read(path, size=LIMIT):
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
            and meta.st_size <= size, "unexpected file metadata")
    return path.read_bytes()


def inventory(source, allowed=None):
    found = {}
    for child in source.rglob("*"):
        require(not child.is_symlink(), "linked entry")
        if not child.is_dir():
            name = child.relative_to(source).as_posix()
            require(allowed is None or name in allowed, "unexpected file in snapshot")
            found[name] = sha(read(child))
    return found


def snapshot(source, manifest, expected):
    require(not manifest.is_relative_to(source) and source.is_dir(), "snapshot layout")
    raw = read(manifest, 4 * 1024 * 1024)
    require(SHA.fullmatch(expected) and sha(raw) == expected, "manifest pin")
    rows = {}
    for line in raw.decode("utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        p = PurePosixPath(name)
        require(sep and SHA.fullmatch(digest) and name and name == p.as_posix()
                and not p.is_absolute() and ".." not in p.parts
                and name not in rows and name.isprintable(), "manifest record")
        rows[name] = digest
    require(rows and inventory(source, rows) == rows, "snapshot file set or hash mismatch")
    return rows


def core_names(root):
    tree = ast.parse(read(root / "release_pack.py"))
    value, = [n.value for n in tree.body if isinstance(n, ast.Assign)
              and getattr(n.targets[0], "id", None) == "FILES"]
    names = value.args[0].func.value.value.split()
    require(len(names) == len(set(names)) == 50 and "install.sh" in names,
            "Core release recipe changed")
    return set(names)


def core_digest(rows, members):
    bound = {n: rows[n] for n in members - {"install.sh"}}
    require(len(bound) == 49, "Core selector schema")
    return sha(json.dumps(bound, sort_keys=True).encode())


def check_selector(value, current, previous, current_hash, previous_hash):
    want = dict(current=str(current), previous=str(previous),
                hashes=dict(current=current_hash, previous=previous_hash))
    require(value == want, "selector path or digest mismatch")


def private_launcher(path, root):
    meta = path.lstat()
    require(meta.st_uid == os.getuid() and stat.S_IMODE(meta.st_mode) == 0o700,
            "launcher ownership or permissions")
    expect = ('#!/bin/sh\n# Dot Sandbox checkout launcher 46\nexec /bin/sh '
              + shlex.quote(str(root / "dot-sandbox")) + ' "$@"\n')
    require(read(path) == os.fsencode(expect), "launcher not bound to checkout")


def parse_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON field")
        return obj
    return json.loads(raw, object_pairs_hook=unique)


def preflight(root, rows):
    # No subprocess, installer entry point, network, keys or disk staging.
    def guard(event, args):
        if event == "open":
            flags = args[2]
            if isinstance(flags, int) and flags & (
                    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise Stop("unexpected write attempt")
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn")) or event in {
                "os.system", "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.symlink",
                "os.link", "os.chmod", "os.truncate", "os.fork", "os.chdir"}:
            raise Stop("unexpected external operation")

    sys.addaudithook(guard)
    members = core_names(root)
    digest = core_digest(rows, members)
    sys.path[:0] = [str(root), str(root / "tests")]
    import test_finish15y_9_1 as distribution
    import test_g4_2_install as launcher
    import test_g4_3_upgrade as upgrade
    import updater
    for module in (distribution, launcher, upgrade, updater):
        require(Path(module.__file__).resolve().is_relative_to(root), "test provenance")
    require(updater.core_files() == members - {"install.sh"}
            and updater.validate_tree(root) == digest, "Core binding")
    req = set(distribution.required())
    require(len(req) == 31 and len(req - members) == 26 and req <= rows.keys(),
            "complete launcher requirements")
    names = [
        "test_core_archive_matches_each_checked_out_blob_both_orders",
        "test_core_must_not_stand_in_for_full_checkout",
        "test_checkout_launch_path_and_required_inventory",
        "test_launcher_payload_bound_to_checkout_no_install",
    ]
    suite = unittest.TestSuite(distribution.Distribution(n) for n in names)
    suite.addTest(launcher.PrivateLauncher("test_clean_cycle_is_exclusive_and_removes_only_launcher"))
    suite.addTest(launcher.PrivateLauncher("test_foreign_launcher_with_identical_size_is_preserved"))
    suite.addTest(launcher.PrivateLauncher("test_removal_is_independent_of_missing_app_dependency"))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(upgrade))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(Verifier))
    count = suite.countTestCases()
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    require(result.wasSuccessful() and not result.skipped and count == result.testsRun,
            "offline test failure, skip or missing result")
    record("offline_checks", passed=count, core_tree=digest, archive_members=len(members),
           launcher_required=len(req), absent_from_core=len(req - members),
           clean_install="NOT_RUN", signed_update="NOT_RUN", real_rollback="NOT_RUN")


class Verifier(unittest.TestCase):
    def test_equal_display_version_cannot_substitute_previous_binding(self):
        state = dict(current="/a", previous="/b", hashes={"current": "a", "previous": "b"})
        check_selector(state, "/a", "/b", "a", "b")
        for args in [("/b", "/a", "a", "b"), ("/a", "/b", "b", "a")]:
            with self.assertRaises(Stop):
                check_selector(state, *args)

    def test_unknown_or_ambiguous_evidence_is_not_a_pass(self):
        with self.assertRaises(Stop):
            parse_json('{"current":"v1","current":"v2"}')
        with self.assertRaises(Stop):
            check_selector({}, "/a", "/b", "a", "b")

    def test_core_binding_is_order_independent_but_content_sensitive(self):
        entries = {str(n): sha(str(n).encode()) for n in range(49)}
        names = set(entries) | {"install.sh"}
        original = core_digest(entries, names)
        self.assertEqual(original, core_digest(dict(reversed(list(entries.items()))), names))
        entries["2"] = sha(b"different")
        self.assertNotEqual(original, core_digest(entries, names))

# Operator-only gates. Each needs a fresh scratch path and explicit opt-in.
def fixture(path):
    path.mkdir(mode=0o700)
    for name in ("home", "tmp", "bin", "state", "core"):
        (path / name).mkdir(mode=0o700)
    return dict(PATH=os.defpath, LANG="C.UTF-8", HOME=str(path / "home"),
                TMPDIR=str(path / "tmp"), DOT_HOME=str(path / "core"),
                DOT_SANDBOX_AUTOPILOT_ROOT=str(path / "state"))


def invoke(env, step, *args, data=b"", expect=0):
    p = subprocess.run(list(map(str, args)), input=data, capture_output=True,
                       timeout=60, cwd=env["HOME"], env=env)
    record(step, exit_code=p.returncode, stderr_bytes=len(p.stderr))
    require(p.returncode == expect and (expect != 0 or not p.stderr), step)
    return p.stdout


def launcher_slot(root, work, label):
    env = fixture(work)
    prefix = work / "bin"
    exe = prefix / "dot-sandbox"

    def change(action, mode):
        phase = label + "_" + action + "_" + mode[2:]
        out = invoke(env, phase, "/bin/sh", root / "install46.sh", action,
                     "--prefix", prefix, mode)
        require(out.startswith(b"Dry-run:" if mode == "--dry-run" else b"Done:"), phase)

    def cli(action, *args, data=b""):
        payload = invoke(env, label + "_" + action, exe, "autopilot", action, *args,
                         "--json", data=data)
        obj = parse_json(payload)
        require(obj["ok"] is True and obj["action"] == action, "CLI response")
        return obj

    change("install", "--dry-run")
    require(not list(prefix.iterdir()), "preview wrote into clean prefix")
    change("install", "--apply")
    require(list(prefix.iterdir()) == [exe], "unexpected launcher entries")
    private_launcher(exe, root)
    invoke(env, label + "_help", exe, "autopilot", "--help")
    require(cli("status")["tasks"] == [], "nonempty initial database")
    new = cli("start", "qa-" + label, data=b"Fix addition in sums.py.\n")
    task = new["task_id"]
    require(re.fullmatch("[0-9a-f]{32}", task) and new["state"] == "CREATED",
            "expected one local task with no dispatch")

    def reopen():
        private_launcher(exe, root)
        row, = cli("status")["tasks"]
        details = cli("inspect", task)
        events = cli("history", task)["events"]
        require(row["task_id"] == details["task_id"] == task
                and details["project"] == "qa-" + label and details["state"] == "CREATED"
                and events[0]["kind"] == "CREATED", "wrong project, task or state")
        return row, details, events

    proof = reopen()

    def verify():
        require(reopen() == proof, "state/history changed on reopen")

    def remove():
        saved = inventory(work / "state")
        require("autopilot/state.sqlite3" in saved, "fixture DB missing")
        change("uninstall", "--dry-run")
        private_launcher(exe, root)
        change("uninstall", "--apply")
        require(not list(prefix.iterdir()) and inventory(work / "state") == saved,
                "unexpected removal side effect")
    return verify, remove


def launcher_cycle(root, prior, work):
    # The supported Autopilot transition is two independent checkout/state pairs.
    # No database migration or in-place file replacement.
    if prior:
        old_verify, old_remove = launcher_slot(prior, work / "old", "old")
        before = inventory(work / "old")
    new_verify, new_remove = launcher_slot(root, work / "new", "new")
    new_verify()
    if prior:
        require(inventory(work / "old") == before, "older pair changed during upgrade")
        frozen = inventory(work / "new")
        old_verify()
        require(inventory(work / "new") == frozen, "new pair changed during rollback")
    new_remove()
    if prior:
        old_verify()
        old_remove()
    record("launcher", clean="PASS", switch_and_return="PASS" if prior else "NOT_RUN",
           core_signed="NOT_RUN", migration="NOT_RUN")


def core_cycle(root, rows, prior, old_rows, work, args):
    # Signed, already-provisioned Core package. No signing material is generated.
    arch = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64",
            "aarch64": "arm64"}.get(platform.machine())
    require(arch and re.fullmatch("[0-9a-f]{40}", args.commit), "architecture or revision")
    release = direct(args.release)
    public = direct(args.public_pem)
    require(not public.is_relative_to(release) and not public.is_relative_to(root)
            and not public.is_relative_to(prior), "public verifier must be independent")
    require(sha(read(public, 16384)) == args.public_sha256, "public verification pin")
    require(read(public, 16384).startswith(b"-----BEGIN PUBLIC KEY-----"),
            "expected only a public verification PEM")
    metadata = parse_json(read(release / "manifest.json", 65536))
    require(metadata["revision"] == args.commit and metadata["version"] == "0.4.0"
            and type(metadata["settings_schema"]) is int and metadata["settings_schema"] == 1,
            "release identity or schema")
    require(read(release / "manifest.sig", 65536), "detached signature required")
    archive = read(release / ("dot-sandbox-linux-" + arch + ".zip"))
    require(sha(archive) == metadata["sha256"][arch], "release content digest")
    members = core_names(root)
    with zipfile.ZipFile(io.BytesIO(archive)) as f:
        require(len(f.infolist()) == len(members) and set(f.namelist()) == members
                and sum(i.file_size for i in f.infolist()) <= LIMIT, "Core file set")
        require(all(sha(f.read(n)) == rows[n] for n in members), "archive not candidate")
    old_hash, new_hash = core_digest(old_rows, members), core_digest(rows, members)
    require(old_hash != new_hash, "identical Core; not evidence of version change")
    env = fixture(work / "managed")
    versions = Path(env["DOT_HOME"]) / "versions"
    pointer = versions / "active.json"

    def cli(step, *command):
        return invoke(env, step, sys.executable, "-IBS", prior / "updater.py", *command)

    def read_selection():
        return parse_json(read(pointer, 4096))

    args_update = ("update", "--from-dir", release, "--key", public)
    before = cli("bootstrap_version", "--version")
    require(before.strip().startswith(b"Dot Sandbox ") and not pointer.exists(),
            "unclean bootstrap")
    cli("signed_preview", *args_update)
    require(not pointer.exists(), "preview activated a tree")
    cli("signed_apply", *args_update, "--apply")
    current = read_selection()
    stage = direct(current["current"])
    require(stage.parent == versions and inventory(stage, members) == {n: rows[n] for n in members},
            "activated artifact differs from candidate")
    check_selector(current, stage, prior, new_hash, old_hash)
    require(cli("activated_version", "--version").strip() == b"Dot Sandbox 0.4.0",
            "unexpected version")
    require(parse_json(cli("activated_profiles", "env", "list")), "empty profiles")
    saved = read(pointer, 4096)
    cli("rollback_preview", "rollback")
    require(read(pointer, 4096) == saved, "rollback preview changed selector")
    cli("rollback_apply", "rollback", "--apply")
    check_selector(read_selection(), prior, stage, old_hash, new_hash)
    require(cli("restored_version", "--version") == before, "bootstrap not restored")
    require(parse_json(cli("restored_profiles", "env", "list")), "empty rollback profiles")
    record("managed_core", commit=args.commit, arch=arch, archive=sha(archive),
           from_tree=old_hash, to_tree=new_hash, signed_update="PASS",
           rollback="PASS", clean_core_wrapper="NOT_RUN", autopilot="NOT_RUN")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("gate", choices=("preflight", "clean", "switch", "core"))
    parser.add_argument("checkout", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--operator-approved", action="store_true")
    parser.add_argument("--new-work", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--previous-manifest", type=Path)
    parser.add_argument("--previous-pin")
    parser.add_argument("--release", type=Path)
    parser.add_argument("--public-pem", type=Path)
    parser.add_argument("--public-sha256")
    parser.add_argument("--commit")
    args = parser.parse_args()
    require(sys.version_info >= (3, 11) and sys.flags.isolated and sys.flags.dont_write_bytecode
            and sys.flags.no_site and not sys.flags.optimize, "use python3 -I -B -S")
    root, manifest = direct(args.checkout), direct(args.manifest)
    require(not Path(__file__).resolve().is_relative_to(root), "keep QA outside checkout")
    rows = snapshot(root, manifest, PIN)
    record("candidate", manifest=PIN, files=len(rows), gate=args.gate, python=platform.python_version())
    prior = None
    if args.gate == "preflight":
        require(not args.operator_approved and args.new_work is None, "preflight is read-only")
        preflight(root, rows)
    else:
        require(args.operator_approved and args.new_work is not None, "operator gate not approved")
        require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0
                and os.getgid() == os.getegid(), "ordinary Linux account required")
        require(shutil.which("python3", path=os.defpath), "no system Python")
        if args.gate in ("switch", "core"):
            require(args.previous and args.previous_manifest and args.previous_pin,
                    "independently verified previous snapshot required")
            prior, old_manifest = direct(args.previous), direct(args.previous_manifest)
            old_rows = snapshot(prior, old_manifest, args.previous_pin)
            require(prior != root and old_rows != rows, "distinct snapshots required")
            record("previous", manifest=args.previous_pin, files=len(old_rows))
        work = args.new_work
        require(work.is_absolute() and work == work.resolve()
                and all(not work.is_relative_to(p) for p in (root, prior) if p),
                "separate absolute scratch path required")
        os.umask(0o077)
        work.mkdir(mode=0o700, exist_ok=False)
        if args.gate == "core":
            require(args.release and args.public_pem and args.public_sha256 and args.commit,
                    "missing signed artifacts or independent pins")
            core_cycle(root, rows, prior, old_rows, work, args)
        else:
            launcher_cycle(root, prior, work)
    require(snapshot(root, manifest, PIN) == rows, "candidate drift")
    if prior:
        require(snapshot(prior, old_manifest, args.previous_pin) == old_rows, "previous drift")
    record("gate_complete", gate=args.gate, status="PASS", input_unchanged=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        record("gate_incomplete", status="BLOCKED", category=type(exc).__name__,
               reason=str(exc) if isinstance(exc, Stop) else "check fixture and previous step")
        sys.exit(1)
