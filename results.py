"""Verify result receipts, compare variants and create confirmed local refs."""
import argparse
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import stat
import subprocess as sp
import tempfile

from core import atomic_json, bounded_read
from policy import scope_patch

MAX = 9 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def receipt(task, out):
    import dot
    work, manifest = dot.task_data(task)
    root = work.parent
    out = out.absolute()
    out_info = out.lstat()
    if (out.parent.resolve() != root or not out.name.startswith("result-")
            or not stat.S_ISDIR(out_info.st_mode) or out_info.st_uid != 0 or out_info.st_mode & 0o077):
        raise ValueError("Choose a protected result directory in this task")
    kwargs = {"owner": 0, "private_file": True}
    record = json.loads(bounded_read(out / "result.json", 512 * 1024, **kwargs))
    patch = bounded_read(out / "changes.patch", MAX, **kwargs)
    log = bounded_read(out / "tests.log", MAX, **kwargs)
    expected = {"baseline_commit": manifest["baseline"], "source_commit": manifest["source_commit"],
                "check": manifest["check"], "baseline_files": manifest["baseline_files"],
                "protected_checks": manifest["protected_checks"]}
    if (record.get("binding") != "patch-snapshot"
            or any(record.get(k) != v for k, v in expected.items())
            or record.get("patch_sha256") != digest(patch)
            or record.get("test_log_sha256") != digest(log)):
        raise ValueError("Result is stale, incomplete or has invalid hashes")
    dot.verify_inputs(root / "baseline", manifest["baseline_files"])
    if manifest["protected_checks"]:
        dot.verify_inputs(root / "checks", manifest["protected_checks"])
    if manifest.get("scopes") is not None:
        scope_patch(patch, manifest["baseline_files"], **manifest["scopes"], cwd=root)
    return record, patch, log


def comparison(rows):
    a, b = rows
    fields = ("source_commit", "baseline_files", "protected_checks", "check", "image_id", "verifier_sha256")
    if any(a.get(k) != b.get(k) for k in fields):
        raise ValueError("Variants must have identical source, protected inputs, check, verifier and image")
    return {"same_inputs": True, "variants": [{k: row.get(k) for k in (
        "patch_sha256", "test_exit", "elapsed_seconds", "mcp_context_bytes")} for row in rows]}


def create_branch(repo, branch, confirmation, record, patch):
    if confirmation != branch or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,80}", branch):
        raise ValueError("Explicitly confirm the exact branch name with --confirm NAME")
    if type(record.get("test_exit")) is not int or record["test_exit"] != 0 or not patch:
        raise ValueError("A passing verified result with a nonempty patch is required")
    commit = record.get("source_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit):
        raise ValueError("Verified source commit is required")
    if digest(patch) != record.get("patch_sha256"):
        raise ValueError("Patch hash mismatch")
    repo = repo.resolve(strict=True)
    from sessions import operator_uid
    uid = operator_uid()
    try:
        operator = pwd.getpwuid(uid)
    except KeyError:
        if uid != os.getuid():
            raise ValueError('The invoking sudo operator has no local account') from None
        operator = None
    repo_meta = repo.stat()
    if not stat.S_ISDIR(repo_meta.st_mode) or repo_meta.st_uid != uid or repo_meta.st_mode & 0o022:
        raise ValueError("Use the invoking operator’s trusted, non-shared source repository")
    run_as = {}
    if os.getuid() == 0 and uid:
        run_as = {"user": uid, "group": operator.pw_gid,
                  "extra_groups": os.getgrouplist(operator.pw_name, operator.pw_gid)}
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env = {k: v for k, v in env.items() if not k.startswith("SUDO_")}
    env.update(HOME=operator.pw_dir if operator else os.environ.get("HOME", os.devnull), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_AUTHOR_NAME="Dot Sandbox",
               GIT_AUTHOR_EMAIL="sandbox@example.invalid", GIT_COMMITTER_NAME="Dot Sandbox",
               GIT_COMMITTER_EMAIL="sandbox@example.invalid")

    def git(*args, data=None):
        return sp.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                       "--no-replace-objects", "-C", str(repo), *args], env=env, input=data,
                      capture_output=True, check=True, timeout=30, **run_as).stdout.decode().strip()

    if Path(git("rev-parse", "--show-toplevel")) != repo or git("rev-parse", f"{commit}^{{commit}}") != commit:
        raise ValueError("Repository does not contain the exact verified source commit")
    ref = "refs/heads/" + branch
    git("check-ref-format", ref)
    with tempfile.TemporaryDirectory(prefix="dot-index-") as tmp:
        if run_as:
            os.chown(tmp, uid, operator.pw_gid)
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
        git("read-tree", commit)
        git("apply", "--cached", "--binary", "-", data=patch)
        tree = git("write-tree")
        child = git("commit-tree", tree, "-p", commit, "-m", "Apply verified Dot Sandbox result")
        git("update-ref", ref, child, "0" * len(commit))
    return child


def inventory_changed(record, image):
    import dot
    return image != record.get('image_id') or dot.verifier_digest() != record.get('verifier_sha256')


def main(operation, argv):
    import dot
    p = argparse.ArgumentParser(prog=f"dot-sandbox {operation}")
    if operation == "compare":
        p.add_argument("first", type=Path)
        p.add_argument("second", type=Path)
        p.add_argument("--verify", action="store_true", help="run both protected checks before comparing")
        a = p.parse_args(argv)
        pairs = [(out, *receipt(out.parent, out)) for out in (a.first, a.second)]
        compare = comparison([row for _, row, _, _ in pairs])
        if a.verify:
            for index, (out, record, patch, _) in enumerate(pairs):
                work, data = dot.task_data(out.parent)
                image = dot.image_id(data.get("image"))
                if inventory_changed(record, image):
                    raise ValueError("Current image or verifier differs from the frozen result")
                protected = work.parent / "checks" if data["protected_checks"] else None
                check = dot.check_patch(work.parent, work, patch, data, image, protected)
                compare["variants"][index]["reverified_exit"] = check.returncode
        print(json.dumps(compare, indent=2))
        if a.verify and any(row["reverified_exit"] != 0 for row in compare["variants"]):
            return 1
    else:
        p.add_argument("result", type=Path)
        p.add_argument("repo", type=Path)
        p.add_argument("branch")
        p.add_argument("--confirm", required=True)
        a = p.parse_args(argv)
        if a.confirm != a.branch:
            raise ValueError("Explicitly confirm the exact branch name with --confirm NAME")
        record, patch, _ = receipt(a.result.parent, a.result)
        if dot.verifier_digest() != record.get("verifier_sha256"):
            raise ValueError("The trusted verifier differs; export a new result first")
        print(create_branch(a.repo, a.branch, a.confirm, record, patch))
    return 0