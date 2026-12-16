"""Eco16 copy-only QA. Export this file and the three pinned inputs separately.

No historical entry point, PIN, installer, test or release manifest is edited.
The caller must supply an independently approved full candidate digest.
"""
import argparse
import ast
from contextlib import ExitStack, contextmanager, redirect_stdout
from hashlib import sha256
from importlib.machinery import PathFinder
from io import StringIO
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace


HERE = Path(__file__).absolute()
BASE = "dadf02f70fd89647168332204fc0a9ab9da21b56a269b3828ebcb0bc4554b36c"
KIT = "917d39b4258f04ee8f6feffb1530f5fbfe511b5e6a611532d18e9d1183868b07"
VALIDATOR = "676a9b402c72754d48fd156cf1c2dc36096dcd97835857e139edaf0cf48374e5"
SCHEMA = "eco16-copy-qa/1"


class Blocked(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Blocked(reason)


def absolute(raw):
    path = Path(raw)
    need(path.anchor == "/" and ".." not in path.parts and str(path) == str(raw)
         and str(path).isprintable(), "use canonical absolute paths")
    return path


def separate(*paths):
    for i, p in enumerate(paths):
        absolute(p)
        need(p.resolve(strict=True) == p, "indirect input")
        for other in paths[:i]:
            need(not p.is_relative_to(other) and not other.is_relative_to(p),
                 "overlapping inputs")


def read_direct(path, limit):
    need(absolute(path).resolve(strict=True) == path, "indirect file")
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= limit,
         "linked, non-regular or oversize file")

    def mark(s):
        return s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        need(mark(st) == mark(os.fstat(f.fileno())), "file replaced")
        data = f.read(limit + 1)
        need(len(data) == st.st_size and mark(st) == mark(os.fstat(f.fileno()))
             == mark(path.lstat()), "file changed")
    return data, mark(st)


def support(folder):
    result = {}
    for name, pin in (("lifecycle.py", KIT), ("validate_deploy15ze.py", VALIDATOR),
                      ("eco16-input.sha256", BASE), (HERE.name, None)):
        raw, stamp = read_direct(folder / name, 4 * 1024**2)
        digest = sha256(raw).hexdigest()
        need(pin is None or pin == digest, "wrong external QA component: " + name)
        result[name] = digest, stamp
    return result


def library(path):
    # Trusted, byte-checked source file outside the target; never its __main__.
    return SimpleNamespace(**runpy.run_path(str(path), run_name="_eco16_" + path.stem))


@contextmanager
def unchanged(probe, reason):
    before = probe()
    try:
        yield before
    finally:
        need(before == probe(), reason)


def tree(v, root, rows):
    actual, _, stamps, extra = v.scan(root, rows)
    need(actual == rows and not extra, "different files, bytes or directories")
    return stamps


def snapshot(v, qa, root, manifest, pin, baseline=None):
    raw, identity = v.external(manifest)
    rows = v.parse(raw, pin)
    history = None
    if baseline is not None:
        need(len(baseline) == 368 and baseline.items() <= rows.items(),
             "not an additions-only eco16 candidate")
        check = v.verify(root, manifest, pin)
        need(check["candidate"] == "MATCH" and check["j4_controls_matched"] == 113,
             "candidate or protected controls did not verify")
        history = check["review46"]
    stamps = tree(v, root, rows)
    need(qa.snapshot(root, manifest, pin) == rows and (raw, identity) == v.external(manifest),
         "snapshot or manifest drift")
    return rows, stamps, identity, history


def new_work(path, inputs, uid):
    parent = absolute(path).parent
    need(parent.resolve(strict=True) == parent and not os.path.lexists(path),
         "need a new scratch path")
    for item in inputs:
        need(not path.is_relative_to(item) and not item.is_relative_to(path),
             "scratch overlaps input")
    st = parent.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == uid and stat.S_IMODE(st.st_mode) == 0o700,
         "scratch parent must be private and owned")
    for ancestor in parent.parents:
        st = ancestor.lstat()
        need(st.st_uid in (0, uid) and (not st.st_mode & 0o022 or st.st_mode & stat.S_ISVTX),
             "untrusted scratch ancestor")
    path.mkdir(mode=0o700)


def write_new(path, data):
    with path.open("xb") as dst:
        need(dst.write(data) == len(data), "short copy")


def stage(v, source, rows, target):
    # Only canonical paths returned by validator.parse, never copytree or links.
    target.mkdir(mode=0o700)
    for name, expected in rows.items():
        raw, stamp = v.external(source / name)
        need(sha256(raw).hexdigest() == expected, "source changed before copying")
        dest = target / name
        dest.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        write_new(dest, raw)
        if stamp[2] & stat.S_IXUSR:
            dest.chmod(0o700)
    tree(v, target, rows)
    return target


def distinct(qa, root, rows, old, gate):
    if gate == "core":
        members = qa.core_names(root)
        need(qa.core_digest(rows, members) != qa.core_digest(old, members),
             "identical Core bindings")
    else:
        body = qa.read(root / "install46.sh").decode().split("<<'PY'\n", 1)[1].removesuffix("PY\n")
        value, = [s.value for s in ast.parse(body).body if isinstance(s, ast.Assign)
                  and getattr(s.targets[0], "id", None) == "REQUIRED"]
        paths = set(ast.literal_eval(value)) | {"install46.sh"}
        need(len(paths) == 32 and paths <= rows.keys() and paths <= old.keys()
             and any(rows[p] != old[p] for p in paths), "incomplete or identical launcher pair")


def expected_offline(qa, root, rows):
    digest = qa.core_digest(rows, qa.core_names(root))
    return dict(step="offline_checks", passed=18, core_tree=digest, archive_members=50,
                launcher_required=31, absent_from_core=26, clean_install="NOT_RUN",
                signed_update="NOT_RUN", real_rollback="NOT_RUN")


def same_evidence(actual, expected):
    # Dict equality alone treats false as 0 and 18.0 as 18.
    return (json.dumps(actual, sort_keys=True, allow_nan=False)
            == json.dumps(expected, sort_keys=True, allow_nan=False))


def origins(root):
    paths = {}
    for name in ("updater", "core", "environments", "test_finish15y_9_1",
                 "test_g4_2_install", "test_g4_3_upgrade"):
        base = root / "tests" if name.startswith("test_") else root
        paths[name] = base / (name + ".py")
        spec = PathFinder.find_spec(name, [str(root), str(root / "tests")])
        need(spec is not None and spec.origin == str(paths[name]), "shadowed preflight source")
    return paths


def preflight(qa, root, rows, expected):
    # The kit installs a permanent write/process guard. Use its own process.
    paths = origins(root)
    need(not paths.keys() & sys.modules.keys(), "preloaded candidate module")
    try:
        with redirect_stdout(StringIO()) as out:
            qa.preflight(root, rows)
    except qa.Stop as exc:
        raise Blocked("qa-kit preflight: " + str(exc)) from exc
    proof = qa.parse_json(out.getvalue().splitlines()[-1])
    need(same_evidence(proof, expected), "wrong kit test count or scope")
    for name, path in paths.items():
        need(Path(sys.modules[name].__file__).resolve(strict=True) == path,
             "unexpected module origin")


def child_preflight(qa, copy, args, expected):
    command = [sys.executable, "-I", "-B", "-S", str(HERE), "preflight",
               "--checkout", str(copy), "--manifest", str(args.manifest), "--sha256", args.sha256]
    result = subprocess.run(command, cwd=args.new_work, timeout=120, stdin=subprocess.DEVNULL,
                            capture_output=True, env={"PATH": os.defpath, "LANG": "C.UTF-8",
                                                      "HOME": str(args.new_work)})
    need(result.returncode == 0 and not result.stderr
         and same_evidence(qa.parse_json(result.stdout), expected),
         "copy preflight did not return the exact complete receipt")


def signed_files(args):
    arch = {"amd64": "amd64", "x86_64": "amd64", "aarch64": "arm64",
            "arm64": "arm64"}.get(platform.machine())
    need(arch and re.fullmatch("[0-9a-f]{40}", args.commit), "architecture or commit")
    pem, identity = read_direct(args.public_pem, 16384)
    need(sha256(pem).hexdigest() == args.public_sha256 and re.fullmatch(
        rb"-----BEGIN PUBLIC KEY-----\r?\n[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\r?\n?", pem),
        "only an independently pinned public verifier is accepted")
    files = {"public.pem": (pem, identity)}
    for name, limit in (("manifest.json", 65536), ("manifest.sig", 65536),
                        (f"dot-sandbox-linux-{arch}.zip", 64 * 1024**2)):
        files[name] = read_direct(args.release / name, limit)
    return files


def copy_signed(work, files, args):
    release = work / "signed"
    release.mkdir(mode=0o700)
    for name, (raw, _) in files.items():
        write_new((work if name == "public.pem" else release) / name, raw)
    return argparse.Namespace(release=release, public_pem=work / "public.pem",
                              public_sha256=args.public_sha256, commit=args.commit)


def confirm_rollback(qa, v, root, rows, prior, old, work):
    versions = work / "managed/core/versions"
    selection = qa.parse_json(qa.read(versions / "active.json", 4096))
    archive = qa.direct(selection["previous"])
    need(archive.parent == versions, "unexpected retained tree")
    members = qa.core_names(root)
    qa.check_selector(selection, prior, archive, qa.core_digest(old, members),
                      qa.core_digest(rows, members))
    tree(v, archive, {n: rows[n] for n in members})


def operator(args, qa, v, inputs, stack, rows, receipt):
    need(args.operator_approved and os.getuid() == os.geteuid() != 0
         and os.getgid() == os.getegid() and shutil.which("python3", path=os.defpath),
         "explicit approval, ordinary user and system Python required")
    old = prior = None
    if args.gate in ("switch", "core"):
        old, *_ = stack.enter_context(unchanged(
            lambda: snapshot(v, qa, args.previous, args.previous_manifest, args.previous_pin),
            "previous snapshot changed"))
        distinct(qa, args.checkout, rows, old, args.gate)
    if args.gate == "core":
        signed = stack.enter_context(unchanged(lambda: signed_files(args), "signed input drift"))

    work = args.new_work
    new_work(work, inputs, os.getuid())
    root = stage(v, args.checkout, rows, work / "candidate")
    staged_state = stack.enter_context(unchanged(lambda: tree(v, root, rows), "candidate copy drift"))
    child_preflight(qa, root, args, receipt)
    need(tree(v, root, rows) == staged_state, "copy changed during preflight")
    if old is not None:
        prior = stage(v, args.previous, old, work / "previous")
        stack.enter_context(unchanged(lambda: tree(v, prior, old), "previous copy drift"))
    if args.gate == "core":
        staged = copy_signed(work, signed, args)
        copied = stack.enter_context(unchanged(lambda: signed_files(staged), "signed copy drift"))
        need(all(copied[n][0] == signed[n][0] for n in signed), "wrong signed copy")

    # The kit gets only temporary paths. Do not feed real HOME/state to its CLIs.
    try:
        with redirect_stdout(StringIO()) as log:
            if args.gate == "core":
                qa.core_cycle(root, rows, prior, old, work, staged)
                confirm_rollback(qa, v, root, rows, prior, old, work)
            else:
                qa.launcher_cycle(root, prior, work)
    except qa.Stop as exc:
        raise Blocked("qa-kit copy: " + str(exc)) from exc
    *events, final = [qa.parse_json(line) for line in log.getvalue().splitlines()]
    need(events and all(x["exit_code"] == x["stderr_bytes"] == 0 for x in events),
         "incomplete command evidence")
    if args.gate == "core":
        need(final["step"] == "managed_core" and final["signed_update"] == final["rollback"]
             == "PASS", "incomplete Core evidence")
    else:
        need(final["step"] == "launcher" and final["clean"] == "PASS"
             and final["switch_and_return"] == ("PASS" if prior else "NOT_RUN"),
             "incomplete launcher evidence")
    return dict(steps=[x["step"] for x in events], result=final,
                previous_sha256=getattr(args, "previous_pin", None))


def parse(argv):
    keys = [s.partition("=")[0] for s in argv if s.startswith("--")]
    need(len(keys) == len(set(keys)), "repeated option")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="gate", required=True)
    for gate in ("preflight", "clean", "switch", "core"):
        cmd = sub.add_parser(gate, allow_abbrev=False)
        paths, values = ["checkout", "manifest"], ["sha256"]
        if gate != "preflight":
            cmd.add_argument("--operator-approved", action="store_true", required=True)
            paths.append("new-work")
        if gate in ("switch", "core"):
            paths.extend(["previous", "previous-manifest"])
            values.append("previous-pin")
        if gate == "core":
            paths.extend(["release", "public-pem"])
            values.extend(["public-sha256", "commit"])
        for name in paths:
            cmd.add_argument("--" + name, type=absolute, required=True)
        for name in values:
            cmd.add_argument("--" + name, required=True)
    return parser.parse_args(argv)


def run(args):
    need(sys.platform == "linux" and sys.version_info >= (3, 11) and sys.flags.isolated
         and sys.flags.no_site and sys.dont_write_bytecode and not sys.flags.optimize,
         "Linux Python 3.11+ -I -B -S without optimization required")
    inputs = [HERE.parent, args.checkout, args.manifest]
    if args.gate in ("switch", "core"):
        inputs.extend([args.previous, args.previous_manifest])
    if args.gate == "core":
        inputs.extend([args.release, args.public_pem])
    separate(*inputs)
    with ExitStack() as stack:
        trusted = stack.enter_context(unchanged(lambda: support(HERE.parent), "QA drift"))
        v = library(HERE.parent / "validate_deploy15ze.py")
        qa = library(HERE.parent / "lifecycle.py")
        baseline = v.parse(v.external(HERE.parent / "eco16-input.sha256")[0], BASE)
        rows, _, _, review = stack.enter_context(unchanged(
            lambda: snapshot(v, qa, args.checkout, args.manifest, args.sha256, baseline),
            "candidate drift"))
        evidence = expected_offline(qa, args.checkout, rows)
        report = dict(schema=SCHEMA, gate="preflight", gate_status="PASS", input_unchanged=True,
                      release_authorized=False, full_tests="NOT_RUN", live="NOT_RUN",
                      runner=trusted[HERE.name][0], kit=KIT, validator=VALIDATOR,
                      baseline=BASE, candidate=args.sha256, files=len(rows), review46=review,
                      python=platform.python_version(), offline=evidence)
        if args.gate == "preflight":
            preflight(qa, args.checkout, rows, evidence)
        else:
            os.umask(0o077)
            detail = operator(args, qa, v, inputs, stack, rows, report)
            report.update(gate=args.gate, operator_copy=detail)
    # No success emitted until every original and copy has been rechecked.
    return report


def main(argv):
    try:
        report = run(parse(argv))
    except Exception as exc:
        print(json.dumps(dict(schema=SCHEMA, gate_status="BLOCKED", release_authorized=False,
                              category=type(exc).__name__,
                              reason=str(exc) if isinstance(exc, Blocked) else "check gate inputs and evidence"),
                         sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
