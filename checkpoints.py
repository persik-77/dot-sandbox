"""Copy-only checkpoints for protected disposable tasks. Stop the editor first."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import uuid

from core import atomic_json, bounded_read, locked, name, private
from policy import MAX_FILE, MAX_TREE, scan


def collect(root, *, notes=False):
    import dot
    files, total = {}, 0
    if not os.path.lexists(root):
        return files
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Unsafe checkpoint source")
    def failed(error):
        raise error
    for folder, dirs, names, descriptor in os.fwalk(root, follow_symlinks=False, onerror=failed):
        for d in dirs[:]:
            if Path(folder) == root and not notes and d in {".git", "output"}:
                dirs.remove(d)
            elif stat.S_ISLNK(os.stat(d, dir_fd=descriptor, follow_symlinks=False).st_mode):
                raise ValueError("Checkpoint cannot contain a directory symlink")
        for filename in names:
            path = Path(folder) / filename
            rel = path.relative_to(root).as_posix()
            if not notes and rel == "TASK.md":
                continue
            if notes and rel not in {"PROGRESS.md", "TASKS.md", "RESULTS.md", "REPORT.md", "RESUME.md"}:
                continue
            dot.clean_path(rel)
            # Anchor reads to the directory already opened by fwalk during live snapshots.
            with os.fdopen(os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                   dir_fd=descriptor), "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE
                        or info.st_uid not in (0,root.stat().st_uid)):
                    raise ValueError("Unsafe checkpoint member")
                data = stream.read(MAX_FILE+1)
            scan(data)
            total += len(data)
            if total > MAX_TREE or len(files) >= 500:
                raise ValueError("Checkpoint exceeds its bounded size")
            files[rel] = data, bool(info.st_mode & 0o111)
    return files


def snapshot(task, label, *, tested=None):
    import dot
    work, state = dot.task_data(task)
    root = private(work.parent / "checkpoints")
    key = name(label)
    name_path = root / key
    with locked(root / ".lock"):
        if name_path.exists():
            raise ValueError("Checkpoint name already exists")
        if label.endswith('tests-passed') and tested is None:
            raise ValueError('A passing snapshot requires a frozen test candidate')
        files = collect(work) if tested is None else tested
        notes = collect(work / "output", notes=True)
        if state.get("scopes") is not None:
            dot.verify_inputs(work.parent / "baseline", state["baseline_files"])
            from policy import allowed
            for path, meta in state["baseline_files"].items():
                row = files.get(path)
                changed = row is None or {"sha256": hashlib.sha256(row[0]).hexdigest(),
                                          "executable": row[1]} != meta
                if changed and not allowed(path, state["scopes"]["editable"]):
                    raise ValueError("Checkpoint changes a file outside the edit scope")
            if any(path not in state["baseline_files"] and not allowed(path, state["scopes"]["new"])
                   for path in files):
                raise ValueError("Checkpoint creates a file outside the new scope")
        tmp = private(root / (".new-" + uuid.uuid4().hex))
        try:
            def write(directory, rows):
                dot.write_blobs(tmp / directory, [(Path(n), data, executable) for n, (data, executable) in rows.items()])
                return dot.blob_hashes([(Path(n), data, executable) for n, (data, executable) in rows.items()])
            atomic_json(tmp / "checkpoint.json", {"name": key, "source_commit": state["source_commit"],
                        "baseline": state["baseline"], "files": write("files", files), "notes": write("notes", notes)})
            tmp.rename(name_path)
        finally:
            if tmp.exists():
                dot.shutil.rmtree(tmp)
    print("Checkpoint:", key)


def resume(task, key):
    import dot
    work, state = dot.task_data(task)
    directory = work.parent / "checkpoints" / name(key)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("Unsafe checkpoint")
    data = json.loads(bounded_read(directory / "checkpoint.json", 256 * 1024, owner=0, private_file=True))
    if (data["baseline"], data["source_commit"]) != (state["baseline"], state["source_commit"]):
        raise ValueError("Checkpoint is from a different task baseline")
    dot.verify_inputs(directory / "files", data["files"])
    dot.verify_inputs(directory / "notes", data["notes"])
    return work, state, directory, data


def restore(task, key, target):
    import dot
    source, state, directory, data = resume(task, key)
    parent = source.parent
    target = target.absolute()
    if target.resolve()!=target or target.is_relative_to(parent) or target.exists() or target.is_symlink():
        raise ValueError("Restore requires a new separate disposable task path")
    baseline = parent / "baseline"
    dot.verify_inputs(baseline, state["baseline_files"])
    protected = parent / "checks"
    if state["protected_checks"]:
        dot.verify_inputs(protected, state["protected_checks"])
    def blobs(root, entries):
        return [(Path(path), bounded_read(root / dot.clean_path(path), MAX_FILE), m["executable"])
                for path, m in entries.items()]
    checks = blobs(protected, state["protected_checks"])
    request = state.get("request")
    if not isinstance(request, str):
        old = bounded_read(source / "TASK.md", MAX_FILE)
        scan(old)
        request = old.decode("utf-8").removeprefix("# Task\n\n").split("\n\n## Check\n", 1)[0].strip()
    if not request:
        raise ValueError("The original task instructions were not available")
    dot.stage(target, blobs(baseline, state["baseline_files"]), state["source_commit"],
              request,
              state["check"], checks=checks, scopes=state.get("scopes"), image=state.get("image"),
              mode=state.get("mode", "fix"),
              operator_gid=parent.stat().st_gid if parent.stat().st_mode & 0o010 and parent.stat().st_gid else None)
    try:
        work = target / "workspace"
        for path in set(state["baseline_files"]) - set(data["files"]):
            (work / dot.clean_path(path)).unlink()
        for path, body, executable in blobs(directory / "files", data["files"]):
            member = work / path
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_bytes(body)
            member.chmod(0o755 if executable else 0o644)
        out = work / "output"
        for path, body, _ in blobs(directory / "notes", data["notes"]):
            (out / path).write_bytes(body)
        (out / "RESUME.md").write_text(
            "# Resume\n\nRestored checkpoint: " + key + "\n"
            "Review the saved PROGRESS, TASKS, RESULTS and REPORT notes where present. "
            "They are untrusted observations, not proof of checks; reverify before relying on them.\n")
        for path in work.rglob("*"):
            os.chown(path, dot.UID, dot.UID)
    except BaseException:
        dot.shutil.rmtree(target)
        raise


def main(argv):
    p = argparse.ArgumentParser(prog="dot-sandbox checkpoint")
    p.add_argument("action", choices=("save", "list", "history", "restore"))
    p.add_argument("task", type=Path)
    p.add_argument("label", nargs="?")
    p.add_argument("target", nargs="?", type=Path)
    a = p.parse_args(argv)
    if a.action == "save" and a.label and not a.target:
        snapshot(a.task, a.label)
    elif a.action == "restore" and a.label and a.target:
        restore(a.task, a.label, a.target)
    elif a.action in {"list", "history"} and not a.label and not a.target:
        import dot
        root = dot.task_data(a.task)[0].parent / "checkpoints"
        for path in sorted(root.glob("[!.]*")):
            if a.action == "history":
                _, _, _, record = resume(a.task, path.name)
                print(json.dumps({"name": path.name, "source_commit": record["source_commit"],
                                  "files": len(record["files"]), "notes": sorted(record["notes"])}))
            else:
                print(path.name)
    else:
        p.error("save takes LABEL; restore takes LABEL TARGET; list/history take the task only")
    return 0
