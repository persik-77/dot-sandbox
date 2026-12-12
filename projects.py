"""Named, private project profiles. Named launchers never use the live checkout."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import sys
import tempfile
import uuid

from core import atomic_json, bounded_read, locked, name, private, state_root

ROOT = Path(__file__).resolve().parent
MODES = {
    "fix": "Inspect the request and surrounding code. Reproduce the failure before editing. Make a minimal diff.",
    "build": "Inspect contracts and existing design. Implement the smallest complete change; check edge cases.",
    "review": "Read only. Cite actual file and line evidence; state limits and unreviewed areas. Do not edit or execute project code.",
    "optimize": "Inspect first; record a baseline benchmark, retain correctness checks, and compare the same workload.",
    "research": "Inspect the available evidence. Separate observations, unknowns and hypotheses. Do not claim unrun checks.",
}
PROFILES = {"base": "dot-sandbox:local", "python-tests": "dot-sandbox:python-tests", "pdf-ocr": "dot-sandbox:pdf-ocr"}
import environments
PROFILES.update(environments.PROFILES)
IMAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,200}\Z")


def rules(mode):
    return MODES[mode] + "\nKeep the existing checks. Inspect the final diff and record actual results, edge cases, and unknowns."


def profiles():
    return private(state_root() / "projects")


def profile(key):
    path = profiles() / (name(key) + ".json")
    return json.loads(bounded_read(path, 64 * 1024, owner=os.getuid(), private_file=True))


def scope_list(values, check_path, protected):
    out = []
    for value in values:
        path = str(check_path(value.rstrip("/")))
        if any(p == path or p.startswith(path + "/") for p in protected):
            raise ValueError("Edit and create scopes must not cover protected checks")
        out.append(path + ("/" if value.endswith("/") else ""))
    return sorted(set(out))


def add(a):
    import dot
    from policy import scan
    scan(a.task.encode())
    if a.check:
        scan(a.check.encode())
    key = name(a.name)
    repo = a.repo.resolve(strict=True)
    if a.mode == "review":
        import review
        if not a.review_profile or a.edit or a.new:
            raise ValueError("Review needs a read-only --review-profile and no write scopes")
        rp = a.review_profile.resolve(strict=True)
        config = review.load_profile(rp)
        if config[0] != repo or sorted(config[2]) != sorted(a.include):
            raise ValueError("Review profile repository and paths must match the named project")
        review.selected_snapshot(config)
    else:
        if a.review_profile or not a.check or not a.check_include:
            raise ValueError("Use a saved check command and at least one protected committed check")
        commit, _ = dot.source_files(repo, a.revision, a.include)
        dot.source_files(repo, commit, a.check_include)
    if set(a.check_include) & set(a.include):
        raise ValueError("Working source and protected checks must not overlap")
    image = a.image or PROFILES[a.profile]
    if not IMAGE_NAME.fullmatch(image):
        raise ValueError("Invalid local image name")
    editable = scope_list(a.edit, dot.clean_path, a.check_include)
    new = scope_list(a.new, dot.clean_path, a.check_include)
    if a.mode != "review" and (not (editable or new) or not a.task.strip()):
        raise ValueError("Supply the task and explicit --edit and/or --new scopes")
    p = profiles() / (key + ".json")
    with locked(state_root()/'clean.lock',wait=False), locked(p.with_suffix(".lock")):
        if p.exists():
            raise ValueError("Project name already exists")
        atomic_json(p, dict(repo=str(repo), revision=a.revision, include=a.include, editable=editable,
                            new=new, protected=a.check_include, check=a.check, image=image,
                            wizard=getattr(a, "wizard", False), omit=getattr(a, "exclude", []),
                            recommended_profile=getattr(a,'recommended_profile',a.profile),
                            profile=a.profile, mode=a.mode, task=a.task,
                            review_profile=str(rp) if a.mode == "review" else None))
    print("Saved project:", key)


def prepare_task(key, config, target, request=None):
    cmd = [sys.executable, "-I", "-B", str(ROOT / "dot.py"), "prepare", config["repo"], str(target),
           "--revision", config["revision"], "--task", request or config["task"],
           "--mode", config["mode"], "--check", config["check"], "--image", config["image"], "--scoped"]
    for field, option in (("include", "--include"), ("protected", "--check-include"),
                          ("editable", "--edit"), ("new", "--new")):
        for path in config[field]:
            cmd.extend((option, path))
    if os.getuid() != 0:
        cmd = ["sudo", "--", *cmd, "--operator-gid", str(os.getgid())]
    sp.run(cmd, check=True)


def start(a):
    key, p = name(a.name), profile(a.name)
    if p.get("wizard"):
        from init_wizard import drift
        drift(p)
        if p["mode"] != "review":
            from verify import doctor
            if doctor(key) and not a.accept_failing_baseline:
                raise ValueError("Baseline checks failed. Inspect dot doctor, then explicitly pass --accept-failing-baseline.")
    if p["mode"] == "review":
        import review
        config = review.load_profile(p["review_profile"])
        if str(config[0]) != p["repo"] or sorted(config[2]) != sorted(p["include"]):
            raise ValueError("Named Review project no longer matches its saved selection")
        review.selected_snapshot(config)
        command = [sys.executable, "-I", "-B", str(ROOT / "review.py"), "serve", p["review_profile"]]
        if a.local:
            print(shlex.join(["env", "DOT_SANDBOX_IMAGE=" + p["image"], *command]))
            return
        from remote.connect import connect_review
        return connect_review(ROOT, p["image"], name(a.session or key), p["review_profile"], a.reconfigure)
    tasks = private(state_root() / "tasks")
    target = tasks / (key + "-" + uuid.uuid4().hex[:12])
    prepare_task(key, p, target)
    print("Task:", target, flush=True)
    if not a.local:
        cmd = [sys.executable, "-I", "-B", str(ROOT / "dot.py"), "connect", "--task", str(target),
               "--session", a.session or key, "--image", p["image"]]
        if a.reconfigure:
            cmd.append("--reconfigure")
        return sp.run(cmd).returncode


def review_fix(a):
    import review
    import dot
    cfg = review.load_profile(a.profile)
    snapshot = review.selected_snapshot(cfg)
    revision, files = review.arm(snapshot)
    selected, entries = set(), []
    for finding in a.finding:
        file, sep, line = finding.rpartition(":")
        if not sep or file not in files or not line.isascii() or not line.isdigit():
            raise ValueError("Findings must point to PATH:LINE in the approved snapshot")
        line = int(line)
        if not 1 <= line <= len(files[file].splitlines()):
            raise ValueError("Finding line outside approved source")
        selected.add(file)
        entries.append(f"{file}:{line}")
    committed, blobs = dot.source_files(cfg[0], revision, sorted(files))
    if any(content.decode() != files[str(path)] for path, content, _ in blobs):
        raise ValueError("Approved snapshot differs from the protected source")
    checks = dot.source_files(cfg[0], revision, a.check_include)[1]
    if set(files) & set(a.check_include):
        raise ValueError("Select protected checks outside the writable snapshot")
    if not IMAGE_NAME.fullmatch(a.image) or not a.check.strip() or not a.task.strip():
        raise ValueError("Provide a valid image, nonempty task and protected check command")
    if a.operator_gid is not None and not 0 < a.operator_gid < 2**32 - 1:
        raise ValueError("Use a non-root operator group")
    dot.stage(a.target, blobs, committed, a.task + "\n\nSelected findings:\n" + "\n".join(entries),
              a.check, checks=checks, scopes={"editable": sorted(selected), "new": []},
              image=a.image, mode="fix", operator_gid=a.operator_gid)


def project_shell(a):
    cwd = Path(profile(a.name)["repo"]) if a.name else Path.cwd()
    entry = shlex.quote(str(ROOT / "dot-sandbox"))
    with tempfile.TemporaryDirectory(prefix="dot-project-shell-") as directory:
        rc = Path(directory) / "bashrc"
        rc.write_text("unalias dot 2>/dev/null || true\n"
                      + 'dot() { sh ' + entry + ' "$@"; }\n'
                      + "PS1='(dot-sandbox) \\w\\$ '\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items()
               if k not in {"BASH_ENV", "ENV"} and not k.startswith("BASH_FUNC_dot")}
        return sp.run(["bash", "--noprofile", "--rcfile", str(rc), "-i"], cwd=cwd, env=env).returncode


def parser(operation, argv):
    p = argparse.ArgumentParser(prog=f"dot-sandbox {operation}")
    if operation == "project":
        group = p.add_subparsers(dest="action", required=True)
        sub = group.add_parser("add")
        sub.add_argument("name")
        sub.add_argument("repo", type=Path)
        sub.add_argument("--revision", default="HEAD")
        sub.add_argument("--include", action="append", required=True)
        for option in ("edit", "new", "check-include"):
            sub.add_argument("--" + option, action="append", default=[])
        sub.add_argument("--task", default="")
        sub.add_argument("--check")
        sub.add_argument("--profile", choices=PROFILES, default="base")
        sub.add_argument("--image")
        sub.add_argument("--review-profile", type=Path)
        sub.add_argument("--mode", choices=MODES, default="fix")
        sub.set_defaults(handler=add)
        group.add_parser("list").set_defaults(handler=lambda _: print("\n".join(
            f.stem for f in sorted(profiles().glob("*.json")) if not f.is_symlink())))
    elif operation == "shell":
        p.add_argument("name", nargs="?", help="start in the named project checkout; otherwise use this directory")
        p.set_defaults(handler=project_shell)
    elif operation == "start":
        p.add_argument("name")
        p.add_argument("--local", action="store_true", help="prepare locally without launching a tunnel")
        p.add_argument("--accept-failing-baseline", action="store_true",help="start despite observed baseline failures")
        p.add_argument("--session")
        p.add_argument("--reconfigure", action="store_true")
        p.set_defaults(handler=start)
    else:
        p.add_argument("profile", type=Path)
        p.add_argument("target", type=Path)
        p.add_argument("--finding", action="append", required=True)
        p.add_argument("--task", required=True)
        p.add_argument("--check", required=True)
        p.add_argument("--check-include", action="append", required=True)
        p.add_argument("--image", default=PROFILES["base"])
        p.add_argument("--operator-gid", type=int,
                       default=int(os.environ["SUDO_GID"]) if os.environ.get("SUDO_GID", "").isdigit() and int(os.environ["SUDO_GID"]) else None)
        p.set_defaults(handler=review_fix)
    a = p.parse_args(argv)
    return a.handler(a)
