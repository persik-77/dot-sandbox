"""Inspect committed bytes only, then save an exact named selection."""
import argparse
import json
from pathlib import Path
import re
import uuid

import dot
import projects
import policy
from core import atomic_json, name, private, state_root

DEPS = {"requirements.txt", "requirements.lock", "pyproject.toml", "go.mod", "go.sum",
        "package.json", "package-lock.json", "Cargo.toml", "Cargo.lock", "tsconfig.json"}
SOURCE = {".py", ".js", ".jsx", ".tsx", ".ts", ".css", ".html", ".go", ".rs", ".sql", ".md"}
CHECK = {"go": "go test ./...", "rust": "cargo test --offline",
         "javascript": "node --test /checks", "typescript": "vitest run --root /checks",
         "frontend": "vitest run --root /checks", "browser": "node --test /checks"}


def inspect(repo, excluded=()):
    commit = dot.git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    selected, protected, deps, skip = [], [], {}, {}
    size = 0
    frameworks = set()
    for raw in dot.git(repo, "ls-tree", "-rz", "--name-only", commit).split(b"\0")[:-1]:
        path = raw.decode("utf8", "replace")
        p = Path(path)
        try:
            policy.scan(raw)
            if not path.isprintable() or path.startswith("-"):
                raise ValueError()
        except ValueError:
            skip["hidden-" + dot.sha(raw)[:12]] = "unsafe name"
            continue
        try:
            dot.clean_path(path)
            if path in excluded:
                skip[path] = "operator exclusion"
                continue
            if set(map(str.lower, p.parts)) & {"logs", "dist", "build", "credentials", "config.py", "vendor"}:
                skip[path] = "runtime or sensitive configuration"
                continue
            if p.name not in DEPS and p.suffix not in SOURCE:
                skip[path] = "outside source types"
                continue
            _, [(file, data, executable)] = dot.source_files(repo, commit, [path])
        except (dot.SetupError, ValueError):
            skip[path] = "sensitive path, unsafe object or content"
            continue
        size += len(data)
        if p.name in DEPS:
            deps[path] = dot.sha(data)
        frameworks.update(re.findall(r"\b(aiogram|pyrogram|django|flask|react|next|vite|playwright|pytest|fastapi)\b", data.decode().lower()))
        tests = re.search(r"(^|/)(__tests__|tests?|spec)/|(^|/)test_|(_test|\.test|\.spec)\.", path.lower())
        (protected if tests else selected).append(path)
    untracked = dot.git(repo,"-c","core.fsmonitor=false","ls-files","--others","--directory","-z")
    for raw in untracked.split(b"\0")[:-1]:
        try:
            policy.scan(raw)
            path = raw.decode()
            if not path.isprintable():
                raise ValueError()
        except ValueError:
            path = "hidden-" + dot.sha(raw)[:12]
        skip[path] = "untracked, never copied"
    files = selected + protected
    langs = sorted({Path(p).suffix[1:] for p in files if Path(p).suffix in SOURCE})
    js = bool({"js","jsx","ts","tsx"} & set(langs) or "package.json" in deps)
    profile = ("fullstack" if js and "py" in langs else "telegram" if frameworks & {"aiogram","pyrogram"}
               else "browser" if "playwright" in frameworks else "frontend" if frameworks & {"react","next","vite"}
               else "typescript" if {"ts","tsx"} & set(langs) else "javascript" if js else "go" if "go" in langs
               else "rust" if "rs" in langs else "python" if "py" in langs else "database" if "sql" in langs else "base")
    from verify import protected_commands
    commands = list(protected_commands(protected).values())
    return dict(revision=commit, include=selected, protected=protected, excluded=skip, dependencies=deps,
                structure=sorted({str(Path(n).parent) for n in files}),
                languages=langs, frameworks=sorted(frameworks), profile=profile, bytes=size,
                check=(" && ".join("("+c+")" for c in commands) if len(commands)>1 else
                       commands[0] if commands else CHECK.get(profile,"exit 125")),
                build="npm run build" if js else {"rust":"cargo build --offline","go":"go build ./..."}.get(profile,"none"))


def show(d):
    print(json.dumps({k:v for k,v in d.items() if k not in ("include","protected","excluded")}, indent=2))
    for k in ("include", "protected", "excluded"):
        print(k, len(d[k]))
        for path in d[k]:
            print(" ", path, d[k][path] if k == "excluded" else "")
    print("Estimated tokens", (d["bytes"] + 3)//4, "| offline runtime")


def drift(p, verbose=False):
    d = inspect(Path(p["repo"]), p.get("omit", []))
    if verbose:
        show(d)
    if d["revision"] != p["revision"] or d["include"] != p["include"] or (
            p["mode"] != "review" and d["protected"] != p["protected"]):
        raise ValueError("Selection changed. Review HEAD and initialize a new name.")
    return d


def main(op, argv):
    parser = argparse.ArgumentParser(prog="dot " + op)
    parser.add_argument("name", nargs="?")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--mode", choices=projects.MODES)
    parser.add_argument("--task", default="Inspect the selected project and report findings.")
    parser.add_argument("--new", action="append", default=[])
    parser.add_argument("--profile", choices=projects.PROFILES)
    a = parser.parse_args(argv)
    if op == "preview" and a.name:
        p = projects.profile(a.name)
        if p.get("wizard") and not a.exclude and not a.interactive:
            drift(p, True)
            return
        a.repo = Path(p["repo"])
        a.exclude += p.get("omit", [])
        if not p.get("wizard"):
            d = inspect(a.repo)
            for group in ("include", "protected"):
                for path in d[group]:
                    if path not in p["include"] + p["protected"]:
                        d["excluded"][path] = "outside saved selection"
            d.update(include=p["include"], protected=p["protected"])
            show(d)
            return
    repo = a.repo.resolve(strict=True)
    key = name(a.name or repo.name.lower().replace("_", "-")) if op=="init" else None
    while True:
        d = inspect(repo, a.exclude)
        show(d)
        if not (a.interactive or op == "init" and not a.yes):
            break
        remove = input("Exclude a source path (Enter to finish): ").strip()
        if not remove:
            break
        if remove not in d["include"]:
            raise ValueError("Select a source file. Checks stay protected.")
        a.exclude.append(remove)
    if op == "preview":
        return
    default = "fix" if d["protected"] else "review"
    mode = a.mode or (default if a.yes else input(f"Mode fix/build/review/optimize/research [{default}] ") or default)
    if mode not in projects.MODES or not d["include"]:
        raise ValueError("Select source and a supported mode")
    if mode=="review":
        import review
        filtered = [s for s in d["include"] if review.safe_path(s,source=True)]
        if not filtered:
            raise ValueError("No eligible review source files")
        for s in set(d["include"])-set(filtered):
            print("Review excluded",s)
            a.exclude.append(s)
        d["include"] = filtered
        print("Review snapshot",json.dumps(filtered))
    for path in a.exclude:
        policy.scan(path.encode())
    if not a.yes and input(f"Save {key} ({mode})? [y/N] ").lower() != "y":
        return 1
    policy.scan(a.task.encode())
    rp = None
    if mode == "review":
        import review
        directory = private(state_root() / ("review-" + uuid.uuid4().hex))
        rp = directory / "profile.json"
        atomic_json(rp, dict(repo=str(repo), store=str(directory/"store"), include=d["include"],
                             approved_revision=d["revision"]))
        review.update(review.load_profile(rp))
    a.recommended_profile = a.profile or d['profile']
    profile = a.profile or ("base" if rp else d["profile"])
    a.repo = repo
    a.name, a.mode, a.include, a.revision = key, mode, d["include"], d["revision"]
    a.check_include, a.check = ([], None) if rp else (d["protected"], d["check"])
    a.edit = [] if rp else [s for s in d["include"] if s not in d["dependencies"]]
    a.profile, a.image, a.review_profile = profile, None, rp

    a.wizard = True
    projects.add(a)
